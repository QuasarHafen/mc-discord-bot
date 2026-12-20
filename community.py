"""Community-Funktionen für den Discord-Chat:
- Umfragen mit Knöpfen (/umfrage), auf Wunsch auch im Spiel abstimmbar (!umfrage)
- Verlosungen (/verlosung)
- Termine mit Zu-/Absage und Erinnerung vorher (/termin), Zusage auch im Spiel (!termine, !dabei)
- Erinnerungen (/erinnerung)
- Kleinkram: /wuerfeln, /muenze, /auswahl

Gespeichert wird in store.data:
  polls      {id: {...}}   giveaways {id: {...}}   events {id: {...}}
  reminders  [{...}]       counters  {"poll": n, "give": n, "event": n, "rem": n}
Beendete Einträge werden nach 30 Tagen gelöscht.

Die Funktionen bis zur Klasse Community kommen ohne Discord aus, damit sie testbar bleiben.
"""
import asyncio
import json
import logging
import random
import re
import time
from datetime import datetime, timedelta

import discord
from discord import app_commands

log = logging.getLogger("mcbot.community")

COMMUNITY = None            # wird von Community.__init__ gesetzt (für die dauerhaften Knöpfe)
KEEP_CLOSED = 30 * 86400
MAX_POLL_SECONDS = 30 * 86400
MAX_OPEN_POLLS_PER_USER = 3
MAX_REMINDERS_PER_USER = 10
RNG = random.SystemRandom()

# ======================================================================
# Zeitangaben
# ======================================================================
UNIT_SECONDS = {"w": 604800, "wo": 604800, "woche": 604800, "wochen": 604800,
                "d": 86400, "t": 86400, "tag": 86400, "tage": 86400,
                "h": 3600, "std": 3600, "stunde": 3600, "stunden": 3600,
                "m": 60, "min": 60, "minute": 60, "minuten": 60,
                "s": 1, "sek": 1, "sekunde": 1, "sekunden": 1}
DUR_TOKEN_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*([a-zäöü]*)")
WEEKDAYS = {"mo": 0, "montag": 0, "di": 1, "dienstag": 1, "mi": 2, "mittwoch": 2,
            "do": 3, "donnerstag": 3, "fr": 4, "freitag": 4, "sa": 5, "samstag": 5,
            "so": 6, "sonntag": 6}
TIME_RE = re.compile(r"(\d{1,2})(?:[:.](\d{2}))?\s*(?:uhr)?$")
DATE_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.?(\d{2,4})?$")


def parse_duration(text: str) -> int | None:
    """"30m", "2h", "1d 12h", "90", "2 Stunden" -> Sekunden. Zahl ohne Einheit = Minuten."""
    text = text.strip().lower().removeprefix("in ").strip()
    if not text:
        return None
    total, pos = 0.0, 0
    for m in DUR_TOKEN_RE.finditer(text):
        if text[pos:m.start()].strip(" ,und"):
            return None
        unit = m.group(2) or "m"
        if unit not in UNIT_SECONDS:
            return None
        total += float(m.group(1).replace(",", ".")) * UNIT_SECONDS[unit]
        pos = m.end()
    if pos == 0 or text[pos:].strip():
        return None
    return int(total) if total > 0 else None


def parse_when(text: str, now: datetime) -> datetime | None:
    """Zeitpunkt aus deutschen Angaben. now muss eine Zeitzone haben.
    Versteht: "20:00", "20 Uhr", "morgen 18:30", "übermorgen 9", "samstag 20:00",
    "24.12. 19:00", "24.12.2026 19:00", "in 2h", "45m"."""
    t = " ".join(text.strip().lower().replace("um ", " ").split())
    if not t:
        return None
    dur = parse_duration(t)
    if dur is not None and not re.fullmatch(r"\d{1,2}[:.]\d{2}", t):
        return now + timedelta(seconds=dur)

    parts = t.split(" ")
    clock = None
    if TIME_RE.fullmatch(parts[-1]) or (len(parts) >= 2 and parts[-1] == "uhr"):
        if parts[-1] == "uhr":
            parts = parts[:-1]
        m = TIME_RE.fullmatch(parts[-1])
        if not m:
            return None
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if h > 23 or mi > 59:
            return None
        clock = (h, mi)
        parts = parts[:-1]
    day_word = " ".join(parts)

    if not day_word:
        if clock is None:
            return None
        res = now.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        return res if res > now else res + timedelta(days=1)

    if clock is None:
        return None                     # Tag ohne Uhrzeit ist zu ungenau
    base = None
    if day_word == "heute":
        base = now.date()
    elif day_word == "morgen":
        base = now.date() + timedelta(days=1)
    elif day_word in ("übermorgen", "uebermorgen"):
        base = now.date() + timedelta(days=2)
    elif day_word in WEEKDAYS:
        ahead = (WEEKDAYS[day_word] - now.weekday()) % 7
        base = now.date() + timedelta(days=ahead)
        if ahead == 0 and (clock[0], clock[1]) <= (now.hour, now.minute):
            base += timedelta(days=7)
    elif (m := DATE_RE.fullmatch(day_word)):
        d, mo = int(m.group(1)), int(m.group(2))
        y = int(m.group(3)) if m.group(3) else now.year
        if y < 100:
            y += 2000
        try:
            base = datetime(y, mo, d).date()
        except ValueError:
            return None
        if not m.group(3) and base < now.date():
            base = base.replace(year=y + 1)
    if base is None:
        return None
    return datetime(base.year, base.month, base.day, clock[0], clock[1], tzinfo=now.tzinfo)


def fmt_span(seconds: int) -> str:
    seconds = int(seconds)
    d, r = divmod(seconds, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    out = []
    if d:
        out.append(f"{d} T")
    if h:
        out.append(f"{h} Std")
    if m and not d:
        out.append(f"{m} Min")
    return " ".join(out) or "weniger als 1 Min"


# ======================================================================
# Umfragen (Logik)
# ======================================================================
def split_options(text: str | None) -> list[str]:
    """"Pizza; Döner | Sushi" -> Liste. Leer = Ja/Nein."""
    if not text or not text.strip():
        return ["Ja", "Nein"]
    sep = ";" if ";" in text else ("|" if "|" in text else ",")
    opts, seen = [], set()
    for o in text.split(sep):
        o = " ".join(o.split())[:80]
        if o and o.lower() not in seen:
            seen.add(o.lower())
            opts.append(o)
    return opts


def tally(poll: dict) -> list[int]:
    counts = [0] * len(poll["opts"])
    for choice in poll["votes"].values():
        for i in choice:
            if 0 <= i < len(counts):
                counts[i] += 1
    return counts


def cast_vote(poll: dict, key: str, idx: int, alias: str | None = None) -> list[int]:
    """Stimme setzen oder umschalten. Gibt die neue Auswahl des Wählers zurück.
    alias: zweiter Schlüssel derselben Person (z. B. "mc:name" für ein verknüpftes Konto),
    dessen alte Stimme übernommen und entfernt wird, damit niemand doppelt zählt."""
    if not 0 <= idx < len(poll["opts"]):
        raise ValueError("Diese Antwort gibt es nicht.")
    votes = poll["votes"]
    cur = list(votes.get(key) or (votes.get(alias) if alias else None) or [])
    if alias:
        votes.pop(alias, None)
    if poll.get("multi"):
        cur = [i for i in cur if i != idx] if idx in cur else sorted(cur + [idx])
    else:
        cur = [] if cur == [idx] else [idx]
    if cur:
        votes[key] = cur
    else:
        votes.pop(key, None)
    return cur


def bar(share: float, width: int = 12) -> str:
    full = round(share * width)
    return "█" * full + "░" * (width - full)


def winners_of(poll: dict) -> list[int]:
    counts = tally(poll)
    top = max(counts) if counts else 0
    return [i for i, c in enumerate(counts) if c == top and top > 0]


# ======================================================================
# Würfel
# ======================================================================
DICE_RE = re.compile(r"^(\d{0,2})\s*[wd]\s*(\d{1,4})\s*([+-]\s*\d{1,4})?$", re.I)


def roll(expr: str) -> tuple[list[int], int, int] | None:
    """"2W20+3" -> (Würfe, Bonus, Summe). Höchstens 20 Würfel mit 2–1000 Seiten."""
    m = DICE_RE.match(expr.strip().replace(" ", ""))
    if not m:
        return None
    n, sides = int(m.group(1) or 1), int(m.group(2))
    bonus = int(m.group(3).replace(" ", "")) if m.group(3) else 0
    if not (1 <= n <= 20 and 2 <= sides <= 1000):
        return None
    rolls = [RNG.randint(1, sides) for _ in range(n)]
    return rolls, bonus, sum(rolls) + bonus


# ======================================================================
# Discord-Teil
# ======================================================================
def ts(t: float, style: str = "f") -> str:
    return f"<t:{int(t)}:{style}>"


def who(key: str) -> str:
    """Wähler-/Teilnehmerschlüssel zur Anzeige: Discord-ID -> Erwähnung, "mc:name" -> Name (MC)."""
    if key.startswith("mc:"):
        return f"{discord.utils.escape_markdown(key[3:])} (MC)"
    return f"<@{key}>"


class Community:
    def __init__(self, ex):
        global COMMUNITY
        COMMUNITY = self
        self.ex = ex
        self.bot = ex.bot
        self.tz = ex.tz
        d = self.store.data
        for key in ("polls", "giveaways", "events"):
            d.setdefault(key, {})
        d.setdefault("reminders", [])
        d.setdefault("counters", {})
        self.locks: dict[str, asyncio.Lock] = {}

    @property
    def store(self):
        return self.ex.store

    @property
    def data(self) -> dict:
        return self.store.data

    def next_id(self, kind: str) -> str:
        c = self.data["counters"]
        c[kind] = c.get(kind, 0) + 1
        return str(c[kind])

    def lock(self, key: str) -> asyncio.Lock:
        return self.locks.setdefault(key, asyncio.Lock())

    def is_admin(self, interaction) -> bool:
        return self.ex.cfg["is_admin"](interaction)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    async def start(self):
        self.bot.add_dynamic_items(PollButton, GiveawayButton, EventButton)
        self.bot.loop.create_task(self.loop())

    async def channel(self, channel_id: int):
        ch = self.bot.get_channel(channel_id)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(channel_id)
            except discord.HTTPException:
                return None
        return ch

    async def edit(self, item: dict, **kwargs):
        ch = await self.channel(item["ch"])
        if not ch:
            return None
        try:
            msg = ch.get_partial_message(item["msg"])
            await msg.edit(**kwargs)
            return msg
        except discord.HTTPException as e:
            log.info("Nachricht %s nicht bearbeitbar: %s", item.get("msg"), e)
            return None

    async def game_broadcast(self, parts: list):
        try:
            await self.ex.rcon.command("tellraw @a " + json.dumps(["", *parts], ensure_ascii=False))
        except Exception:
            pass

    def voter_key(self, user_id: int) -> tuple[str, str | None]:
        name = self.ex.link_of_user(user_id)
        return str(user_id), (f"mc:{name}" if name else None)

    def player_key(self, player: str) -> tuple[str, str | None]:
        link = self.data["links"].get(player.lower())
        if link:
            return str(link["discord"]), f"mc:{link['name']}"
        return f"mc:{player}", None

    # ------------------------------------------------------------------
    # Hintergrund: Abläufe prüfen
    # ------------------------------------------------------------------
    async def loop(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await self.tick()
            except Exception:
                log.exception("Fehler in der Community-Schleife")
            await asyncio.sleep(15)

    async def tick(self):
        now = time.time()
        d = self.data
        removed = False
        for pid, p in list(d["polls"].items()):
            if not p.get("closed") and p["ends"] <= now:
                await self.close_poll(pid)
            elif p.get("closed") and now - p["ends"] > KEEP_CLOSED:
                del d["polls"][pid]
                removed = True
        for gid, g in list(d["giveaways"].items()):
            if not g.get("closed") and g["ends"] <= now:
                await self.close_giveaway(gid)
            elif g.get("closed") and now - g["ends"] > KEEP_CLOSED:
                del d["giveaways"][gid]
                removed = True
        for eid, e in list(d["events"].items()):
            if e.get("cancelled") or e.get("done"):
                if now - e["at"] > KEEP_CLOSED:
                    del d["events"][eid]
                    removed = True
                continue
            if not e.get("reminded") and e["at"] - e.get("remind", 15) * 60 <= now < e["at"]:
                await self.remind_event(eid)
            if now >= e["at"]:
                await self.finish_event(eid)
        due = [r for r in d["reminders"] if r["at"] <= now]
        if due:
            d["reminders"] = [r for r in d["reminders"] if r["at"] > now]
            self.store.save()
            for r in due:
                await self.fire_reminder(r)
        if removed:
            self.store.save()

    # ------------------------------------------------------------------
    # Umfragen
    # ------------------------------------------------------------------
    def poll_embed(self, pid: str, p: dict) -> discord.Embed:
        counts = tally(p)
        total_voters = len(p["votes"])
        total_votes = sum(counts) or 1
        closed = p.get("closed")
        win = set(winners_of(p)) if closed else set()
        lines = []
        for i, (opt, c) in enumerate(zip(p["opts"], counts)):
            mark = "🏆 " if i in win else ""
            lines.append(f"{mark}**{i + 1}. {discord.utils.escape_markdown(opt)}**\n"
                         f"`{bar(c / total_votes)}` {round(100 * c / total_votes) if sum(counts) else 0} % · "
                         f"{c} {'Stimme' if c == 1 else 'Stimmen'}")
        info = [f"👥 {total_voters} {'Person hat' if total_voters == 1 else 'Personen haben'} abgestimmt"]
        if p.get("multi"):
            info.append("☑️ Mehrfachauswahl")
        if p.get("game") and not closed:
            info.append(f"🎮 Im Spiel: `!umfrage {pid} <Nr>`")
        info.append(("🔒 Beendet " if closed else "⏰ Endet ") + ts(p["ends"], "R"))
        e = discord.Embed(title=f"📊 {p['q']}", description="\n\n".join(lines) + "\n\n" + "\n".join(info),
                          color=0x95A5A6 if closed else 0x5865F2)
        e.set_footer(text=f"Umfrage #{pid} · von {p.get('by_name', '?')}")
        return e

    def poll_view(self, pid: str, p: dict) -> discord.ui.View | None:
        if p.get("closed"):
            return None
        v = discord.ui.View(timeout=None)
        for i, opt in enumerate(p["opts"]):
            v.add_item(PollButton(pid, str(i), label=f"{i + 1}. {opt}"[:80]))
        v.add_item(PollButton(pid, "x"))
        return v

    async def create_poll(self, interaction: discord.Interaction, question: str, opts: list[str],
                          seconds: int, multi: bool, game: bool):
        uid = interaction.user.id
        open_own = [p for p in self.data["polls"].values() if not p.get("closed") and p["by"] == uid]
        if len(open_own) >= MAX_OPEN_POLLS_PER_USER and not self.is_admin(interaction):
            return await interaction.followup.send(
                f"Du hast schon {MAX_OPEN_POLLS_PER_USER} laufende Umfragen. Beende erst eine.", ephemeral=True)
        pid = self.next_id("poll")
        p = {"q": question[:240], "opts": opts, "multi": multi, "game": game, "ends": time.time() + seconds,
             "by": uid, "by_name": interaction.user.display_name[:40], "votes": {},
             "ch": interaction.channel_id, "msg": 0}
        try:
            msg = await interaction.channel.send(embed=self.poll_embed(pid, p), view=self.poll_view(pid, p))
        except (discord.HTTPException, AttributeError) as e:
            return await interaction.followup.send(f"🔴 Ich kann hier nicht schreiben: {e}", ephemeral=True)
        p["msg"] = msg.id
        self.data["polls"][pid] = p
        self.store.save()
        await interaction.followup.send(f"✅ Umfrage #{pid} erstellt.", ephemeral=True)
        if game:
            parts = [{"text": "[Umfrage] ", "color": "gold"}, {"text": p["q"] + "\n", "color": "white"}]
            for i, o in enumerate(opts):
                parts.append({"text": f"  [{i + 1}] {o}\n", "color": "aqua",
                              "click_event": {"action": "suggest_command", "command": f"!umfrage {pid} {i + 1}"},
                              "hover_event": {"action": "show_text", "value": "Klicken, dann Enter"}})
            parts.append({"text": f"Abstimmen: !umfrage {pid} <Nr> · endet in {fmt_span(seconds)}",
                          "color": "gray"})
            await self.game_broadcast(parts)

    async def vote(self, pid: str, key: str, alias: str | None, idx: int) -> tuple[str, list[int]]:
        async with self.lock(f"poll:{pid}"):
            p = self.data["polls"].get(pid)
            if not p or p.get("closed"):
                raise ValueError("Diese Umfrage ist beendet.")
            choice = cast_vote(p, key, idx, alias)
            self.store.save()
            return pid, choice

    def choice_text(self, p: dict, choice: list[int]) -> str:
        if not choice:
            return "Deine Stimme wurde zurückgezogen."
        return "Deine Stimme: " + ", ".join(f"**{i + 1}. {p['opts'][i]}**" for i in choice)

    async def close_poll(self, pid: str, by: str | None = None):
        async with self.lock(f"poll:{pid}"):
            p = self.data["polls"].get(pid)
            if not p or p.get("closed"):
                return
            p["closed"] = True
            p["ends"] = min(p["ends"], time.time())
            self.store.save()
        await self.edit(p, embed=self.poll_embed(pid, p), view=None)
        win = winners_of(p)
        if not win:
            text = f"📊 Umfrage #{pid} **{p['q']}** ist beendet. Niemand hat abgestimmt."
        elif len(win) == 1:
            text = f"📊 Umfrage #{pid} **{p['q']}** ist beendet. Gewonnen hat **{p['opts'][win[0]]}**."
        else:
            text = (f"📊 Umfrage #{pid} **{p['q']}** ist beendet. Gleichstand zwischen "
                    + ", ".join(f"**{p['opts'][i]}**" for i in win) + ".")
        if by:
            text += f" (vorzeitig beendet von {by})"
        ch = await self.channel(p["ch"])
        if ch:
            try:
                await ch.get_partial_message(p["msg"]).reply(text, mention_author=False,
                                                             allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                try:
                    await ch.send(text, allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    pass
        if p.get("game"):
            res = (", ".join(p["opts"][i] for i in win)) if win else "keine Stimmen"
            await self.game_broadcast([{"text": "[Umfrage] ", "color": "gold"},
                                       {"text": f"{p['q']} → ", "color": "white"},
                                       {"text": res, "color": "green"}])

    # ------------------------------------------------------------------
    # Verlosungen
    # ------------------------------------------------------------------
    def give_embed(self, gid: str, g: dict) -> discord.Embed:
        closed = g.get("closed")
        lines = [f"🎁 **{discord.utils.escape_markdown(g['prize'])}**"]
        if g.get("desc"):
            lines.append(g["desc"])
        lines.append("")
        lines.append(f"👥 {len(g['entrants'])} Teilnehmer · 🏆 {g['n']} Gewinner")
        if g.get("linked_only"):
            lines.append("🔗 Nur mit verknüpftem Minecraft-Konto (`/verknuepfen`)")
        if closed:
            lines.append("🔒 Ausgelost " + ts(g["ends"], "R"))
            lines.append("**Gewinner:** " + (", ".join(f"<@{u}>" for u in g["winners"]) or "niemand"))
        else:
            lines.append("⏰ Auslosung " + ts(g["ends"], "R") + f" ({ts(g['ends'], 'f')})")
        e = discord.Embed(title="🎉 Verlosung", description="\n".join(lines),
                          color=0x95A5A6 if closed else 0xF1C40F)
        e.set_footer(text=f"Verlosung #{gid} · von {g.get('by_name', '?')}")
        return e

    def give_view(self, gid: str, g: dict) -> discord.ui.View:
        v = discord.ui.View(timeout=None)
        if g.get("closed"):
            v.add_item(GiveawayButton(gid, "r"))
        else:
            v.add_item(GiveawayButton(gid, "j", count=len(g["entrants"])))
            v.add_item(GiveawayButton(gid, "x"))
        return v

    async def close_giveaway(self, gid: str, reroll: bool = False, by: str | None = None):
        async with self.lock(f"give:{gid}"):
            g = self.data["giveaways"].get(gid)
            if not g or (g.get("closed") and not reroll):
                return
            pool = list(g["entrants"])
            if reroll:
                fresh = [u for u in pool if u not in g["winners"]]
                pool = fresh if len(fresh) >= g["n"] else pool
            g["winners"] = RNG.sample(pool, min(g["n"], len(pool)))
            g["closed"] = True
            g["ends"] = min(g["ends"], time.time()) if not reroll else g["ends"]
            self.store.save()
        await self.edit(g, embed=self.give_embed(gid, g), view=self.give_view(gid, g))
        ch = await self.channel(g["ch"])
        if not ch:
            return
        if g["winners"]:
            text = ("🔁 Neu ausgelost! " if reroll else "🎉 ") + \
                   ", ".join(f"<@{u}>" for u in g["winners"]) + f" {'hat' if len(g['winners']) == 1 else 'haben'} " \
                   f"**{g['prize']}** gewonnen! Herzlichen Glückwunsch!"
        else:
            text = f"Die Verlosung **{g['prize']}** ist vorbei, aber niemand hat teilgenommen. 😢"
        if by:
            text += f" (ausgelöst von {by})"
        try:
            await ch.get_partial_message(g["msg"]).reply(
                text, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
        except discord.HTTPException:
            pass

    # ------------------------------------------------------------------
    # Termine
    # ------------------------------------------------------------------
    def event_embed(self, eid: str, e: dict) -> discord.Embed:
        groups = {"y": [], "m": [], "n": []}
        for key, state in e["rsvp"].items():
            groups.setdefault(state, []).append(who(key))
        title = e["title"]
        if e.get("cancelled"):
            title = "❌ Abgesagt: " + title
            color = 0xE74C3C
        elif e.get("done"):
            title = "✔️ " + title
            color = 0x95A5A6
        else:
            title = "📅 " + title
            color = 0x2ECC71
        desc = [f"🕒 {ts(e['at'], 'F')} ({ts(e['at'], 'R')})"]
        if e.get("where"):
            desc.append(f"📍 {discord.utils.escape_markdown(e['where'])}")
        if e.get("desc"):
            desc.append("")
            desc.append(e["desc"])
        if e.get("game") and not (e.get("done") or e.get("cancelled")):
            desc.append(f"\n🎮 Im Spiel zusagen: `!dabei {eid}`")
        em = discord.Embed(title=title[:256], description="\n".join(desc)[:4000], color=color)

        def names(lst):
            text = "\n".join(lst) or "–"
            return text if len(text) <= 1000 else text[:990] + "\n…"
        em.add_field(name=f"✅ Dabei ({len(groups['y'])})", value=names(groups["y"]))
        em.add_field(name=f"🤔 Vielleicht ({len(groups['m'])})", value=names(groups["m"]))
        em.add_field(name=f"❌ Nicht dabei ({len(groups['n'])})", value=names(groups["n"]))
        em.set_footer(text=f"Termin #{eid} · von {e.get('by_name', '?')}"
                           + (f" · Erinnerung {e.get('remind', 15)} Min vorher" if e.get("remind") else ""))
        return em

    def event_view(self, eid: str, e: dict) -> discord.ui.View | None:
        if e.get("done") or e.get("cancelled"):
            return None
        v = discord.ui.View(timeout=None)
        for state in ("y", "m", "n", "x"):
            v.add_item(EventButton(eid, state))
        return v

    async def set_rsvp(self, eid: str, key: str, alias: str | None, state: str) -> bool:
        """True = gesetzt, False = zurückgenommen (gleicher Knopf erneut)."""
        async with self.lock(f"event:{eid}"):
            e = self.data["events"].get(eid)
            if not e or e.get("done") or e.get("cancelled"):
                raise ValueError("Dieser Termin ist vorbei oder abgesagt.")
            r = e["rsvp"]
            old = r.pop(key, None) or (r.pop(alias, None) if alias else None)
            if alias:
                r.pop(alias, None)
            if old == state:
                self.store.save()
                return False
            r[key] = state
            self.store.save()
            return True

    async def remind_event(self, eid: str):
        e = self.data["events"][eid]
        e["reminded"] = True
        self.store.save()
        mins = max(1, round((e["at"] - time.time()) / 60))
        going = [k for k, s in e["rsvp"].items() if s in ("y", "m") and not k.startswith("mc:")]
        ch = await self.channel(e["ch"])
        if ch:
            text = f"⏰ **{e['title']}** beginnt in {mins} Min ({ts(e['at'], 't')})!"
            if going:
                text += "\n" + " ".join(f"<@{k}>" for k in going)
            try:
                await ch.get_partial_message(e["msg"]).reply(
                    text, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
            except discord.HTTPException:
                pass
        if e.get("game"):
            await self.game_broadcast([{"text": "[Termin] ", "color": "gold"},
                                       {"text": f"{e['title']} beginnt in {mins} Min!", "color": "yellow"}])

    async def finish_event(self, eid: str):
        e = self.data["events"][eid]
        e["done"] = True
        self.store.save()
        await self.edit(e, embed=self.event_embed(eid, e), view=None)

    # ------------------------------------------------------------------
    # Erinnerungen
    # ------------------------------------------------------------------
    async def fire_reminder(self, r: dict):
        text = f"⏰ Erinnerung: {r['text']}" + (f"\n-# gestellt {ts(r['created'], 'R')}" if r.get("created") else "")
        if r.get("dm"):
            try:
                user = self.bot.get_user(r["uid"]) or await self.bot.fetch_user(r["uid"])
                await user.send(text)
                return
            except discord.HTTPException:
                pass                    # DMs aus -> im Kanal erinnern
        ch = await self.channel(r["ch"])
        if ch:
            try:
                await ch.send(f"<@{r['uid']}> " + text,
                              allowed_mentions=discord.AllowedMentions(users=[discord.Object(r["uid"])]))
            except discord.HTTPException:
                pass

    # ------------------------------------------------------------------
    # Im Spiel: !umfrage, !termine, !dabei
    # ------------------------------------------------------------------
    async def on_chat(self, player: str, text: str) -> bool:
        words = text.strip().split()
        if not words:
            return False
        cmd = words[0].lower()
        if cmd in ("!umfrage", "!umfragen", "!vote"):
            await self.game_poll(player, words[1:])
            return True
        if cmd == "!termine":
            await self.game_events(player)
            return True
        if cmd in ("!dabei", "!vielleicht", "!absage"):
            state = {"!dabei": "y", "!vielleicht": "m", "!absage": "n"}[cmd]
            await self.game_rsvp(player, words[1:], state)
            return True
        return False

    async def tell(self, player: str, parts: list):
        try:
            await self.ex.rcon.command(f"tellraw {player} " + json.dumps(["", *parts], ensure_ascii=False))
        except Exception:
            pass

    async def game_poll(self, player: str, args: list[str]):
        open_polls = {pid: p for pid, p in self.data["polls"].items() if not p.get("closed") and p.get("game")}
        if not args:
            if not open_polls:
                return await self.ex.tell(player, "Gerade läuft keine Umfrage.", "gray")
            parts = [{"text": "Laufende Umfragen:\n", "color": "gold"}]
            for pid, p in open_polls.items():
                parts.append({"text": f"#{pid} {p['q']}\n", "color": "white"})
                for i, o in enumerate(p["opts"]):
                    parts.append({"text": f"  [{i + 1}] {o}\n", "color": "aqua",
                                  "click_event": {"action": "suggest_command", "command": f"!umfrage {pid} {i + 1}"}})
            parts.append({"text": "Abstimmen: !umfrage <Nr der Umfrage> <Antwort>", "color": "gray"})
            return await self.tell(player, parts)
        pid = args[0].lstrip("#")
        if pid not in open_polls:
            return await self.ex.tell(player, f"Umfrage #{pid} gibt es nicht oder sie ist beendet.", "red")
        if len(args) < 2 or not args[1].isdigit():
            return await self.ex.tell(player, f"So geht's: !umfrage {pid} <Nr der Antwort>", "red")
        key, alias = self.player_key(player)
        try:
            _, choice = await self.vote(pid, key, alias, int(args[1]) - 1)
        except ValueError as e:
            return await self.ex.tell(player, str(e), "red")
        p = self.data["polls"][pid]
        await self.edit(p, embed=self.poll_embed(pid, p))
        await self.ex.tell(player, self.choice_text(p, choice).replace("**", ""))

    async def game_events(self, player: str):
        upcoming = sorted(((eid, e) for eid, e in self.data["events"].items()
                           if not (e.get("done") or e.get("cancelled"))), key=lambda kv: kv[1]["at"])
        if not upcoming:
            return await self.ex.tell(player, "Keine Termine geplant.", "gray")
        parts = [{"text": "Geplante Termine:\n", "color": "gold"}]
        for eid, e in upcoming[:8]:
            when = datetime.fromtimestamp(e["at"], self.tz).strftime("%d.%m. %H:%M")
            n = sum(1 for s in e["rsvp"].values() if s == "y")
            parts.append({"text": f"#{eid} {when} {e['title']} ({n} dabei) ", "color": "white"})
            parts.append({"text": "[dabei]\n", "color": "green",
                          "click_event": {"action": "suggest_command", "command": f"!dabei {eid}"}})
        return await self.tell(player, parts)

    async def game_rsvp(self, player: str, args: list[str], state: str):
        if not args:
            return await self.ex.tell(player, "So geht's: !dabei <Nr>, !vielleicht <Nr> oder !absage <Nr>. "
                                              "Liste: !termine", "red")
        eid = args[0].lstrip("#")
        e = self.data["events"].get(eid)
        if not e:
            return await self.ex.tell(player, f"Termin #{eid} gibt es nicht.", "red")
        key, alias = self.player_key(player)
        try:
            await self.set_rsvp(eid, key, alias, state)
        except ValueError as ex:
            return await self.ex.tell(player, str(ex), "red")
        # im Spiel heißt ein zweites !dabei nicht "zurücknehmen", sondern bleibt dabei
        e["rsvp"][key] = state
        self.store.save()
        await self.edit(e, embed=self.event_embed(eid, e))
        label = {"y": "Du bist dabei", "m": "Du bist vielleicht dabei", "n": "Du hast abgesagt"}[state]
        await self.ex.tell(player, f"{label}: {e['title']}")


# ======================================================================
# Dauerhafte Knöpfe (funktionieren auch nach einem Neustart des Bots)
# ======================================================================
class PollButton(discord.ui.DynamicItem[discord.ui.Button], template=r"poll:(?P<pid>\d+):(?P<opt>\d+|x)"):
    def __init__(self, pid: str, opt: str, label: str | None = None):
        if opt == "x":
            btn = discord.ui.Button(label="Beenden", emoji="🔒", style=discord.ButtonStyle.secondary,
                                    custom_id=f"poll:{pid}:x")
        else:
            btn = discord.ui.Button(label=label or str(int(opt) + 1), style=discord.ButtonStyle.primary,
                                    custom_id=f"poll:{pid}:{opt}")
        super().__init__(btn)
        self.pid, self.opt = pid, opt

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["pid"], match["opt"])

    async def callback(self, interaction: discord.Interaction):
        c = COMMUNITY
        p = c.data["polls"].get(self.pid) if c else None
        if not p or p.get("closed"):
            return await interaction.response.send_message("Diese Umfrage ist beendet.", ephemeral=True)
        if self.opt == "x":
            if interaction.user.id != p["by"] and not c.is_admin(interaction):
                return await interaction.response.send_message(
                    "Nur wer die Umfrage gestartet hat (oder ein Admin) kann sie beenden.", ephemeral=True)
            await interaction.response.defer()
            return await c.close_poll(self.pid, by=interaction.user.display_name)
        key, alias = c.voter_key(interaction.user.id)
        try:
            _, choice = await c.vote(self.pid, key, alias, int(self.opt))
        except ValueError as e:
            return await interaction.response.send_message(str(e), ephemeral=True)
        await interaction.response.edit_message(embed=c.poll_embed(self.pid, p))
        await interaction.followup.send(c.choice_text(p, choice), ephemeral=True)


class GiveawayButton(discord.ui.DynamicItem[discord.ui.Button], template=r"give:(?P<gid>\d+):(?P<act>[jxr])"):
    def __init__(self, gid: str, act: str, count: int = 0):
        if act == "j":
            btn = discord.ui.Button(label=f"Teilnehmen ({count})", emoji="🎉", style=discord.ButtonStyle.success,
                                    custom_id=f"give:{gid}:j")
        elif act == "x":
            btn = discord.ui.Button(label="Jetzt auslosen", emoji="🎲", style=discord.ButtonStyle.secondary,
                                    custom_id=f"give:{gid}:x")
        else:
            btn = discord.ui.Button(label="Neu auslosen", emoji="🔁", style=discord.ButtonStyle.secondary,
                                    custom_id=f"give:{gid}:r")
        super().__init__(btn)
        self.gid, self.act = gid, act

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["gid"], match["act"])

    async def callback(self, interaction: discord.Interaction):
        c = COMMUNITY
        g = c.data["giveaways"].get(self.gid) if c else None
        if not g:
            return await interaction.response.send_message("Diese Verlosung gibt es nicht mehr.", ephemeral=True)
        if self.act in ("x", "r"):
            if interaction.user.id != g["by"] and not c.is_admin(interaction):
                return await interaction.response.send_message("Das darf nur, wer die Verlosung gestartet hat.",
                                                               ephemeral=True)
            if self.act == "x" and g.get("closed"):
                return await interaction.response.send_message("Schon ausgelost.", ephemeral=True)
            await interaction.response.defer()
            return await c.close_giveaway(self.gid, reroll=self.act == "r", by=interaction.user.display_name)
        if g.get("closed"):
            return await interaction.response.send_message("Diese Verlosung ist schon vorbei.", ephemeral=True)
        uid = interaction.user.id
        if g.get("linked_only") and not c.ex.link_of_user(uid):
            return await interaction.response.send_message(
                "Für diese Verlosung brauchst du ein verknüpftes Minecraft-Konto: `/verknuepfen`.", ephemeral=True)
        async with c.lock(f"give:{self.gid}"):
            if uid in g["entrants"]:
                g["entrants"].remove(uid)
                note = "Du nimmst nicht mehr teil."
            else:
                g["entrants"].append(uid)
                note = "🍀 Du bist dabei! Viel Glück."
            c.store.save()
        await interaction.response.edit_message(embed=c.give_embed(self.gid, g), view=c.give_view(self.gid, g))
        await interaction.followup.send(note, ephemeral=True)


EVENT_LABELS = {"y": ("Dabei", "✅", discord.ButtonStyle.success),
                "m": ("Vielleicht", "🤔", discord.ButtonStyle.secondary),
                "n": ("Nicht dabei", "❌", discord.ButtonStyle.secondary),
                "x": ("Absagen", "🗑️", discord.ButtonStyle.danger)}


class EventButton(discord.ui.DynamicItem[discord.ui.Button], template=r"evt:(?P<eid>\d+):(?P<st>[ymnx])"):
    def __init__(self, eid: str, st: str):
        label, emoji, style = EVENT_LABELS[st]
        super().__init__(discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"evt:{eid}:{st}"))
        self.eid, self.st = eid, st

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["eid"], match["st"])

    async def callback(self, interaction: discord.Interaction):
        c = COMMUNITY
        e = c.data["events"].get(self.eid) if c else None
        if not e or e.get("done") or e.get("cancelled"):
            return await interaction.response.send_message("Dieser Termin ist vorbei oder abgesagt.", ephemeral=True)
        if self.st == "x":
            if interaction.user.id != e["by"] and not c.is_admin(interaction):
                return await interaction.response.send_message(
                    "Absagen kann nur, wer den Termin erstellt hat (oder ein Admin).", ephemeral=True)
            e["cancelled"] = True
            c.store.save()
            await interaction.response.edit_message(embed=c.event_embed(self.eid, e), view=None)
            going = [k for k, s in e["rsvp"].items() if s in ("y", "m") and not k.startswith("mc:")]
            if going:
                await interaction.followup.send(
                    f"❌ **{e['title']}** wurde abgesagt. " + " ".join(f"<@{k}>" for k in going),
                    allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
            return
        key, alias = c.voter_key(interaction.user.id)
        try:
            on = await c.set_rsvp(self.eid, key, alias, self.st)
        except ValueError as ex:
            return await interaction.response.send_message(str(ex), ephemeral=True)
        await interaction.response.edit_message(embed=c.event_embed(self.eid, e))
        if not on:
            await interaction.followup.send("Antwort zurückgenommen.", ephemeral=True)


# ======================================================================
# Slash-Befehle
# ======================================================================
def register(tree: app_commands.CommandTree, getter, admin_only):
    """getter() liefert die Community-Instanz (wird erst beim Start angelegt)."""

    def c() -> Community:
        return getter()

    def cooldown_unless_admin(rate: int, per: float):
        def key(interaction: discord.Interaction):
            if c() and c().is_admin(interaction):
                return None
            return app_commands.Cooldown(rate, per)
        return app_commands.checks.dynamic_cooldown(key, key=lambda i: i.user.id)

    # --- Umfrage ---
    @tree.command(name="umfrage", description="Startet eine Umfrage mit Knöpfen")
    @app_commands.describe(
        frage="Worum geht's?",
        antworten="Antworten mit ; getrennt, z. B. Pizza; Döner; Sushi (leer = Ja/Nein, höchstens 10)",
        dauer="Wie lange? z. B. 30m, 2h, 1d, 1d 12h (Standard: 1d, höchstens 30d)",
        mehrfachauswahl="Darf man mehrere Antworten wählen?",
        im_spiel="Auch im Minecraft-Chat ankündigen und dort abstimmen lassen")
    @cooldown_unless_admin(1, 60)
    async def cmd_poll(interaction: discord.Interaction, frage: str, antworten: str | None = None,
                       dauer: str = "1d", mehrfachauswahl: bool = False, im_spiel: bool = True):
        opts = split_options(antworten)
        if len(opts) < 2:
            return await interaction.response.send_message("Es braucht mindestens zwei Antworten.", ephemeral=True)
        if len(opts) > 10:
            return await interaction.response.send_message("Höchstens 10 Antworten.", ephemeral=True)
        seconds = parse_duration(dauer)
        if not seconds or seconds < 60 or seconds > MAX_POLL_SECONDS:
            return await interaction.response.send_message(
                "Dauer nicht erkannt. Beispiele: `30m`, `2h`, `1d`, `1d 12h` (1 Minute bis 30 Tage).", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        await c().create_poll(interaction, frage, opts, seconds, mehrfachauswahl, im_spiel)

    # --- Verlosung ---
    @tree.command(name="verlosung", description="[Admin] Startet eine Verlosung mit Teilnehmen-Knopf")
    @app_commands.describe(preis="Was gibt es zu gewinnen?", dauer="z. B. 1h, 1d, 3d (Standard 1d)",
                           gewinner="Anzahl Gewinner (1–10)", beschreibung="Optional: Details",
                           nur_verknuepft="Nur Leute mit verknüpftem Minecraft-Konto dürfen mitmachen")
    @admin_only
    async def cmd_giveaway(interaction: discord.Interaction, preis: str, dauer: str = "1d",
                           gewinner: app_commands.Range[int, 1, 10] = 1, beschreibung: str | None = None,
                           nur_verknuepft: bool = False):
        seconds = parse_duration(dauer)
        if not seconds or seconds < 60 or seconds > MAX_POLL_SECONDS:
            return await interaction.response.send_message("Dauer nicht erkannt (1 Minute bis 30 Tage).",
                                                           ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        com = c()
        gid = com.next_id("give")
        g = {"prize": preis[:200], "desc": (beschreibung or "")[:1000], "n": gewinner,
             "linked_only": nur_verknuepft, "ends": time.time() + seconds, "by": interaction.user.id,
             "by_name": interaction.user.display_name[:40], "entrants": [], "winners": [],
             "ch": interaction.channel_id, "msg": 0}
        try:
            msg = await interaction.channel.send(embed=com.give_embed(gid, g), view=com.give_view(gid, g))
        except (discord.HTTPException, AttributeError) as e:
            return await interaction.followup.send(f"🔴 Ich kann hier nicht schreiben: {e}", ephemeral=True)
        g["msg"] = msg.id
        com.data["giveaways"][gid] = g
        com.store.save()
        await interaction.followup.send(f"✅ Verlosung #{gid} gestartet.", ephemeral=True)

    # --- Termin ---
    @tree.command(name="termin", description="Plant einen Termin (z. B. Bauabend, Event) mit Zu- und Absagen")
    @app_commands.describe(
        titel="Was ist geplant?",
        wann="z. B. 20:00, morgen 19:30, samstag 20 Uhr, 24.12. 18:00, in 2h",
        beschreibung="Optional: Details",
        ort="Optional: wo im Spiel (z. B. Spawn, 120 64 -300)",
        erinnerung="Minuten vorher erinnern (0 = keine Erinnerung, Standard 15)",
        im_spiel="Erinnerung auch im Minecraft-Chat")
    @cooldown_unless_admin(1, 60)
    async def cmd_event(interaction: discord.Interaction, titel: str, wann: str,
                        beschreibung: str | None = None, ort: str | None = None,
                        erinnerung: app_commands.Range[int, 0, 1440] = 15, im_spiel: bool = True):
        com = c()
        at = parse_when(wann, com.now())
        if not at:
            return await interaction.response.send_message(
                "Zeit nicht erkannt. Beispiele: `20:00`, `morgen 19:30`, `samstag 20 Uhr`, `24.12. 18:00`, `in 2h`.",
                ephemeral=True)
        if at.timestamp() < time.time() + 60:
            return await interaction.response.send_message("Der Termin liegt in der Vergangenheit.", ephemeral=True)
        if at.timestamp() > time.time() + 365 * 86400:
            return await interaction.response.send_message("Höchstens ein Jahr im Voraus.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        eid = com.next_id("event")
        e = {"title": titel[:200], "desc": (beschreibung or "")[:1500], "where": (ort or "")[:100],
             "at": at.timestamp(), "remind": erinnerung, "reminded": erinnerung == 0, "game": im_spiel,
             "by": interaction.user.id, "by_name": interaction.user.display_name[:40],
             "rsvp": {str(interaction.user.id): "y"}, "ch": interaction.channel_id, "msg": 0}
        try:
            msg = await interaction.channel.send(embed=com.event_embed(eid, e), view=com.event_view(eid, e))
        except (discord.HTTPException, AttributeError) as ex:
            return await interaction.followup.send(f"🔴 Ich kann hier nicht schreiben: {ex}", ephemeral=True)
        e["msg"] = msg.id
        com.data["events"][eid] = e
        com.store.save()
        await interaction.followup.send(
            f"✅ Termin #{eid} am {at.strftime('%d.%m.%Y um %H:%M')} Uhr erstellt. Du bist automatisch dabei.",
            ephemeral=True)

    # --- Erinnerungen ---
    erinnerung = app_commands.Group(name="erinnerung", description="Lass dich an etwas erinnern")

    @erinnerung.command(name="neu", description="Erinnert dich später an etwas")
    @app_commands.describe(wann="z. B. 30m, 2h, morgen 9:00, samstag 18 Uhr", text="Woran?",
                           privat="Per Direktnachricht statt hier im Kanal")
    async def rem_new(interaction: discord.Interaction, wann: str, text: str, privat: bool = False):
        com = c()
        at = parse_when(wann, com.now())
        if not at or at.timestamp() < time.time() + 30:
            return await interaction.response.send_message(
                "Zeit nicht erkannt. Beispiele: `30m`, `2h`, `morgen 9:00`, `samstag 18 Uhr`.", ephemeral=True)
        if at.timestamp() > time.time() + 365 * 86400:
            return await interaction.response.send_message("Höchstens ein Jahr im Voraus.", ephemeral=True)
        mine = [r for r in com.data["reminders"] if r["uid"] == interaction.user.id]
        if len(mine) >= MAX_REMINDERS_PER_USER:
            return await interaction.response.send_message(
                f"Du hast schon {MAX_REMINDERS_PER_USER} Erinnerungen. Lösch erst eine mit `/erinnerung liste`.",
                ephemeral=True)
        rid = com.next_id("rem")
        com.data["reminders"].append({"id": rid, "uid": interaction.user.id, "ch": interaction.channel_id,
                                      "at": at.timestamp(), "text": text[:1000], "dm": privat,
                                      "created": time.time()})
        com.store.save()
        await interaction.response.send_message(
            f"👍 Ich erinnere dich {ts(at.timestamp(), 'R')} ({ts(at.timestamp(), 'f')})"
            + (" per Direktnachricht." if privat else " hier im Kanal."), ephemeral=True)

    @erinnerung.command(name="liste", description="Zeigt deine Erinnerungen")
    async def rem_list(interaction: discord.Interaction):
        mine = sorted((r for r in c().data["reminders"] if r["uid"] == interaction.user.id), key=lambda r: r["at"])
        if not mine:
            return await interaction.response.send_message("Du hast keine Erinnerungen.", ephemeral=True)
        lines = [f"`#{r['id']}` {ts(r['at'], 'R')} · {discord.utils.escape_markdown(r['text'][:80])}" for r in mine]
        await interaction.response.send_message(
            "**Deine Erinnerungen**\n" + "\n".join(lines) + "\n\nLöschen: `/erinnerung loeschen nummer`",
            ephemeral=True)

    @erinnerung.command(name="loeschen", description="Löscht eine deiner Erinnerungen")
    @app_commands.describe(nummer="Nummer aus /erinnerung liste")
    async def rem_del(interaction: discord.Interaction, nummer: str):
        com = c()
        nummer = nummer.lstrip("#")
        before = len(com.data["reminders"])
        com.data["reminders"] = [r for r in com.data["reminders"]
                                 if not (r["id"] == nummer and r["uid"] == interaction.user.id)]
        if len(com.data["reminders"]) == before:
            return await interaction.response.send_message("Diese Erinnerung gibt es nicht.", ephemeral=True)
        com.store.save()
        await interaction.response.send_message("🗑️ Gelöscht.", ephemeral=True)

    @rem_del.autocomplete("nummer")
    async def rem_del_ac(interaction: discord.Interaction, current: str):
        mine = [r for r in c().data["reminders"] if r["uid"] == interaction.user.id]
        return [app_commands.Choice(name=f"#{r['id']} {r['text'][:80]}", value=r["id"])
                for r in mine if current.lstrip("#") in r["id"]][:25]

    tree.add_command(erinnerung)

    # --- Kleinkram ---
    @tree.command(name="wuerfeln", description="Würfelt, z. B. 1W6, 2W20+3")
    @app_commands.describe(wuerfel="z. B. W6, 2W20, 3W6+2 (Standard: 1W6)")
    async def cmd_roll(interaction: discord.Interaction, wuerfel: str = "1W6"):
        res = roll(wuerfel)
        if not res:
            return await interaction.response.send_message(
                "Das verstehe ich nicht. Beispiele: `W6`, `2W20`, `3W6+2` (höchstens 20 Würfel).", ephemeral=True)
        rolls, bonus, total = res
        detail = " + ".join(map(str, rolls))
        if bonus:
            detail += f" {'+' if bonus > 0 else '−'} {abs(bonus)}"
        text = f"🎲 **{wuerfel.upper().replace('D', 'W')}** → **{total}**"
        if len(rolls) > 1 or bonus:
            text += f"  ({detail})"
        await interaction.response.send_message(text)

    @tree.command(name="muenze", description="Wirft eine Münze")
    async def cmd_coin(interaction: discord.Interaction):
        await interaction.response.send_message("🪙 " + RNG.choice(["**Kopf**", "**Zahl**"]))

    @tree.command(name="auswahl", description="Lässt den Bot zufällig entscheiden")
    @app_commands.describe(moeglichkeiten="Mit ; getrennt, z. B. Nether; End; Mine")
    async def cmd_choose(interaction: discord.Interaction, moeglichkeiten: str):
        opts = split_options(moeglichkeiten) if moeglichkeiten.strip() else []
        if len(opts) < 2:
            return await interaction.response.send_message("Gib mindestens zwei Möglichkeiten an, mit ; getrennt.",
                                                           ephemeral=True)
        await interaction.response.send_message(
            f"🤔 {', '.join(opts)}\n➡️ Ich nehme **{discord.utils.escape_markdown(RNG.choice(opts))}**!",
            allowed_mentions=discord.AllowedMentions.none())
