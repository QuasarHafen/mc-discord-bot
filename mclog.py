"""Erkennt Ereignisse in den Minecraft-Server-Logs (ohne Discord-Abhängigkeit)."""
import asyncio
import os
import re
from dataclasses import dataclass

# "[17:04:12] [Server thread/INFO]: Steve joined the game"
# "[17:04:12] [Server thread/INFO] (Minecraft) Steve joined the game"
LINE_RE = re.compile(r"^\[[^\]]*\] \[([^/\]]+)/([A-Z]+)\](?: \([^)]*\))?:? (.*)$")

# Vanilla (englisch) und ChatMod (deutsch, z. B. "+ Name hat den Server betreten")
SYSTEM_PREFIX_RE = re.compile(r"^System chat:\s*", re.I)
JOIN_RE = re.compile(r"^(?:\+\s*)?(\.?\w{1,16}) (?:joined the game|hat den Server betreten)\W*$")
LEAVE_RE = re.compile(r"^(?:-\s*)?(\.?\w{1,16}) (?:left the game|hat den Server verlassen)\W*$")
# Vanilla schreibt das immer, auch bei Timeout/Kick, wenn die Chatmeldung fehlt
# Vom PvPLog-Mod: "PvP: Angreifer -> Opfer 4.50 minecraft:iron_sword"
PVP_RE = re.compile(r"^PvP: (\.?\w{1,16}) -> (\.?\w{1,16}) ([\d.]+) (\S+)$")
# Vom PvPLog-Mod: Admin-Befehl /kb, z. B. "KB: QuasarHafen09 restart 5 Update"
KB_RE = re.compile(r"^KB: (\.?\w{1,16}|Konsole) (.+)$")
LOST_RE = re.compile(r"^(\.?\w{1,16}) lost connection: ")
# Farbcodes (§a, &a, &#ff8800) entfernen, bevor Meldungen verglichen werden
CODES_RE = re.compile(r"[§&](?:#[0-9a-fA-F]{6}|[0-9a-fk-orA-FK-OR])")
ADV_RE = re.compile(r"^(\w{1,16}) has (made the advancement|completed the challenge|reached the goal) \[(.+)\]$")
DONE_RE = re.compile(r"^Done \(([\d.,]+)s\)! For help")
STOP_RE = re.compile(r"^Stopping (?:the )?server$")
CRASH_RE = re.compile(r"crash report has been saved|Considering it to be crashed", re.I)
DEATH_RE = re.compile(r"^(\w{1,16}) (.+)$")
# "<Steve> hallo" bzw. "[Not Secure] <Steve> hallo"
CHAT_RE = re.compile(r"^(?:\[Not Secure\] )?<(\w{1,16})> (.+)$")
# Chat-Mods (ChatMod, Styled Chat, ...) schreiben ihr Format zusätzlich in die Nachricht:
#   <QuasarHafen09> [Owner] QuasarHafen09 » !link ABC123
# Ränge in [...] am Anfang, danach Name oder Spitzname und ein Trenner.
RANKS = r"^(?:\[[^\]]{1,40}\]\s*)*"
SEP = r"\s*(?:»|›|>>|->|:|\|)\s*"
NICK_PREFIX_RE = re.compile(RANKS + r"[^\s»›:|]{1,32}\s*(?:»|›)\s*")


def strip_chat_format(player: str, text: str) -> str:
    """Entfernt das von Chat-Mods vorangestellte Format, z. B. "[Owner] Name » "."""
    m = re.match(RANKS + re.escape(player) + SEP, text, re.I)
    if m:
        return text[m.end():].strip() or text
    m = NICK_PREFIX_RE.match(text)      # Spitzname statt Spielername, nur mit »/›
    if m:
        return text[m.end():].strip() or text
    return text

# Anfänge der Vanilla-Todesnachrichten (nach dem Spielernamen)
DEATH_WORDS = (
    "was ", "drowned", "died", "blew up", "burned", "hit the ground", "fell ",
    "starved", "suffocated", "froze", "withered away", "tried to swim in lava",
    "went up in flames", "walked into", "experienced kinetic energy",
    "discovered the floor was lava", "went off with a bang", "didn't want to live",
    "left the confines", "fell out of the world", "squashed", "is no more",
)


@dataclass
class Event:
    kind: str           # join, leave, chat, death, advancement, started, stopping, crash, pvp, kb
    player: str = ""
    text: str = ""
    extra: str = ""


def parse_line(line: str, online: set[str]) -> Event | None:
    m = LINE_RE.match(line)
    if not m:
        return None
    thread, level, msg = m.groups()
    msg = CODES_RE.sub("", msg).strip()
    # Manche Server-Mods schreiben Systemmeldungen als "System chat: ..." ins Log
    msg = SYSTEM_PREFIX_RE.sub("", msg)

    if CRASH_RE.search(msg):
        return Event("crash", text=msg)
    if thread != "Server thread" or level != "INFO":
        return None
    if (r := KB_RE.match(msg)):
        return Event("kb", player=r.group(1), text=r.group(2))
    if (r := PVP_RE.match(msg)):
        return Event("pvp", player=r.group(1), extra=r.group(2), text=f"{r.group(3)} {r.group(4)}")
    if (r := CHAT_RE.match(msg)):
        return Event("chat", player=r.group(1), text=strip_chat_format(r.group(1), r.group(2)))
    if msg.startswith("<") or msg.startswith("["):   # Befehlsausgaben u. Ä.
        return None

    if (r := JOIN_RE.match(msg)):
        return Event("join", player=r.group(1), text=msg)
    if (r := LEAVE_RE.match(msg)) or ((r := LOST_RE.match(msg)) and r.group(1) in online):
        return Event("leave", player=r.group(1), text=msg)
    if (r := ADV_RE.match(msg)):
        return Event("advancement", player=r.group(1), text=msg, extra=r.group(3))
    if (r := DONE_RE.match(msg)):
        return Event("started", text=msg, extra=r.group(1))
    if STOP_RE.match(msg):
        return Event("stopping", text=msg)
    if (r := DEATH_RE.match(msg)):
        name, rest = r.groups()
        if name in online and rest.startswith(DEATH_WORDS):
            return Event("death", player=name, text=msg)
    return None


async def follow(path: str, poll: float = 1.0):
    """Liest neue Zeilen wie `tail -F` und erkennt Log-Rotation."""
    f = None
    inode = None
    first_open = True
    buf = ""
    while True:
        try:
            st = os.stat(path)
            if f is None or st.st_ino != inode or st.st_size < f.tell():
                if f:
                    f.close()
                f = open(path, encoding="utf-8", errors="replace")
                inode = st.st_ino
                buf = ""
                if first_open:          # beim Bot-Start alte Zeilen überspringen
                    f.seek(0, os.SEEK_END)
                first_open = False
            chunk = f.read()
            if chunk:
                buf += chunk
                *lines, buf = buf.split("\n")
                for line in lines:
                    yield line.rstrip("\r")
                continue
        except FileNotFoundError:
            if f:
                f.close()
            f = None
            first_open = False
        await asyncio.sleep(poll)
