"""Erweiterungen des Bots:
- Konto-Verknüpfung Discord <-> Minecraft, Spielzeit-Rollen, Whitelist-Anfragen, @Erwähnungen im Chat
- Spielerprofile, Bestenlisten, Wochenrückblick
- Server-Steuerung über Pterodactyl, automatischer Neustart, Crash-Bericht, Leistungswarnungen
- Orte (mit Markern auf dem Kartenbild), Meldesystem (!report), Ledger-Abfrage
- Umfragen, Verlosungen, Termine, Erinnerungen: siehe community.py
"""
import asyncio
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
import psutil
from discord import app_commands

import admincmds
import bans
import community
import ledger
import pvp
import stats
from ptero import Ptero, PteroError

log = logging.getLogger("mcbot.extras")


def _int(name: str, default: int = 0) -> int:
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name) or default)
    except ValueError:
        return default


ADMIN_CHANNEL_ID = _int("ADMIN_CHANNEL_ID")
REPORT_CHANNEL_ID = _int("REPORT_CHANNEL_ID")
RECAP_CHANNEL_ID = _int("RECAP_CHANNEL_ID")
RECAP_DAY = _int("RECAP_DAY", 6)            # 0 = Montag ... 6 = Sonntag
RECAP_HOUR = _int("RECAP_HOUR", 18)
TZ = ZoneInfo(os.getenv("TIMEZONE", "Europe/Berlin"))
LINKED_ROLE_ID = _int("LINKED_ROLE_ID")
# "10:111,50:222,100:333" = ab 10 Std Rolle 111 usw. (es gilt die höchste erreichte)
PLAYTIME_ROLES: list[tuple[float, int]] = []
for part in (os.getenv("PLAYTIME_ROLES") or "").split(","):
    if ":" in part:
        h, r = part.split(":", 1)
        try:
            PLAYTIME_ROLES.append((float(h), int(r)))
        except ValueError:
            pass
PLAYTIME_ROLES.sort()
PTERO_URL = os.getenv("PTERO_URL") or "http://host.docker.internal"
PTERO_API_KEY = os.getenv("PTERO_API_KEY", "")
PTERO_SERVER_ID = os.getenv("PTERO_SERVER_ID", "")
AUTO_RESTART = (os.getenv("AUTO_RESTART", "true").lower() == "true")
ALERT_TPS = _float("ALERT_TPS", 15)
ALERT_RAM = _float("ALERT_RAM", 92)
LEDGER_DB = os.getenv("LEDGER_DB", "")
INGAME_ANNOUNCE_CHANNEL_ID = _int("INGAME_ANNOUNCE_CHANNEL_ID")   # /kb ankuendigung (Standard: Event-Kanal)
VICTIM_CHANNEL_ID = _int("VICTIM_CHANNEL_ID")           # Ankündigung „Heutiges Opfer“ (Standard: Event-Kanal)
VICTIM_GAME = (os.getenv("VICTIM_GAME", "true").lower() == "true")   # zusätzlich im Spielchat

CODE_TTL = 600
LINK_RE = re.compile(r"^!link\s+([A-Z0-9]{6})\s*$", re.I)
REPORT_RE = re.compile(r"^!report\b\s*(.*)$", re.I)
POS_RE = re.compile(r"\[\s*(-?[\d.]+)d?,\s*(-?[\d.]+)d?,\s*(-?[\d.]+)d?\s*\]")
DIM_RE = re.compile(r'"([a-z0-9_.:/-]+)"')
MENTION_RE = re.compile(r"@([A-Za-z0-9_]{2,32})")
LEDGER_ACTIONS = {
    "block-break": "abgebaut", "block-place": "platziert", "block-change": "verändert",
    "item-insert": "eingelegt", "item-remove": "entnommen", "item-pick-up": "aufgehoben",
    "item-drop": "fallen gelassen", "entity-kill": "getötet", "entity-change": "verändert",
}
LEDGER_FILTERS = {
    "kisten": ("Kisten (eingelegt/entnommen)", ["item-insert", "item-remove"]),
    "entnommen": ("Nur aus Kisten entnommen", ["item-remove"]),
    "bloecke": ("Blöcke (abgebaut/platziert)", ["block-break", "block-place", "block-change"]),
    "items": ("Items aufgehoben/fallen gelassen", ["item-pick-up", "item-drop"]),
    "kills": ("Getötete Tiere/Mobs", ["entity-kill"]),
}
MEDALS = ["🥇", "🥈", "🥉"] + ["▫️"] * 7

EXTRAS: "Extras | None" = None


def fmt_value(category: str, value: float, fmt_duration) -> str:
    unit = stats.CATEGORIES[category][1]
    if unit == "time":
        return fmt_duration(value)
    if unit == "km":
        return f"{value:,.1f} km".replace(",", ".")
    return f"{int(value):,}".replace(",", ".")


class Extras:
    def __init__(self, bot, rcon, cfg: dict):
        """cfg: mc_dir, world_name, guild_id, event_channel_id, admin_role_id, map_public_url,
        map_id (async callable), playtime_hide, fmt_duration, is_admin, send_event"""
        global EXTRAS
        EXTRAS = self
        self.bot, self.rcon, self.cfg = bot, rcon, cfg
        self.mc_dir: Path = cfg["mc_dir"]
        self.world: str = cfg["world_name"]
        self.fmt_duration = cfg["fmt_duration"]
        self.pending: dict[str, tuple[int, str, float]] = {}   # Code -> (Discord-ID, Name, Ablauf)
        self.ptero = Ptero(PTERO_URL, PTERO_API_KEY, PTERO_SERVER_ID) \
            if PTERO_URL and PTERO_API_KEY and PTERO_SERVER_ID else None
        self.prev_online = None
        self.crash_at = 0.0
        self.restarts: list[float] = []
        self.low_tps = 0
        self.high_ram = 0
        self.last_alert: dict[str, float] = {}
        self.last_report: dict[str, float] = {}
        self._stats_cache: dict = {}
        self._stats_at = 0.0
        d = self.store.data
        d.setdefault("links", {})
        d.setdefault("places", {})
        d.setdefault("recap", {})
        d.setdefault("report_counter", 0)
        pvp.setup(d)
        d.setdefault("reports", {})          # Nr -> Meldung (für /kb meldungen)
        d.setdefault("report_notes", {})     # Spieler -> Nachrichten, die beim Beitritt ausgerichtet werden
        d.setdefault("last_seen", {})
        self._pvp_saved = 0.0
        self.tz = TZ
        self.kb = admincmds.AdminCommands(self)
        self.community = community.Community(self)

    # ---------- Helfer ----------
    @property
    def store(self):
        return self.bot.store

    @property
    def admin_channel(self) -> int:
        return ADMIN_CHANNEL_ID or self.cfg["event_channel_id"]

    async def send(self, channel_id: int, content: str | None = None, embed=None, view=None,
                   ping_admins: bool = False):
        ch = self.bot.get_channel(channel_id)
        if not ch:
            log.warning("Kanal %s nicht gefunden", channel_id)
            return None
        if ping_admins and self.cfg["admin_role_id"]:
            content = f"<@&{self.cfg['admin_role_id']}> " + (content or "")
        mentions = discord.AllowedMentions(roles=ping_admins, users=False, everyone=False)
        try:
            return await ch.send(content=content, embed=embed, view=view, allowed_mentions=mentions)
        except discord.HTTPException as e:
            log.warning("Senden fehlgeschlagen: %s", e)
            return None

    async def tell(self, player: str, text: str, color: str = "green"):
        payload = ["", {"text": "[Discord] ", "color": "blue"}, {"text": text, "color": color}]
        try:
            await self.rcon.command(f"tellraw {player} " + json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass

    async def player_pos(self, name: str) -> tuple[int, int, int, str] | None:
        try:
            pos = POS_RE.search(await self.rcon.command(f"data get entity {name} Pos"))
            dim = DIM_RE.search(await self.rcon.command(f"data get entity {name} Dimension"))
        except Exception:
            return None
        if not pos:
            return None
        x, y, z = (int(float(v)) for v in pos.groups())
        return x, y, z, (dim.group(1).replace("minecraft:", "") if dim else "overworld")

    def all_stats(self) -> dict[str, stats.PlayerStats]:
        if time.time() - self._stats_at > 60:
            self._stats_cache = stats.read_all(self.mc_dir, self.world, set(self.bot.sessions),
                                               self.cfg["playtime_without_afk"])
            self._stats_at = time.time()
        return self._stats_cache

    async def all_stats_async(self) -> dict[str, stats.PlayerStats]:
        if time.time() - self._stats_at > 60:
            self._stats_cache = await asyncio.to_thread(
                stats.read_all, self.mc_dir, self.world, set(self.bot.sessions),
                self.cfg["playtime_without_afk"])
            self._stats_at = time.time()
        return self._stats_cache

    def find_player(self, name: str) -> stats.PlayerStats | None:
        name = name.lower()
        return next((p for p in self.all_stats().values() if p.name.lower() == name), None)

    def link_of_user(self, user_id: int) -> str | None:
        return next((v["name"] for v in self.store.data["links"].values() if v["discord"] == user_id), None)

    async def map_link(self, x: int, y: int, z: int) -> str:
        base = self.cfg["map_public_url"]
        if not base.startswith(("http://", "https://")):
            return ""
        map_id = await self.cfg["map_id"]()
        return f"{base.rstrip('/')}/#{map_id}:{x}:{y}:{z}:120:0:0:0:1:flat"

    # ---------- Start ----------
    async def start(self):
        self.bot.add_dynamic_items(WhitelistButton)
        self.bot.loop.create_task(self.role_loop())
        self.bot.loop.create_task(self.recap_loop())
        await self.community.start()

    # ---------- Ereignisse aus dem Server-Log ----------
    async def on_event(self, ev) -> bool:
        """True = Ereignis ist erledigt und soll nicht normal weitergegeben werden."""
        if ev.kind == "chat":
            if (m := LINK_RE.match(ev.text)):
                await self.finish_link(ev.player, m.group(1).upper())
                return True
            if (m := REPORT_RE.match(ev.text)):
                await self.handle_report(ev.player, m.group(1).strip())
                return True
            if ev.text.startswith("!") and await self.community.on_chat(ev.player, ev.text):
                return True
        elif ev.kind == "crash":
            self.crash_at = time.time()
            self.bot.loop.create_task(self.post_crash_report())
        elif ev.kind == "join":
            self.bot.loop.create_task(self.sync_roles_for(ev.player))
            self.bot.loop.create_task(self.deliver_notes(ev.player))
        elif ev.kind == "kb":
            self.bot.loop.create_task(self.kb.handle(ev.player, ev.text))
            return True
        elif ev.kind == "pvp":
            await self.handle_pvp(ev)
            return True
        return False

    @property
    def ingame_announce_channel(self) -> int:
        return INGAME_ANNOUNCE_CHANNEL_ID or self.cfg["event_channel_id"]

    async def deliver_notes(self, player: str):
        notes = self.store.data["report_notes"].pop(player, [])
        if notes:
            self.store.save()
            await asyncio.sleep(3)          # erst nach dem Einloggen anzeigen
            for n in notes:
                await self.tell(player, n)

    async def close_report_message(self, n: str, r: dict):
        """Meldung in Discord als erledigt markieren: Embed grün, Antwort in den Thread, Thread archivieren."""
        try:
            ch = self.bot.get_channel(r["channel_id"]) or await self.bot.fetch_channel(r["channel_id"])
            msg = await ch.fetch_message(r["msg_id"])
            e = msg.embeds[0] if msg.embeds else discord.Embed(title=f"Meldung #{n}")
            e.color = 0x2ECC71
            e.title = (e.title or f"Meldung #{n}").replace("🚩", "✅", 1)
            e.add_field(name=f"Erledigt von {r['done_by']}", value=r.get("answer") or "ohne Antwort", inline=False)
            await msg.edit(embed=e)
            thread = msg.thread or ch.get_thread(msg.id)
            if thread:
                await thread.send(f"✅ Erledigt von **{discord.utils.escape_markdown(r['done_by'])}** im Spiel"
                                  + (f": {r['answer']}" if r.get("answer") else "."))
                await thread.edit(archived=True)
        except (discord.HTTPException, KeyError, IndexError) as e:
            log.warning("Meldung #%s in Discord nicht aktualisiert: %s", n, e)

    # ---------- PvP / Heutiges Opfer ----------
    async def handle_pvp(self, ev):
        try:
            dmg_s, weapon = ev.text.split(" ", 1)
            damage = float(dmg_s)
        except ValueError:
            return
        now = time.time()
        entry = pvp.record(self.store.data, now, ev.player, ev.extra, damage, weapon, TZ)
        # bei vielen Treffern nicht jedes Mal die ganze Datei schreiben
        if entry or now - self._pvp_saved > 30:
            self.store.save()
            self._pvp_saved = now
        if entry:
            await self.announce_victim(entry)

    def discord_id_of(self, mc_name: str) -> int | None:
        link = self.store.data["links"].get(mc_name.lower())
        return link["discord"] if link else None

    async def announce_victim(self, v: dict):
        count = self.store.data["victim_counts"].get(v["name"], 1)
        nth = "zum ersten Mal" if count == 1 else f"zum {count}. Mal"
        uid = self.discord_id_of(v["name"])
        who = f"<@{uid}> (**{discord.utils.escape_markdown(v['name'])}**)" if uid else \
            f"**{discord.utils.escape_markdown(v['name'])}**"
        text = (f"🎯 **Heutiges Opfer:** {who}\n"
                f"Heute als Erstes von **{discord.utils.escape_markdown(v['by'])}** getroffen "
                f"({pvp.hearts(v['damage'])} mit {pvp.weapon_name(v['weapon'])}) – {nth} Opfer des Tages.")
        ch = self.bot.get_channel(VICTIM_CHANNEL_ID or self.cfg["event_channel_id"])
        if ch:
            try:
                await ch.send(text, allowed_mentions=discord.AllowedMentions(users=True, roles=False, everyone=False))
            except discord.HTTPException as e:
                log.warning("Opfer-Ankündigung fehlgeschlagen: %s", e)
        if VICTIM_GAME:
            payload = ["", {"text": "⚔ Heutiges Opfer: ", "color": "gold", "bold": True},
                       {"text": v["name"], "color": "red", "bold": True},
                       {"text": f" – als Erstes von {v['by']} getroffen ({nth})", "color": "gray"}]
            try:
                await self.rcon.command("tellraw @a " + json.dumps(payload, ensure_ascii=False))
            except Exception:
                pass

    def format_chat(self, raw: str) -> tuple[str, discord.AllowedMentions]:
        """Minecraft-Chat für Discord: Markdown entschärfen, @Name verknüpfter Spieler pingen."""
        links = {v["name"].lower(): v["discord"] for v in self.store.data["links"].values()}
        out, users, last = [], [], 0
        for m in MENTION_RE.finditer(raw):
            uid = links.get(m.group(1).lower())
            if not uid:
                continue
            out.append(discord.utils.escape_markdown(raw[last:m.start()]))
            out.append(f"<@{uid}>")
            users.append(discord.Object(id=uid))
            last = m.end()
        out.append(discord.utils.escape_markdown(raw[last:]))
        return "".join(out), discord.AllowedMentions(users=users, roles=False, everyone=False)

    # ---------- Verknüpfung ----------
    def new_code(self, user_id: int, name: str) -> str:
        now = time.time()
        self.pending = {c: v for c, v in self.pending.items() if v[2] > now and v[0] != user_id}
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        self.pending[code] = (user_id, name.lower(), now + CODE_TTL)
        return code

    async def finish_link(self, player: str, code: str):
        entry = self.pending.get(code)
        if not entry or entry[2] < time.time():
            await self.tell(player, "Dieser Code ist ungültig oder abgelaufen. Erzeuge in Discord mit /verknuepfen einen neuen.", "red")
            return
        user_id, wanted, _ = entry
        if wanted != player.lower():
            await self.tell(player, f"Dieser Code gehört zu einem anderen Minecraft-Namen.", "red")
            return
        del self.pending[code]
        links = self.store.data["links"]
        for key in [k for k, v in links.items() if v["discord"] == user_id]:
            del links[key]
        links[player.lower()] = {"discord": user_id, "name": player, "since": int(time.time())}
        self.store.save()
        user = self.bot.get_user(user_id)
        await self.tell(player, f"Verknüpft mit Discord-Konto {user.name if user else user_id}!")
        await self.sync_roles_for(player)
        log.info("Verknüpft: %s <-> %s", player, user_id)

    # ---------- Rollen ----------
    async def sync_roles_for(self, player: str):
        link = self.store.data["links"].get(player.lower())
        if link:
            await self.sync_member(link["discord"], link["name"])

    async def sync_member(self, user_id: int, name: str | None):
        if not (LINKED_ROLE_ID or PLAYTIME_ROLES):
            return
        guild = self.bot.get_guild(self.cfg["guild_id"])
        if not guild:
            return
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.HTTPException:
                return
        managed = {LINKED_ROLE_ID} | {r for _, r in PLAYTIME_ROLES}
        managed.discard(0)
        desired = set()
        if name:
            if LINKED_ROLE_ID:
                desired.add(LINKED_ROLE_ID)
            hours = self.bot.total_playtime(name) / 3600
            reached = [r for h, r in PLAYTIME_ROLES if hours >= h]
            if reached:
                desired.add(reached[-1])
        current = {r.id for r in member.roles}
        add = [guild.get_role(r) for r in desired - current]
        remove = [guild.get_role(r) for r in (managed - desired) & current]
        try:
            if any(add):
                await member.add_roles(*[r for r in add if r], reason="Minecraft-Verknüpfung/Spielzeit")
            if any(remove):
                await member.remove_roles(*[r for r in remove if r], reason="Minecraft-Verknüpfung/Spielzeit")
        except discord.Forbidden:
            log.warning("Rollen konnten nicht vergeben werden: Bot braucht 'Rollen verwalten' "
                        "und muss über den Rollen stehen")

    async def role_loop(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            for link in list(self.store.data["links"].values()):
                try:
                    await self.sync_member(link["discord"], link["name"])
                except Exception:
                    log.exception("Rollen-Abgleich fehlgeschlagen")
                await asyncio.sleep(1)
            await asyncio.sleep(600)

    # ---------- Meldungen ----------
    async def handle_report(self, player: str, text: str):
        if len(text) < 3:
            await self.tell(player, "So geht's: !report <was ist passiert>", "yellow")
            return
        if time.time() - self.last_report.get(player, 0) < 60:
            await self.tell(player, "Bitte warte eine Minute bis zur nächsten Meldung.", "yellow")
            return
        self.last_report[player] = time.time()
        self.store.data["report_counter"] += 1
        n = self.store.data["report_counter"]
        self.store.save()
        pos = await self.player_pos(player)
        e = discord.Embed(title=f"🚩 Meldung #{n} von {player}", description=text[:2000], color=0xE74C3C)
        if pos:
            x, y, z, dim = pos
            loc = f"`{x} {y} {z}` ({dim})"
            link = await self.map_link(x, y, z) if dim == "overworld" else ""
            e.add_field(name="Position", value=f"[{loc}]({link})" if link else loc)
        e.timestamp = discord.utils.utcnow()
        msg = await self.send(REPORT_CHANNEL_ID or self.admin_channel, embed=e, ping_admins=True)
        if msg:
            self.store.data["reports"][str(n)] = {"player": player, "text": text[:500], "t": time.time(), "pos": list(pos) if pos else None,
                                                   "channel_id": msg.channel.id, "msg_id": msg.id, "open": True}
            reports = self.store.data["reports"]
            if len(reports) > 300:      # alte, erledigte Meldungen vergessen
                for k in sorted((k for k, v in reports.items() if not v.get("open")), key=int)[:len(reports) - 300]:
                    del reports[k]
            self.store.save()
            try:
                await msg.create_thread(name=f"Meldung #{n} – {player}"[:90], auto_archive_duration=10080)
            except discord.HTTPException:
                pass
            await self.tell(player, f"Danke! Deine Meldung #{n} ist beim Team angekommen.")
        else:
            await self.tell(player, "Die Meldung konnte nicht zugestellt werden.", "red")

    # ---------- Server-Überwachung ----------
    async def on_status(self, info: dict, maintenance: bool, announced_stop: bool):
        online = info.get("online", False)
        # Unerwartet offline -> automatischer Neustart
        if self.prev_online and not online and not maintenance:
            crashed = time.time() - self.crash_at < 300
            if (crashed or not announced_stop) and AUTO_RESTART and self.ptero:
                self.bot.loop.create_task(self.auto_restart())
        self.prev_online = online

        if not online:
            self.low_tps = 0
            return
        mspt = info.get("mspt")
        if mspt:
            tps = min(20.0, 1000 / mspt)
            self.low_tps = self.low_tps + 1 if tps < ALERT_TPS else 0
            if self.low_tps == 3:
                await self.alert("tps", f"⚠️ **Server laggt:** seit 3 Prüfungen unter {ALERT_TPS:g} TPS "
                                        f"(aktuell {tps:.1f} TPS, {mspt:.0f} ms/Tick).")
        ram = psutil.virtual_memory().percent
        self.high_ram = self.high_ram + 1 if ram > ALERT_RAM else 0
        if self.high_ram == 3:
            await self.alert("ram", f"⚠️ **Arbeitsspeicher knapp:** {ram:.0f} % des Hosts belegt.")

    async def alert(self, kind: str, text: str):
        if time.time() - self.last_alert.get(kind, 0) < 1800:
            return
        self.last_alert[kind] = time.time()
        await self.send(self.admin_channel, text, ping_admins=True)

    async def auto_restart(self):
        await asyncio.sleep(60)
        self.restarts = [t for t in self.restarts if time.time() - t < 3600]
        if len(self.restarts) >= 3:
            await self.alert("restart", "🛑 **Kein automatischer Neustart:** schon 3 Neustarts in der "
                                        "letzten Stunde. Bitte Logs prüfen.")
            return
        try:
            state = await self.ptero.state()
            if state != "offline":
                return   # Pterodactyl startet selbst neu oder jemand war schneller
            await self.ptero.power("start")
        except PteroError as e:
            await self.alert("restart-fail", f"❌ Automatischer Neustart fehlgeschlagen: {e}")
            return
        self.restarts.append(time.time())
        await self.send(self.cfg["event_channel_id"], "🔄 **Server wird nach einem Ausfall automatisch neu gestartet.**")

    async def post_crash_report(self):
        await asyncio.sleep(5)
        folder = self.mc_dir / "crash-reports"
        try:
            newest = max(folder.glob("*.txt"), key=lambda p: p.stat().st_mtime)
        except (ValueError, OSError):
            return
        if time.time() - newest.stat().st_mtime > 600:
            return
        lines = newest.read_text(encoding="utf-8", errors="replace").splitlines()
        desc = next((l.split(":", 1)[1].strip() for l in lines if l.startswith("Description:")), "?")
        start = next((i for i, l in enumerate(lines) if l.startswith("Description:")), 0)
        excerpt = "\n".join(l for l in lines[start + 1:start + 16] if l.strip())[:1500]
        e = discord.Embed(title="💥 Absturzbericht", color=0xE74C3C,
                          description=f"**{discord.utils.escape_markdown(desc)}**\n```\n{excerpt}\n```")
        e.set_footer(text=newest.name)
        ch = self.bot.get_channel(self.admin_channel)
        if ch:
            try:
                await ch.send(embed=e, file=discord.File(str(newest)))
            except discord.HTTPException:
                await self.send(self.admin_channel, embed=e)

    # ---------- Wochenrückblick ----------
    async def recap_loop(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await self.maybe_recap()
            except Exception:
                log.exception("Wochenrückblick fehlgeschlagen")
            await asyncio.sleep(300)

    async def maybe_recap(self):
        recap = self.store.data["recap"]
        players = await self.all_stats_async()
        if not players:
            return
        if not recap.get("snapshot"):
            recap["snapshot"] = stats.snapshot(players)
            recap["at"] = time.time()
            self.store.save()
            return
        now = datetime.now(TZ)
        if now.weekday() != RECAP_DAY or now.hour != RECAP_HOUR or recap.get("last") == now.date().isoformat():
            return
        embed = self.build_recap(recap, players)
        await self.send(RECAP_CHANNEL_ID or self.cfg["event_channel_id"], embed=embed)
        recap.update(snapshot=stats.snapshot(players), at=time.time(), last=now.date().isoformat())
        self.store.save()

    def build_recap(self, recap: dict, players: dict) -> discord.Embed:
        hide = self.cfg["playtime_hide"]
        old = recap.get("snapshot", {})
        deltas = stats.weekly_deltas(old, {u: p for u, p in players.items() if p.name.lower() not in hide})
        start = datetime.fromtimestamp(recap.get("at", time.time()), TZ)
        end = datetime.now(TZ)
        e = discord.Embed(title="📅 Wochenrückblick", color=0x9B59B6,
                          description=f"{start:%d.%m.} bis {end:%d.%m.%Y}")
        total = sum(v for _, v in deltas["spielzeit"])
        active = len(deltas["spielzeit"])
        new = [p.name for u, p in players.items() if u not in old and p.name.lower() not in hide]
        summary = f"**{active}** Spieler waren aktiv, zusammen **{self.fmt_duration(total)}** Spielzeit."
        if new:
            summary += f"\nNeu dabei: {', '.join(discord.utils.escape_markdown(n) for n in new[:10])} 👋"
        e.add_field(name="Überblick", value=summary, inline=False)
        titles = {"spielzeit": "⏱️ Aktivste Spieler", "tode": "💀 Meiste Tode", "strecke": "🧭 Weitester Weg",
                  "mobkills": "⚔️ Mob-Jäger", "diamanten": "💎 Diamanten", "advancements": "🏆 Neue Advancements"}
        for cat, title in titles.items():
            rows = deltas[cat][:3]
            if not rows:
                continue
            e.add_field(name=title, inline=True, value="\n".join(
                f"{MEDALS[i]} {discord.utils.escape_markdown(n)} – {fmt_value(cat, v, self.fmt_duration)}"
                for i, (n, v) in enumerate(rows)))
        e.set_footer(text="Nächster Rückblick in einer Woche")
        return e

    # ---------- Orte ----------
    def map_places(self) -> list[dict]:
        return [p for p in self.store.data["places"].values()
                if str(p.get("dim", "overworld")).replace("minecraft:", "") == "overworld"]

    @staticmethod
    def map_area_note(x: int, z: int) -> str:
        """Hinweis, falls ein Ort außerhalb des Kartenausschnitts liegt."""
        center, radius = os.getenv("MAP_CENTER", ""), int(float(os.getenv("MAP_RADIUS", "1500") or 1500))
        if not center:
            return ""
        try:
            cx, cz = (float(v) for v in center.split(","))
        except ValueError:
            return ""
        if abs(x - cx) <= radius and abs(z - cz) <= radius:
            return ""
        return (f"\n⚠️ Der Ort liegt außerhalb des Kartenbilds (Ausschnitt: {radius} Blöcke um "
                f"{int(cx)}, {int(cz)}). Er erscheint nur auf der Live-Karte-Verlinkung.")


# ---------- Whitelist-Anfrage: dauerhafte Knöpfe ----------
class WhitelistButton(discord.ui.DynamicItem[discord.ui.Button],
                      template=r"wlreq:(?P<act>[ar]):(?P<uid>\d+):(?P<name>\.?\w{1,16})"):
    def __init__(self, act: str, uid: int, name: str):
        approve = act == "a"
        super().__init__(discord.ui.Button(
            label="Freischalten" if approve else "Ablehnen",
            style=discord.ButtonStyle.success if approve else discord.ButtonStyle.danger,
            custom_id=f"wlreq:{act}:{uid}:{name}"))
        self.act, self.uid, self.name = act, int(uid), name

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["act"], int(match["uid"]), match["name"])

    async def callback(self, interaction: discord.Interaction):
        ex = EXTRAS
        if not ex or not ex.cfg["is_admin"](interaction):
            return await interaction.response.send_message("⛔ Nur Admins können das entscheiden.", ephemeral=True)
        approve = self.act == "a"
        if approve:
            try:
                out = await ex.rcon.command(f"whitelist add {self.name}")
            except Exception as e:
                return await interaction.response.send_message(f"🔴 Server nicht erreichbar: {e}", ephemeral=True)
            result = f"✅ Freigeschaltet von {interaction.user.mention}\n`{out.strip()[:200]}`"
        else:
            result = f"❌ Abgelehnt von {interaction.user.mention}"
        embed = interaction.message.embeds[0] if interaction.message.embeds else discord.Embed()
        embed.color = 0x2ECC71 if approve else 0x95A5A6
        embed.add_field(name="Entscheidung", value=result, inline=False)
        await interaction.response.edit_message(embed=embed, view=None)
        # ohne Members-Intent ist der Nutzer oft nicht im Cache -> notfalls von Discord holen
        try:
            user = ex.bot.get_user(self.uid) or await ex.bot.fetch_user(self.uid)
            await user.send(f"Deine Anfrage für **{self.name}** auf dem Minecraft-Server wurde "
                            + ("**angenommen**. Viel Spaß! 🎉" if approve else "leider **abgelehnt**."))
        except discord.HTTPException as e:
            log.info("Whitelist-DM an %s nicht möglich: %s", self.uid, e)
            await interaction.followup.send(
                f"ℹ️ <@{self.uid}> konnte keine Direktnachricht bekommen (DMs von Servermitgliedern sind "
                "bei ihm/ihr wohl ausgeschaltet). Sag ihm/ihr bitte selbst Bescheid.", ephemeral=True)


class ConfirmView(discord.ui.View):
    def __init__(self, user_id: int):
        super().__init__(timeout=60)
        self.user_id = user_id
        self.ok: bool | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.user_id

    @discord.ui.button(label="Ja, ausführen", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, _):
        self.ok = True
        await interaction.response.edit_message(content="⏳ Wird ausgeführt …", view=None)
        self.stop()

    @discord.ui.button(label="Abbrechen", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, _):
        self.ok = False
        await interaction.response.edit_message(content="Abgebrochen.", view=None)
        self.stop()


# ---------- Slash-Befehle ----------
def register(tree: app_commands.CommandTree, ex_getter, admin_only):
    """ex_getter() liefert die Extras-Instanz (wird erst beim Start angelegt)."""

    def ex() -> Extras:
        return ex_getter()

    # --- Verknüpfung ---
    @tree.command(name="verknuepfen", description="Verknüpft deinen Discord-Account mit deinem Minecraft-Namen")
    @app_commands.describe(minecraft_name="Dein Name im Spiel")
    async def cmd_link(interaction: discord.Interaction, minecraft_name: str):
        if not re.fullmatch(r"\.?\w{3,16}", minecraft_name):
            return await interaction.response.send_message("Das ist kein gültiger Minecraft-Name.", ephemeral=True)
        code = ex().new_code(interaction.user.id, minecraft_name)
        await interaction.response.send_message(
            f"Schreib **auf Survival** in den Spiel-Chat:\n```\n!link {code}\n```"
            f"Der Code gilt 10 Minuten und nur für **{minecraft_name}**.", ephemeral=True)

    @tree.command(name="entknuepfen", description="Hebt die Verknüpfung mit deinem Minecraft-Namen auf")
    async def cmd_unlink(interaction: discord.Interaction):
        links = ex().store.data["links"]
        keys = [k for k, v in links.items() if v["discord"] == interaction.user.id]
        if not keys:
            return await interaction.response.send_message("Du bist mit keinem Minecraft-Namen verknüpft.", ephemeral=True)
        for k in keys:
            del links[k]
        ex().store.save()
        await ex().sync_member(interaction.user.id, None)
        await interaction.response.send_message("Verknüpfung aufgehoben.", ephemeral=True)

    @tree.command(name="verknuepfung-setzen", description="[Admin] Verknüpft einen Discord-Nutzer von Hand")
    @app_commands.describe(nutzer="Discord-Nutzer", minecraft_name="Minecraft-Name")
    @admin_only
    async def cmd_link_admin(interaction: discord.Interaction, nutzer: discord.Member, minecraft_name: str):
        if not re.fullmatch(r"\.?\w{3,16}", minecraft_name):
            return await interaction.response.send_message("Das ist kein gültiger Minecraft-Name.", ephemeral=True)
        links = ex().store.data["links"]
        for k in [k for k, v in links.items() if v["discord"] == nutzer.id]:
            del links[k]
        links[minecraft_name.lower()] = {"discord": nutzer.id, "name": minecraft_name, "since": int(time.time())}
        ex().store.save()
        await ex().sync_member(nutzer.id, minecraft_name)
        await interaction.response.send_message(f"🔗 {nutzer.mention} ist jetzt mit **{minecraft_name}** verknüpft.",
                                                ephemeral=True)

    @tree.command(name="whitelist-anfrage", description="Bitte um Freischaltung auf dem Minecraft-Server")
    @app_commands.describe(minecraft_name="Dein Minecraft-Name (Java Edition)")
    async def cmd_wl_request(interaction: discord.Interaction, minecraft_name: str):
        if not re.fullmatch(r"\.?\w{3,16}", minecraft_name):
            return await interaction.response.send_message("Das ist kein gültiger Minecraft-Name.", ephemeral=True)
        e = discord.Embed(title="📝 Whitelist-Anfrage", color=0xF1C40F,
                          description=f"{interaction.user.mention} möchte als **{minecraft_name}** spielen.")
        e.set_thumbnail(url=f"https://mc-heads.net/avatar/{minecraft_name}/64")
        e.timestamp = discord.utils.utcnow()
        view = discord.ui.View(timeout=None)
        view.add_item(WhitelistButton("a", interaction.user.id, minecraft_name))
        view.add_item(WhitelistButton("r", interaction.user.id, minecraft_name))
        msg = await ex().send(ex().admin_channel, embed=e, view=view, ping_admins=True)
        await interaction.response.send_message(
            "✅ Anfrage ist beim Team. Du bekommst eine Direktnachricht, sobald entschieden ist."
            if msg else "❌ Die Anfrage konnte nicht zugestellt werden.", ephemeral=True)

    # --- Profile und Bestenlisten ---
    @tree.command(name="profil", description="Zeigt das Profil eines Spielers")
    @app_commands.describe(spieler="Minecraft-Name (leer = dein verknüpfter Name)")
    async def cmd_profile(interaction: discord.Interaction, spieler: str | None = None):
        await interaction.response.defer()
        name = spieler or ex().link_of_user(interaction.user.id)
        if not name:
            return await interaction.followup.send(
                "Gib einen Spielernamen an oder verknüpfe dich zuerst mit `/verknuepfen`.")
        await ex().all_stats_async()
        p = ex().find_player(name)
        if not p or p.name.lower() in ex().cfg["playtime_hide"]:
            return await interaction.followup.send(f"Zu **{discord.utils.escape_markdown(name)}** gibt es keine Daten.")
        fd = ex().fmt_duration
        online = p.name in ex().bot.sessions
        e = discord.Embed(title=f"{'🟢' if online else '⚪'} {p.name}", color=0x2ECC71 if online else 0x95A5A6)
        e.set_thumbnail(url=f"https://mc-heads.net/avatar/{p.uuid}/100")
        e.add_field(name="Spielzeit", value=fd(ex().bot.total_playtime(p.name)))
        tracked = ex().bot.tracked(p.name)
        if tracked and tracked.afk >= 60:
            e.add_field(name="Davon AFK", value=fd(tracked.afk))
        if p.first_join:
            e.add_field(name="Dabei seit", value=f"<t:{int(p.first_join)}:D>")
        e.add_field(name="Zuletzt online", value="jetzt" if online else
                    (f"<t:{int(p.last_join)}:R>" if p.last_join else "?"))
        e.add_field(name="Tode", value=fmt_value("tode", p.deaths, fd))
        e.add_field(name="Besiegte Mobs", value=fmt_value("mobkills", p.mob_kills, fd))
        e.add_field(name="Advancements", value=str(p.advancements))
        e.add_field(name="Strecke", value=fmt_value("strecke", p.distance_km, fd))
        e.add_field(name="Abgebaute Blöcke", value=fmt_value("abbau", p.mined, fd))
        e.add_field(name="Diamanten", value=fmt_value("diamanten", p.diamonds, fd))
        link = ex().store.data["links"].get(p.name.lower())
        if link:
            e.set_footer(text="Mit Discord verknüpft")
            e.description = f"Discord: <@{link['discord']}>"
        await interaction.followup.send(embed=e, allowed_mentions=discord.AllowedMentions.none())

    # --- Bann-Auskunft ---
    @tree.command(name="bann", description="Zeigt, ob und wie lange du noch vom Minecraft-Server gebannt bist")
    @app_commands.describe(spieler="Minecraft-Name (leer = dein verknüpfter Name)")
    async def cmd_ban(interaction: discord.Interaction, spieler: str | None = None):
        own = ex().link_of_user(interaction.user.id)
        name = (spieler or own or "").strip()
        if not name:
            return await interaction.response.send_message(
                "Gib deinen Minecraft-Namen an: `/bann spieler:DeinName`", ephemeral=True)
        if not re.fullmatch(r"\.?\w{3,16}", name):
            return await interaction.response.send_message("Das ist kein gültiger Minecraft-Name.", ephemeral=True)
        mc_dir = ex().cfg["mc_dir"]
        try:
            ban = bans.find_ban(mc_dir, ex().cfg["fiw_dir"], name, stats.load_usercache(mc_dir))
        except (OSError, ValueError) as e:
            log.warning("Bannliste nicht lesbar: %s", e)
            return await interaction.response.send_message(
                "❌ Die Bannliste ist gerade nicht lesbar. Frag bitte das Team.", ephemeral=True)
        shown = discord.utils.escape_markdown(name)
        if not ban:
            return await interaction.response.send_message(f"✅ **{shown}** ist nicht gebannt.", ephemeral=True)
        e = discord.Embed(title="🔨 Gebannt", color=0xE74C3C, description=f"**{shown}** ist vom Server gebannt.")
        if ban["expires"]:
            # aufrunden, damit nie "0 Min" dasteht
            rest = ex().fmt_duration(ban["expires"] - time.time() + 59)
            e.add_field(name="Noch", value=rest)
            e.add_field(name="Endet", value=f"<t:{int(ban['expires'])}:f>\n<t:{int(ban['expires'])}:R>")
        elif ban["expires_raw"]:
            e.add_field(name="Endet", value=discord.utils.escape_markdown(ban["expires_raw"])[:200])
        else:
            e.add_field(name="Dauer", value="dauerhaft")
        if ban["created"]:
            e.add_field(name="Gebannt seit", value=f"<t:{int(ban['created'])}:f>")
        # Den Grund sehen nur die Person selbst und Admins
        if ban["reason"] and (ex().cfg["is_admin"](interaction) or (own and own.lower() == name.lower())):
            e.add_field(name="Grund", value=discord.utils.escape_markdown(ban["reason"])[:1024], inline=False)
        await interaction.response.send_message(embed=e, ephemeral=True)

    @tree.command(name="bestenliste", description="Top 10 in einer Kategorie")
    @app_commands.choices(kategorie=[app_commands.Choice(name=v[0], value=k) for k, v in stats.CATEGORIES.items()])
    async def cmd_board(interaction: discord.Interaction, kategorie: app_commands.Choice[str]):
        await interaction.response.defer()
        players = await ex().all_stats_async()
        cat = kategorie.value
        if cat == "spielzeit":   # gleicher Wert wie /spielzeit (inkl. laufender Sitzungen)
            for p in players.values():
                p.playtime = ex().bot.total_playtime(p.name)
        rows = stats.leaderboard(players, cat, ex().cfg["playtime_hide"])
        if not rows:
            return await interaction.followup.send("Noch keine Daten.")
        lines = [f"{MEDALS[i]} **{discord.utils.escape_markdown(n)}** – {fmt_value(cat, v, ex().fmt_duration)}"
                 for i, (n, v) in enumerate(rows)]
        e = discord.Embed(title=f"🏆 {kategorie.name}", description="\n".join(lines), color=0xF1C40F)
        await interaction.followup.send(embed=e)

    # --- PvP ---
    @tree.command(name="pvp", description="Wer hat wem wie viel Schaden gemacht")
    @app_commands.describe(spieler="Nur Treffer von oder gegen diesen Spieler", tage="Zeitraum (Standard 7 Tage)")
    async def cmd_pvp(interaction: discord.Interaction, spieler: str | None = None,
                      tage: app_commands.Range[int, 1, 90] = 7):
        data = ex().store.data
        s = pvp.summary(data, time.time() - tage * 86400, spieler.strip() if spieler else None)
        esc = discord.utils.escape_markdown
        if not s["recent"]:
            hint = "" if data["pvp_hits"] else "\n-# Noch nie ein Treffer erfasst – ist der PvPLog-Mod auf dem Server installiert?"
            return await interaction.response.send_message(
                f"Keine Treffer{f' mit {esc(spieler)}' if spieler else ''} in den letzten {tage} Tagen.{hint}")
        e = discord.Embed(title="⚔️ PvP" + (f" – {spieler}" if spieler else ""), color=0xC0392B)
        e.add_field(name="Wer → wem", inline=False, value="\n".join(
            f"**{esc(a)}** → **{esc(v)}**: {pvp.hearts(x['damage'])} in {x['hits']} Treffer{'n' if x['hits'] != 1 else ''}"
            for (a, v), x in s["pairs"][:10]))
        e.add_field(name="Am meisten ausgeteilt", value="\n".join(
            f"{MEDALS[i]} {esc(n)} – {pvp.hearts(d)}" for i, (n, d) in enumerate(s["dealt"][:5])))
        e.add_field(name="Am meisten eingesteckt", value="\n".join(
            f"{MEDALS[i]} {esc(n)} – {pvp.hearts(d)}" for i, (n, d) in enumerate(s["taken"][:5])))
        e.add_field(name="Letzte Treffer", inline=False, value="\n".join(
            f"<t:{int(t)}:R> **{esc(a)}** → **{esc(v)}** {pvp.hearts(d)} ({pvp.weapon_name(w)})"
            for t, a, v, d, w in s["recent"][:8]))
        e.set_footer(text=f"Letzte {tage} Tage · 1 ❤ = 2 Schaden, nach Rüstung")
        await interaction.response.send_message(embed=e, allowed_mentions=discord.AllowedMentions.none())

    @tree.command(name="opfer", description="Heutiges Opfer und wer es wie oft schon war")
    async def cmd_victim(interaction: discord.Interaction):
        data = ex().store.data
        esc = discord.utils.escape_markdown
        today = datetime.now(TZ).date().isoformat()
        v = data["victim_today"]
        if v.get("date") == today:
            head = (f"🎯 Heute: **{esc(v['name'])}** – <t:{int(v['at'])}:t> von **{esc(v['by'])}** getroffen "
                    f"({pvp.hearts(v['damage'])} mit {pvp.weapon_name(v['weapon'])})")
        else:
            head = "🎯 Heute hat es noch niemanden erwischt."
        ranking = sorted(data["victim_counts"].items(), key=lambda kv: -kv[1])[:10]
        lines = [f"{MEDALS[i]} **{esc(n)}** – {c}×" for i, (n, c) in enumerate(ranking)]
        e = discord.Embed(title="Opfer des Tages", color=0xE67E22,
                          description=head + ("\n\n" + "\n".join(lines) if lines else ""))
        await interaction.response.send_message(embed=e, allowed_mentions=discord.AllowedMentions.none())

    @tree.command(name="rueckblick", description="[Admin] Vorschau des Wochenrückblicks (setzt nichts zurück)")
    @admin_only
    async def cmd_recap(interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        players = await ex().all_stats_async()
        recap = ex().store.data["recap"]
        if not recap.get("snapshot"):
            return await interaction.followup.send("Noch kein Ausgangswert gespeichert, der erste Rückblick "
                                                   "kommt eine Woche nach dem Bot-Start.", ephemeral=True)
        await interaction.followup.send(embed=ex().build_recap(recap, players), ephemeral=True)

    # --- Server-Steuerung ---
    @tree.command(name="server", description="[Admin] Server steuern (Pterodactyl)")
    @app_commands.choices(aktion=[
        app_commands.Choice(name="Status", value="status"),
        app_commands.Choice(name="Starten", value="start"),
        app_commands.Choice(name="Neustarten", value="restart"),
        app_commands.Choice(name="Stoppen", value="stop"),
        app_commands.Choice(name="Backup erstellen", value="backup"),
    ])
    @admin_only
    async def cmd_server(interaction: discord.Interaction, aktion: app_commands.Choice[str]):
        p = ex().ptero
        if not p:
            return await interaction.response.send_message(
                "Die Server-Steuerung ist nicht eingerichtet (PTERO_URL, PTERO_API_KEY, PTERO_SERVER_ID).",
                ephemeral=True)
        act = aktion.value
        if act in ("stop", "restart"):
            view = ConfirmView(interaction.user.id)
            await interaction.response.send_message(f"Server wirklich **{aktion.name.lower()}**?",
                                                    view=view, ephemeral=True)
            await view.wait()
            if not view.ok:
                return
            send = interaction.edit_original_response
        else:
            await interaction.response.defer(ephemeral=True)
            send = interaction.followup.send
        try:
            if act == "status":
                state = await p.state()
                names = {"running": "🟢 läuft", "starting": "🟡 startet", "stopping": "🟠 fährt herunter",
                         "offline": "🔴 aus"}
                return await send(content=f"Server: {names.get(state, state)}")
            if act == "backup":
                b = await p.backup(f"Discord {datetime.now(TZ):%d.%m.%Y %H:%M}")
                return await send(content=f"💾 Backup **{b.get('name', '')}** wurde gestartet. "
                                          "Es erscheint gleich im Panel unter Backups.")
            await p.power(act)
            labels = {"start": "▶️ Server wird gestartet", "restart": "🔄 Server wird neu gestartet",
                      "stop": "⏹️ Server wird gestoppt"}
            await send(content=labels[act])
            if act in ("stop", "restart"):
                ex().bot.announced_stop = True   # kein Auto-Neustart, keine Warnung
            await ex().send(ex().cfg["event_channel_id"], f"{labels[act]} (durch {interaction.user.display_name})")
        except PteroError as e:
            await send(content=f"❌ {e}")

    # --- Ledger ---
    @tree.command(name="ledger", description="[Admin] Wer hat an dieser Stelle etwas verändert?")
    @app_commands.describe(x="X-Koordinate", y="Y-Koordinate (leer = alle Höhen)", z="Z-Koordinate",
                           radius="Umkreis in Blöcken (Standard 3, höchstens 256)", tage="Wie viele Tage zurück (Standard 7)",
                           art="Nur bestimmte Aktionen zeigen", spieler="Nur Aktionen dieses Spielers",
                           anzahl="Wie viele Einträge (Standard 15)")
    @app_commands.choices(art=[app_commands.Choice(name=n, value=v) for v, (n, _) in LEDGER_FILTERS.items()])
    @admin_only
    async def cmd_ledger(interaction: discord.Interaction, x: int, z: int, y: int | None = None,
                         radius: app_commands.Range[int, 0, 256] = 3, tage: app_commands.Range[int, 1, 365] = 7,
                         art: app_commands.Choice[str] | None = None, spieler: str | None = None,
                         anzahl: app_commands.Range[int, 5, 30] = 15):
        await interaction.response.defer(ephemeral=True)
        db = ledger.find_source(ex().mc_dir, ex().world, LEDGER_DB, os.getenv("LEDGER_DB_HOST", ""))
        if not db:
            return await interaction.followup.send("Ledger-Datenbank nicht gefunden. Liegt sie woanders, trag den Pfad im "
                "Bot-Panel unter Einstellungen → Minecraft-Server → „Pfad zur Ledger-Datenbank“ ein.", ephemeral=True)
        try:
            filt = LEDGER_FILTERS[art.value][1] if art else None
            raw = await asyncio.to_thread(ledger.query, db, x, y, z, radius, time.time() - tage * 86400,
                                          anzahl * 10, filt, spieler.strip() if spieler else None)
        except Exception as e:
            return await interaction.followup.send(f"❌ Ledger konnte nicht gelesen werden: {e}", ephemeral=True)
        groups = ledger.group(raw)
        rows = groups[:anzahl]
        if not rows:
            extra = (f" für „{art.name}“" if art else "") + (f" von {spieler}" if spieler else "")
            return await interaction.followup.send(f"Keine Einträge{extra} im Umkreis von {radius} Blöcken in den "
                                                   f"letzten {tage} Tagen.", ephemeral=True)
        lines = []
        for r in rows:
            when = f"<t:{int(r['time'])}:f>" if r["time"] else "?"
            verb = LEDGER_ACTIONS.get(r["action"], r["action"])
            undo = " ↩️" if r["rolled_back"] else ""
            who = discord.utils.escape_markdown(str(r["who"]))
            actor = f"**{who}** hat" if r.get("is_player", True) else f"*{who}* (kein Spieler):"
            count = f" **×{r['count']}**" if r["count"] > 1 else ""
            where = f"{r['x']} {r['y']} {r['z']}" + (f" +{r['spots'] - 1} weitere Stellen" if r["spots"] > 1 else "")
            lines.append(f"{when} · {actor} `{r['object']}`{count} {verb} ({where}){undo}")
        e = discord.Embed(title=f"🔎 Ledger bei {x} {y if y is not None else '*'} {z}",
                          description="\n".join(lines)[:4000], color=0x34495E)
        filters = (f" · {art.name}" if art else "") + (f" · Spieler {spieler}" if spieler else "")
        more = " · ältere mit art/spieler eingrenzen" if len(groups) > anzahl or len(raw) >= anzahl * 10 else ""
        e.set_footer(text=f"Umkreis {radius} · {tage} Tage{filters} · ↩️ = rückgängig gemacht{more}")
        await interaction.followup.send(embed=e, ephemeral=True)

    # --- Orte ---
    ort = app_commands.Group(name="ort", description="Orte auf der Serverkarte")

    @ort.command(name="setzen", description="Speichert einen Ort (ohne Koordinaten: deine aktuelle Position)")
    @app_commands.describe(name="Name des Orts", x="X", y="Y", z="Z")
    async def ort_set(interaction: discord.Interaction, name: app_commands.Range[str, 2, 32],
                      x: int | None = None, y: int | None = None, z: int | None = None):
        await interaction.response.defer()
        dim = "overworld"
        if x is None or z is None:
            player = ex().link_of_user(interaction.user.id)
            if not player:
                return await interaction.followup.send("Gib Koordinaten an oder verknüpfe dich mit `/verknuepfen`, "
                                                       "dann nehme ich deine Position im Spiel.")
            pos = await ex().player_pos(player)
            if not pos:
                return await interaction.followup.send(f"**{player}** ist gerade nicht auf Survival online.")
            x, y, z, dim = pos
        places = ex().store.data["places"]
        key = name.lower()
        if key in places and places[key]["by"] != interaction.user.id and not ex().cfg["is_admin"](interaction):
            return await interaction.followup.send("Diesen Ort hat jemand anderes angelegt.")
        places[key] = {"name": name, "x": x, "y": y if y is not None else 64, "z": z, "dim": dim,
                       "by": interaction.user.id}
        ex().store.save()
        link = await ex().map_link(x, places[key]["y"], z) if dim == "overworld" else ""
        coords = f"`{x} {places[key]['y']} {z}` ({dim})"
        await interaction.followup.send(f"📍 **{discord.utils.escape_markdown(name)}** gespeichert: "
                                        + (f"[{coords}]({link})" if link else coords)
                                        + (f"\nℹ️ Liegt in der Dimension **{dim}**, das Kartenbild zeigt nur die Oberwelt."
                                           if dim != "overworld" else
                                           (ex().map_area_note(x, z) or "\nEr erscheint beim nächsten Update auf dem Kartenbild.")))

    @ort.command(name="liste", description="Alle gespeicherten Orte")
    async def ort_list(interaction: discord.Interaction):
        places = sorted(ex().store.data["places"].values(), key=lambda p: p["name"].lower())
        if not places:
            return await interaction.response.send_message("Noch keine Orte. Lege einen mit `/ort setzen` an.")
        lines = []
        for p in places[:40]:
            coords = f"`{p['x']} {p['y']} {p['z']}`"
            link = await ex().map_link(p["x"], p["y"], p["z"]) if p.get("dim") == "overworld" else ""
            dim = "" if p.get("dim") == "overworld" else f" ({p.get('dim')})"
            lines.append(f"📍 **{discord.utils.escape_markdown(p['name'])}** – "
                         + (f"[{coords}]({link})" if link else coords) + dim)
        e = discord.Embed(title="🗺️ Orte", description="\n".join(lines)[:4000], color=0x3498DB)
        await interaction.response.send_message(embed=e)

    @ort.command(name="loeschen", description="Löscht einen gespeicherten Ort")
    async def ort_del(interaction: discord.Interaction, name: str):
        places = ex().store.data["places"]
        p = places.get(name.lower())
        if not p:
            return await interaction.response.send_message("Diesen Ort gibt es nicht.", ephemeral=True)
        if p["by"] != interaction.user.id and not ex().cfg["is_admin"](interaction):
            return await interaction.response.send_message("Nur wer den Ort angelegt hat (oder ein Admin) "
                                                           "kann ihn löschen.", ephemeral=True)
        del places[name.lower()]
        ex().store.save()
        await interaction.response.send_message(f"🗑️ **{discord.utils.escape_markdown(p['name'])}** gelöscht.")

    @ort_del.autocomplete("name")
    async def ort_auto(interaction: discord.Interaction, current: str):
        names = [p["name"] for p in ex().store.data["places"].values()]
        return [app_commands.Choice(name=n, value=n) for n in names if current.lower() in n.lower()][:25]

    tree.add_command(ort)
