"""Admin-Befehle im Spiel: /kb … (kommt vom PvPLog-Mod als Logzeile "KB: Spieler befehl …").

Der Mod lässt nur OPs (Level 2) zu und prüft die Eingabe. Hier wird ausgeführt und im Chat geantwortet.
"""
import asyncio
import json
import logging
import time
from datetime import datetime

import discord

import pvp

log = logging.getLogger("mcbot.kb")

HELP = [
    ("restart <Minuten> [Grund]", "Neustart mit Countdown im Spiel und Ankündigung in Discord"),
    ("restart abbrechen", "laufenden Neustart-Countdown stoppen"),
    ("ankuendigung <Text>", "Titel im Spiel und Nachricht in Discord"),
    ("backup", "Backup über Pterodactyl anlegen"),
    ("seen <Spieler>", "zuletzt online, Spielzeit, Discord-Konto"),
    ("meldungen", "offene !report-Meldungen, anklicken zum Hinteleportieren"),
    ("meldung <Nr> erledigt [Antwort]", "Meldung schließen und dem Spieler Bescheid geben"),
    ("ort <Name>", "deine Position als Ort auf der Karte speichern"),
    ("ort loeschen <Name>", "Ort entfernen"),
    ("opfer reset", "Opfer des Tages zurücksetzen"),
]
COUNTDOWN = [3600, 1800, 900, 600, 300, 180, 120, 60, 30, 10, 5, 4, 3, 2, 1]


def ago(seconds: float) -> str:
    s = int(max(0, seconds))
    if s < 3600:
        return f"{max(1, s // 60)} Min."
    if s < 86400:
        return f"{s // 3600} Std."
    d = s // 86400
    return f"{d} Tag" + ("en" if d != 1 else "")


def duration(seconds: float) -> str:
    h, m = divmod(int(seconds) // 60, 60)
    return f"{h} Std. {m} Min." if h else f"{m} Min."


def left(seconds: int) -> str:
    if seconds >= 60:
        m = seconds // 60
        return f"{m} Minute" + ("n" if m != 1 else "")
    return f"{seconds} Sekunde" + ("n" if seconds != 1 else "")


class AdminCommands:
    def __init__(self, ex):
        self.ex = ex                 # extras.Extras
        self.restart_task: asyncio.Task | None = None
        self.restart_info: dict = {}

    @property
    def data(self) -> dict:
        return self.ex.store.data

    # ---------- Antworten im Spiel ----------
    async def rcon(self, cmd: str) -> str:
        try:
            return await self.ex.rcon.command(cmd)
        except Exception as e:
            log.warning("RCON fehlgeschlagen (%s): %s", cmd[:40], e)
            return ""

    async def reply(self, player: str, *parts, color: str = "gray"):
        """Antwort nur an den Admin. parts: Texte oder fertige Text-Komponenten (dicts)."""
        if player == "Konsole":
            log.info("/kb: %s", "".join(p if isinstance(p, str) else p.get("text", "") for p in parts))
            return
        comp = ["", {"text": "[KB] ", "color": "dark_aqua", "bold": True}]
        comp += [{"text": p, "color": color} if isinstance(p, str) else p for p in parts]
        await self.rcon(f"tellraw {player} " + json.dumps(comp, ensure_ascii=False))

    async def broadcast(self, *parts):
        comp = [""] + [p if isinstance(p, dict) else {"text": p} for p in parts]
        await self.rcon("tellraw @a " + json.dumps(comp, ensure_ascii=False))

    async def audit(self, player: str, text: str):
        """Admin-Aktionen aus dem Spiel im Admin-Kanal festhalten."""
        await self.ex.send(self.ex.admin_channel, f"🛠️ **{discord.utils.escape_markdown(player)}** im Spiel: {text}")

    # ---------- Einstieg ----------
    async def handle(self, player: str, text: str):
        args = text.split()
        cmd = args[0].lower() if args else "hilfe"
        rest = args[1:]
        handler = {
            "hilfe": self.help, "restart": self.restart, "ankuendigung": self.announce, "backup": self.backup,
            "seen": self.seen, "meldungen": self.reports, "meldung": self.report_done, "ort": self.place,
            "opfer": self.victim,
        }.get(cmd, self.help)
        try:
            await handler(player, rest, text)
        except Exception as e:
            log.exception("/kb %s fehlgeschlagen", text)
            await self.reply(player, f"Fehler: {e}", color="red")

    async def help(self, player, rest, raw):
        await self.reply(player, "Admin-Befehle (Tab vervollständigt):", color="white")
        for syntax, what in HELP:
            await self.reply(player, {"text": "/kb " + syntax, "color": "aqua",
                                      "click_event": {"action": "suggest_command", "command": "/kb " + syntax.split(" <")[0].split(" [")[0] + " "}},
                             f"  {what}")

    # ---------- Neustart mit Countdown ----------
    async def restart(self, player, rest, raw):
        if rest and rest[0].lower() == "abbrechen":
            if not self.restart_task or self.restart_task.done():
                return await self.reply(player, "Es läuft kein Neustart-Countdown.", color="yellow")
            self.restart_task.cancel()
            await self.broadcast({"text": "✔ Der geplante Neustart wurde abgebrochen.", "color": "green"})
            await self.ex.send(self.ex.cfg["event_channel_id"], "✅ Der angekündigte Neustart wurde abgebrochen.")
            await self.audit(player, "Neustart abgebrochen")
            return
        if not self.ex.ptero:
            return await self.reply(player, "Pterodactyl ist nicht eingerichtet (Bot-Panel → Einstellungen → Server-Steuerung).", color="red")
        if self.restart_task and not self.restart_task.done():
            return await self.reply(player, "Ein Neustart läuft schon. Abbrechen mit /kb restart abbrechen", color="yellow")
        minutes = int(rest[0]) if rest else 5
        reason = " ".join(rest[1:]).strip()
        self.restart_task = asyncio.get_running_loop().create_task(self._countdown(player, minutes, reason))

    async def _countdown(self, player: str, minutes: int, reason: str):
        total = minutes * 60
        end = time.time() + total
        why = f" ({reason})" if reason else ""
        if total:
            await self.ex.send(self.ex.cfg["event_channel_id"],
                               f"🔄 **Neustart in {left(total)}**{why}. Angekündigt von {discord.utils.escape_markdown(player)}.")
        await self.audit(player, (f"Neustart in {left(total)}" if total else "Sofortiger Neustart") + why)
        for mark in ([total] if total else []) + [m for m in COUNTDOWN if m < total]:
            await asyncio.sleep(max(0.0, end - mark - time.time()))
            if mark >= 60 or mark in (30, 10):
                await self.broadcast({"text": "⚠ Neustart in ", "color": "gold"}, {"text": left(mark), "color": "red", "bold": True},
                                     {"text": why + ". Bitte an einen sicheren Ort gehen.", "color": "gold"})
            if mark <= 10 or mark == 60:
                await self.rcon("title @a times 0 25 5")
                await self.rcon('title @a title ' + json.dumps({"text": "Neustart", "color": "red", "bold": True}, ensure_ascii=False))
                await self.rcon('title @a subtitle ' + json.dumps({"text": f"in {left(mark)}", "color": "gold"}, ensure_ascii=False))
        await asyncio.sleep(max(0.0, end - time.time()))
        await self.broadcast({"text": "Server startet jetzt neu …", "color": "red", "bold": True})
        await self.rcon("save-all flush")
        await asyncio.sleep(2)
        try:
            await self.ex.ptero.power("restart")
        except Exception as e:
            await self.reply(player, f"Neustart über Pterodactyl fehlgeschlagen: {e}", color="red")
            await self.ex.send(self.ex.admin_channel, f"❌ Neustart aus dem Spiel fehlgeschlagen: {e}", ping_admins=True)

    # ---------- Ankündigung ----------
    async def announce(self, player, rest, raw):
        text = raw.split(" ", 1)[1].strip() if " " in raw else ""
        if not text:
            return await self.reply(player, "So geht's: /kb ankuendigung <Text>", color="yellow")
        await self.rcon("title @a times 10 100 20")
        await self.rcon("title @a title " + json.dumps({"text": "Ankündigung", "color": "gold", "bold": True}, ensure_ascii=False))
        await self.rcon("title @a subtitle " + json.dumps({"text": text if len(text) <= 60 else text[:57] + "…", "color": "white"}, ensure_ascii=False))
        await self.broadcast({"text": "📢 ", "color": "gold"}, {"text": text, "color": "gold"},
                             {"text": f"  – {player}", "color": "gray", "italic": True})
        e = discord.Embed(title="📢 Ankündigung", description=text[:4000], color=0xF1C40F)
        e.set_author(name=player, icon_url=f"https://mc-heads.net/avatar/{player}/64")
        e.timestamp = discord.utils.utcnow()
        ch = self.ex.ingame_announce_channel
        msg = await self.ex.send(ch, embed=e)
        await self.reply(player, "Angekündigt im Spiel" + (" und in Discord." if msg else ", Discord hat nicht geklappt."),
                         color="green" if msg else "yellow")

    # ---------- Backup ----------
    async def backup(self, player, rest, raw):
        if not self.ex.ptero:
            return await self.reply(player, "Pterodactyl ist nicht eingerichtet.", color="red")
        await self.reply(player, "Backup wird angelegt …")
        name = f"Ingame {datetime.now(self.ex.tz):%d.%m.%Y %H:%M} ({player})"
        try:
            b = await self.ex.ptero.backup(name)
        except Exception as e:
            hint = " (Backup-Limit in Pterodactyl auf 0?)" if "limit" in str(e).lower() or "400" in str(e) else ""
            return await self.reply(player, f"Backup fehlgeschlagen: {e}{hint}", color="red")
        await self.reply(player, f"Backup „{b.get('name', name)}“ läuft. Es erscheint gleich in Pterodactyl.", color="green")
        await self.audit(player, "Backup angelegt")

    # ---------- Spielerinfo ----------
    async def seen(self, player, rest, raw):
        if not rest:
            return await self.reply(player, "So geht's: /kb seen <Spieler>", color="yellow")
        name = rest[0]
        bot = self.ex.bot
        real = next((n for n in list(bot.sessions) + list(self.data.get("last_seen", {})) + list(self.data.get("playtime", {}))
                     if n.lower() == name.lower()), name)
        lines = []
        if real in bot.sessions:
            lines.append(("Online", f"seit {duration(time.time() - bot.sessions[real])}"))
        elif real in self.data.get("last_seen", {}):
            lines.append(("Zuletzt online", f"vor {ago(time.time() - self.data['last_seen'][real])}"))
        else:
            lines.append(("Zuletzt online", "unbekannt (vor dem Update oder nie da)"))
        try:
            pt = bot.total_playtime(real)
            if pt:
                lines.append(("Spielzeit", duration(pt)))
        except Exception:
            pass
        link = self.data["links"].get(real.lower())
        if link:
            g = bot.get_guild(self.ex.cfg["guild_id"])
            m = g.get_member(link["discord"]) if g else None
            lines.append(("Discord", f"@{m.name}" if m else f"verknüpft (ID {link['discord']})"))
        else:
            lines.append(("Discord", "nicht verknüpft"))
        victims = self.data.get("victim_counts", {}).get(real)
        if victims:
            lines.append(("Opfer des Tages", f"{victims}×"))
        await self.reply(player, {"text": real, "color": "white", "bold": True})
        for k, v in lines:
            await self.reply(player, f"{k}: ", {"text": v, "color": "white"})

    # ---------- Meldungen ----------
    def open_reports(self) -> list[tuple[str, dict]]:
        return sorted(((n, r) for n, r in self.data.get("reports", {}).items() if r.get("open")),
                      key=lambda kv: -int(kv[0]))

    async def reports(self, player, rest, raw):
        items = self.open_reports()
        if not items:
            return await self.reply(player, "Keine offenen Meldungen.", color="green")
        await self.reply(player, f"{len(items)} offene Meldung" + ("en" if len(items) != 1 else "") + " (anklicken = hinteleportieren):", color="white")
        for n, r in items[:8]:
            parts = [{"text": f"#{n} ", "color": "red", "bold": True},
                     {"text": f"{r['player']}, vor {ago(time.time() - r['t'])}: ", "color": "gray"},
                     {"text": r["text"][:70] + ("…" if len(r["text"]) > 70 else ""), "color": "white"}]
            if r.get("pos"):
                x, y, z, dim = r["pos"]
                tp = f"/execute in {dim if ':' in dim else 'minecraft:' + dim} run tp @s {x} {y} {z}"
                parts.append({"text": "  [TP]", "color": "aqua", "click_event": {"action": "run_command", "command": tp},
                              "hover_event": {"action": "show_text", "value": f"{x} {y} {z} ({dim})"}})
            parts.append({"text": "  [erledigt]", "color": "green",
                          "click_event": {"action": "suggest_command", "command": f"/kb meldung {n} erledigt "}})
            await self.reply(player, *parts)

    async def report_done(self, player, rest, raw):
        if len(rest) < 2 or not rest[0].isdigit():
            return await self.reply(player, "So geht's: /kb meldung <Nr> erledigt [Antwort]", color="yellow")
        n, answer = rest[0], " ".join(rest[2:]).strip()
        r = self.data.get("reports", {}).get(n)
        if not r:
            return await self.reply(player, f"Meldung #{n} kenne ich nicht (vor dem Update angelegt?).", color="yellow")
        if not r.get("open"):
            return await self.reply(player, f"Meldung #{n} ist schon erledigt.", color="yellow")
        r.update(open=False, done_by=player, done_at=time.time(), answer=answer)
        self.ex.store.save()
        await self.ex.close_report_message(n, r)
        note = f"Deine Meldung #{n} wurde von {player} erledigt" + (f": {answer}" if answer else ".")
        if r["player"] in self.ex.bot.sessions:
            await self.ex.tell(r["player"], note)
        else:  # beim nächsten Beitritt ausrichten
            self.data.setdefault("report_notes", {}).setdefault(r["player"], []).append(note)
            self.ex.store.save()
        await self.reply(player, f"Meldung #{n} ist erledigt.", color="green")

    # ---------- Orte ----------
    async def place(self, player, rest, raw):
        if not rest:
            return await self.reply(player, "So geht's: /kb ort <Name>  oder  /kb ort loeschen <Name>", color="yellow")
        places = self.data["places"]
        if rest[0].lower() == "loeschen":
            name = " ".join(rest[1:]).strip()
            p = places.pop(name.lower(), None)
            self.ex.store.save()
            return await self.reply(player, f"Ort „{p['name']}“ gelöscht." if p else f"Einen Ort „{name}“ gibt es nicht.",
                                    color="green" if p else "yellow")
        name = " ".join(rest).strip()[:32]
        if player == "Konsole":
            return await self.reply(player, "Geht nur im Spiel.")
        pos = await self.ex.player_pos(player)
        if not pos:
            return await self.reply(player, "Deine Position konnte ich nicht lesen.", color="red")
        x, y, z, dim = pos
        link = self.data["links"].get(player.lower())
        places[name.lower()] = {"name": name, "x": x, "y": y, "z": z, "dim": dim, "by": link["discord"] if link else 0}
        self.ex.store.save()
        note = self.ex.map_area_note(x, z) if dim == "overworld" else " Liegt nicht in der Oberwelt, das Kartenbild zeigt ihn nicht."
        await self.reply(player, f"Ort „{name}“ gespeichert: {x} {y} {z} ({dim}).", color="green")
        if note:
            await self.reply(player, note.strip().replace("⚠️ ", "").replace("**", ""), color="yellow")

    # ---------- Opfer des Tages ----------
    async def victim(self, player, rest, raw):
        if not rest or rest[0].lower() != "reset":
            return await self.reply(player, "So geht's: /kb opfer reset", color="yellow")
        name = pvp.reset_today(self.data)
        self.ex.store.save()
        await self.reply(player, f"Opfer des Tages zurückgesetzt ({name})." if name else "Heute gab es noch kein Opfer.",
                         color="green")
        if name:
            await self.audit(player, f"Opfer des Tages zurückgesetzt ({name})")
