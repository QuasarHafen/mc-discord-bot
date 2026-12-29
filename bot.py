"""Discord-Bot für einen Minecraft-Server: Status, Events, Spielzeit, Admin-Befehle."""
import asyncio
import io
import json
import logging
import os
import re
import time
from pathlib import Path

import aiohttp
import discord
import psutil
from discord import app_commands

import settings

settings.apply()   # Werte aus dem Webpanel haben Vorrang vor der .env

import community  # noqa: E402
import extras  # noqa: E402  (liest Einstellungen beim Import)
import mapimg  # noqa: E402
import playtime  # noqa: E402
from mclog import LINE_RE, follow, parse_line
from rcon import Rcon, RconError, parse_list, parse_mspt, valid_name

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("mcbot")


def env(name, default=None):
    value = os.getenv(name, default)
    if value is None or value == "":
        raise SystemExit(f"Umgebungsvariable {name} fehlt (siehe .env.example)")
    return value


TOKEN = env("DISCORD_TOKEN")
GUILD_ID = int(env("GUILD_ID"))
EVENT_CHANNEL_ID = int(env("EVENT_CHANNEL_ID"))
STATUS_CHANNEL_ID = int(os.getenv("STATUS_CHANNEL_ID") or EVENT_CHANNEL_ID)
CHAT_CHANNEL_ID = int(os.getenv("CHAT_CHANNEL_ID") or 0)
ADMIN_ROLE_ID = int(os.getenv("ADMIN_ROLE_ID") or 0)
SERVER_ADDRESS = os.getenv("SERVER_ADDRESS", "")
STATUS_INTERVAL = int(os.getenv("STATUS_INTERVAL", "60"))
MC_DIR = Path(os.getenv("MC_DIR", "/mc"))
WORLD_NAME = os.getenv("WORLD_NAME", "world")
DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
# Webpanel (Nachrichten als Bot senden) – leer = aus
PANEL_PASSWORD = os.getenv("PANEL_PASSWORD", "")
PANEL_PORT = int(os.getenv("PANEL_PORT", "8080"))

# Karte (BlueMap)
MAP_CHANNEL_ID = int(os.getenv("MAP_CHANNEL_ID") or 0)
BLUEMAP_URL = os.getenv("BLUEMAP_URL", "").rstrip("/")
MAP_ID = os.getenv("MAP_ID", "")          # leer = automatisch (erste Karte, meist "overworld")
MAP_PUBLIC_URL = os.getenv("MAP_PUBLIC_URL", "")
MAP_RADIUS = int(os.getenv("MAP_RADIUS", "1500"))
MAP_CENTER = os.getenv("MAP_CENTER", "")
MAP_INTERVAL = int(os.getenv("MAP_INTERVAL", "900"))
MAP_MAX_PX = int(os.getenv("MAP_MAX_PX", "2048"))

# Spieler, die in /spielzeit nicht auftauchen sollen (kommagetrennt)
PLAYTIME_WITHOUT_AFK = os.getenv("PLAYTIME_WITHOUT_AFK", "").strip().lower() in ("1", "true", "yes", "ja")
PLAYTIME_HIDE = {n.strip().lower() for n in os.getenv("PLAYTIME_HIDE", "").split(",") if n.strip()}

MAINT_DIR = MC_DIR / os.getenv("MAINTENANCE_DIR", "config/fiw-admin")
MAINT_FLAG = MAINT_DIR / "maintenance.flag"
ANNOUNCE = {k.strip() for k in os.getenv(
    "ANNOUNCE", "join,leave,death,advancement,started,stopping,crash,maintenance").split(",")}

rcon = Rcon(env("RCON_HOST", "mc"), int(env("RCON_PORT", "25575")), env("RCON_PASSWORD"))
GUILD = discord.Object(id=GUILD_ID)


def fmt_duration(seconds: float) -> str:
    seconds = int(seconds)
    d, rest = divmod(seconds, 86400)
    h, rest = divmod(rest, 3600)
    m = rest // 60
    if d:
        return f"{d} T {h} Std"
    if h:
        return f"{h} Std {m} Min"
    return f"{m} Min"


COLOR_CODE_RE = re.compile(r"[&§](?:#[0-9a-fA-F]{6}|[0-9a-fk-orA-FK-OR])")


def strip_codes(text: str) -> str:
    """Entfernt Minecraft-Farbcodes wie &c, §e oder &#ff8800."""
    return COLOR_CODE_RE.sub("", text)


def read_maintenance() -> str | None:
    """Wartungstext, wenn fiw-Wartung aktiv ist, sonst None."""
    try:
        raw = MAINT_FLAG.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None
    except OSError:
        return None
    lines = [strip_codes(l).strip() for l in raw.replace("\\n", "\n").splitlines()]
    return "\n".join(l for l in lines if l)


def countdown_regex() -> re.Pattern | None:
    """Baut aus countdownMessage in maintenance.json ein Muster für die Log-Zeile."""
    try:
        cfg = json.loads((MAINT_DIR / "maintenance.json").read_text(encoding="utf-8"))
        template = strip_codes(cfg.get("countdownMessage", "")).strip()
    except (OSError, ValueError):
        return None
    if "{time}" not in template:
        return None
    before, after = (re.escape(part) for part in template.split("{time}", 1))
    return re.compile(before + r"(.+?)" + after)


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def load_usercache() -> dict[str, str]:
    """UUID (klein geschrieben) -> Spielername aus der usercache.json des Servers."""
    try:
        cache = json.loads((MC_DIR / "usercache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(e.get("uuid", "")).lower(): e.get("name") for e in cache if isinstance(e, dict)}


def read_chatmod_playtimes(online: set[str]) -> dict[str, float]:
    """Spielzeit wie ChatMod sie zählt (%playtime%), in Sekunden, nach Spielername.
    Für Spieler, die gerade online sind, kommt die noch nicht gespeicherte Zeit dazu."""
    path = MC_DIR / WORLD_NAME / "chatmod_playerdata.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        saved_at = path.stat().st_mtime
    except (OSError, ValueError):
        return {}
    names = load_usercache()
    now = time.time()
    out = {}
    for uuid, entry in data.items():
        name = names.get(uuid.lower())
        if not name or not isinstance(entry, dict):
            continue
        seconds = (entry.get("totalPlaytimeMillis") or 0) / 1000
        if name in online:
            # Seit dem letzten Speichern bzw. Login vergangene Zeit dazurechnen
            since = max((entry.get("lastLoginTimeMillis") or 0) / 1000, saved_at)
            seconds += max(0.0, now - since)
        out[name] = seconds
    return out


def read_vanilla_playtimes() -> dict[str, float]:
    """Gesamtspielzeit aus den Minecraft-Statistiken in Sekunden, nach Spielername.
    Das ist derselbe Wert, den ChatMod mit %playtime% anzeigt."""
    world = MC_DIR / WORLD_NAME
    stats_dir = next((d for d in (world / "players" / "stats", world / "stats") if d.is_dir()), None)
    if not stats_dir:
        return {}
    names = load_usercache()
    out = {}
    for f in stats_dir.glob("*.json"):
        name = names.get(f.stem.lower())
        if not name:
            continue
        try:
            custom = json.loads(f.read_text(encoding="utf-8")).get("stats", {}).get("minecraft:custom", {})
        except (OSError, ValueError):
            continue
        ticks = custom.get("minecraft:play_time") or custom.get("minecraft:play_one_minute")
        if ticks:
            out[name] = ticks / 20
    return out


def dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


class Store:
    """Kleine JSON-Datei für Spielzeiten und die ID der Statusnachricht."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.data = json.loads(path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            self.data = {}
        self.data.setdefault("playtime", {})
        # Ungültige Einträge (z. B. falsch gelesene "list"-Antworten) entfernen
        self.data["playtime"] = {n: t for n, t in self.data["playtime"].items() if valid_name(n)}

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(self.path)


class MCBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = bool(CHAT_CHANNEL_ID)   # nur für die Chat-Brücke nötig
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.store = Store(DATA_DIR / "state.json")
        self.sessions: dict[str, float] = {}   # Spieler -> Login-Zeit
        self.last_info: dict = {}
        self.announced: set[str] = set()       # Spieler, deren Beitritt Discord kennt
        self.synced_once = False               # erster Abgleich nach dem Start meldet nichts
        self.vanilla_pt: dict[str, float] = {}
        self.vanilla_pt_at = 0.0
        self.tracked_cache: dict[str, playtime.Entry] = {}
        self.tracked_at = 0.0
        self.online = None                     # None = noch unbekannt
        self.online_since = None
        self.announced_stop = False
        self.world_size = None
        self.world_size_at = 0.0
        self.maintenance: str | None = read_maintenance()
        self.countdown_re = countdown_regex()
        self.last_countdown = 0.0
        self.web: aiohttp.ClientSession | None = None
        self.map_lock = asyncio.Lock()
        self.extras: extras.Extras | None = None

    # ---------- Grundgerüst ----------
    async def setup_hook(self):
        self.extras = extras.Extras(self, rcon, {
            "mc_dir": MC_DIR, "fiw_dir": MAINT_DIR, "world_name": WORLD_NAME, "guild_id": GUILD_ID,
            "event_channel_id": EVENT_CHANNEL_ID, "admin_role_id": ADMIN_ROLE_ID,
            "map_public_url": MAP_PUBLIC_URL, "map_id": self.map_id, "playtime_hide": PLAYTIME_HIDE,
            "playtime_without_afk": PLAYTIME_WITHOUT_AFK,
            "fmt_duration": fmt_duration, "is_admin": lambda i: is_admin(i)})
        await self.extras.start()
        self.tree.copy_global_to(guild=GUILD)
        await self.tree.sync(guild=GUILD)
        self.loop.create_task(self.log_watcher())
        self.loop.create_task(self.status_loop())
        self.loop.create_task(self.maintenance_loop())
        if PANEL_PASSWORD:
            if len(PANEL_PASSWORD) < 12:
                log.warning("PANEL_PASSWORD ist kürzer als 12 Zeichen – Panel bleibt aus")
            else:
                from panel import Panel
                await Panel(self, GUILD_ID, PANEL_PASSWORD, PANEL_PORT).start()
        if MAP_CHANNEL_ID and BLUEMAP_URL:
            self.web = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
            self.loop.create_task(self.map_loop())

    async def close(self):
        if self.web:
            await self.web.close()
        await super().close()

    async def send_event(self, text: str, channel_id: int = EVENT_CHANNEL_ID,
                         mentions: discord.AllowedMentions | None = None):
        channel = self.get_channel(channel_id)
        if channel:
            try:
                await channel.send(text, allowed_mentions=mentions or discord.AllowedMentions.none())
            except discord.HTTPException as e:
                log.warning("Senden fehlgeschlagen: %s", e)

    # ---------- Spielzeit ----------
    def start_session(self, name: str):
        if valid_name(name) and name not in self.sessions:
            # Nach einem Bot-Neustart kennt die Mod den echten Beginn der Sitzung. Bei einem
            # schnellen Reconnect kann dort kurz noch die alte stehen, die zählt dann nicht.
            e = self.tracked(name)
            left = self.store.data.get("last_seen", {}).get(name, 0)
            known = e.session.start if e and e.session else 0
            self.sessions[name] = known if known > left else time.time()

    def end_session(self, name: str):
        start = self.sessions.pop(name, None)
        if start:
            self.store.data.setdefault("last_seen", {})[name] = time.time()
            pt = self.store.data["playtime"]
            pt[name] = pt.get(name, 0) + (time.time() - start)
            self.store.save()

    def end_all_sessions(self):
        for name in list(self.sessions):
            self.end_session(name)
        self.announced.clear()

    async def player_joined(self, name: str, silent: bool = False):
        """Beitritt aus Log oder Abgleich; meldet jeden Beitritt genau einmal."""
        self.start_session(name)
        if name in self.announced or not valid_name(name):
            return
        self.announced.add(name)
        if not silent and "join" in ANNOUNCE:
            await self.send_event(f"➕ **{name}** hat den Server betreten")

    async def player_left(self, name: str):
        """Verlassen aus Log (auch „lost connection“) oder Abgleich; meldet genau einmal."""
        played = time.time() - self.sessions.get(name, time.time())
        self.end_session(name)
        if name not in self.announced:
            return
        self.announced.discard(name)
        if "leave" in ANNOUNCE:
            await self.send_event(f"➖ **{name}** hat den Server verlassen (Sitzung: {fmt_duration(played)})")

    def tracked_all(self) -> dict[str, playtime.Entry]:
        """Daten der Mod KriesePlaytime nach Spielername, höchstens alle 10 Sekunden neu gelesen."""
        if time.time() - self.tracked_at > 10:
            self.tracked_cache = {e.name: e for e in playtime.load(MC_DIR).values()}
            self.tracked_at = time.time()
        return self.tracked_cache

    def tracked(self, name: str) -> playtime.Entry | None:
        return self.tracked_all().get(name)

    def vanilla_playtimes(self) -> dict[str, float]:
        """Spielzeit aus ChatMod, sonst aus den Minecraft-Statistiken (nur, wenn die Mod
        KriesePlaytime den Spieler nicht kennt). Höchstens alle 30 Sekunden neu eingelesen."""
        if time.time() - self.vanilla_pt_at > 30:
            self.vanilla_pt = (read_chatmod_playtimes(set(self.sessions))
                               or read_vanilla_playtimes())
            self.vanilla_pt_at = time.time()
        return self.vanilla_pt

    def playtime_names(self) -> set[str]:
        names = set(self.tracked_all())
        if not names:
            # Nur ohne die Mod: Diese Quellen kennen nach einer Umbenennung noch den alten Namen
            names = set(self.vanilla_playtimes()) | set(self.store.data["playtime"]) | set(self.sessions)
        return {n for n in names if n.lower() not in PLAYTIME_HIDE}

    def total_playtime(self, name: str) -> float:
        tracked = self.tracked(name)
        if tracked:
            return tracked.period(0, PLAYTIME_WITHOUT_AFK)
        external = self.vanilla_playtimes().get(name)
        if external is not None:
            return external
        total = self.store.data["playtime"].get(name, 0)
        if name in self.sessions:
            total += time.time() - self.sessions[name]
        return total

    # ---------- Log-Auswertung ----------
    async def log_watcher(self):
        await self.wait_until_ready()
        path = MC_DIR / "logs" / "latest.log"
        log.info("Lese Log: %s", path)
        async for line in follow(str(path)):
            await self.check_countdown(line)
            ev = parse_line(line, set(self.sessions) | self.announced)
            if not ev:
                continue
            try:
                await self.handle_event(ev)
            except Exception:
                log.exception("Fehler bei Event %s", ev)

    async def handle_event(self, ev):
        if self.extras and await self.extras.on_event(ev):
            return
        if ev.kind == "join":
            await self.player_joined(ev.player)
        elif ev.kind == "leave":
            await self.player_left(ev.player)
        elif ev.kind == "chat":
            if CHAT_CHANNEL_ID:
                text, mentions = self.extras.format_chat(ev.text) if self.extras else \
                    (discord.utils.escape_markdown(ev.text), discord.AllowedMentions.none())
                await self.send_event(f"💬 **{discord.utils.escape_markdown(ev.player)}**: {text}",
                                      CHAT_CHANNEL_ID, mentions)
        elif ev.kind == "death" and "death" in ANNOUNCE:
            await self.send_event(f"💀 {discord.utils.escape_markdown(ev.text)}")
        elif ev.kind == "advancement" and "advancement" in ANNOUNCE:
            await self.send_event(f"🏆 **{ev.player}** hat **[{ev.extra}]** erreicht")
        elif ev.kind == "started":
            self.online, self.online_since, self.announced_stop = True, time.time(), False
            if "started" in ANNOUNCE:
                await self.send_event(f"🟢 **Server ist online** (Start in {ev.extra} s)")
            await self.update_status()
        elif ev.kind == "stopping":
            self.end_all_sessions()
            self.announced_stop = True
            if "stopping" in ANNOUNCE:
                await self.send_event("🔴 **Server fährt herunter**")
        elif ev.kind == "crash":
            self.end_all_sessions()
            self.announced_stop = True
            if "crash" in ANNOUNCE:
                await self.send_event("💥 **Server ist abgestürzt!** Crash-Report liegt im Ordner `crash-reports`.")

    # ---------- Wartung (fiw admin utils) ----------
    async def check_countdown(self, line: str):
        """Meldet eine geplante Wartung, wenn der Countdown im Log auftaucht."""
        if not self.countdown_re or "maintenance" not in ANNOUNCE:
            return
        m = LINE_RE.match(line)
        if not m:
            return
        r = self.countdown_re.search(strip_codes(m.group(3)))
        if r and time.time() - self.last_countdown > 50:   # höchstens einmal pro Minute
            self.last_countdown = time.time()
            await self.send_event(f"⏳ **Wartung beginnt in {strip_codes(r.group(1)).strip()}**")

    async def maintenance_loop(self):
        await self.wait_until_ready()
        while not self.is_closed():
            await asyncio.sleep(5)
            try:
                current = read_maintenance()
                if (current is None) != (self.maintenance is None):
                    self.maintenance = current
                    if "maintenance" in ANNOUNCE:
                        if current is not None:
                            reason = "\n".join(f"> {discord.utils.escape_markdown(l)}"
                                                for l in current.splitlines())
                            await self.send_event("🛠️ **Wartungsarbeiten haben begonnen**"
                                                  + (f"\n{reason}" if reason else ""))
                        else:
                            await self.send_event("✅ **Wartung beendet**, der Server ist wieder offen")
                    self.countdown_re = countdown_regex()
                    await self.update_status()
                else:
                    self.maintenance = current
            except Exception:
                log.exception("Fehler im Wartungs-Loop")

    # ---------- Karte (BlueMap) ----------
    async def map_id(self) -> str:
        if MAP_ID:
            return MAP_ID
        if not getattr(self, "_map_id", None):
            self._map_id = "overworld"
            try:
                async with self.web.get(f"{BLUEMAP_URL}/settings.json") as r:
                    if r.status == 200:
                        maps = (await r.json(content_type=None)).get("maps") or []
                        if maps:
                            self._map_id = "overworld" if "overworld" in maps else maps[0]
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                self._map_id = None
                return "overworld"
        return self._map_id

    async def bluemap_get(self, path: str) -> bytes | None:
        url = f"{BLUEMAP_URL}/maps/{await self.map_id()}/{path}"
        try:
            async with self.web.get(url) as r:
                if r.status != 200:
                    return None
                return await r.read()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None

    async def render_map(self) -> tuple[bytes, list[dict]]:
        raw = await self.bluemap_get("settings.json")
        if not raw:
            raise ConnectionError(f"BlueMap unter {BLUEMAP_URL} nicht erreichbar "
                                  f"oder Karte '{await self.map_id()}' unbekannt")
        settings = json.loads(raw)
        players = []
        live = await self.bluemap_get("live/players.json")
        if live:
            try:
                parsed = json.loads(live)
                players = parsed.get("players", []) if isinstance(parsed, dict) else parsed
                players = [p for p in players if isinstance(p, dict)]
            except ValueError:
                pass
        if MAP_CENTER:
            cx, cz = (int(v) for v in MAP_CENTER.split(","))
        else:
            cx, cz = mapimg.xz(settings.get("startPos"))
        places = self.extras.map_places() if self.extras else []
        data = await mapimg.render(self.bluemap_get, settings, (cx, cz), MAP_RADIUS, MAP_MAX_PX, players, places)
        return data, [p for p in players if not p.get("foreign")]

    async def update_map(self):
        channel = self.get_channel(MAP_CHANNEL_ID)
        if not channel:
            return
        async with self.map_lock:
            data, players = await self.render_map()
        names = ", ".join(discord.utils.escape_markdown(p.get("name", "?")) for p in players) or "–"
        e = discord.Embed(title="🗺️ Serverkarte", color=0x3498DB,
                          description=f"Ausschnitt: {2 * MAP_RADIUS} × {2 * MAP_RADIUS} Blöcke um "
                                      + ("die Basis" if MAP_CENTER else "den Spawn")
                                      + " · 📍 = gespeicherte Orte (`/ort liste`)")
        if MAP_PUBLIC_URL:
            e.url = MAP_PUBLIC_URL
        e.add_field(name=f"Spieler auf der Karte ({len(players)})", value=names[:1024], inline=False)
        e.set_image(url="attachment://karte.jpg")
        e.set_footer(text=f"Wird alle {max(1, MAP_INTERVAL // 60)} Min aktualisiert · Zuletzt")
        e.timestamp = discord.utils.utcnow()
        view = None
        if MAP_PUBLIC_URL.startswith(("http://", "https://")):
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label="Live-Karte öffnen", emoji="🌍", url=MAP_PUBLIC_URL))
        file = discord.File(io.BytesIO(data), filename="karte.jpg")

        msg_id = self.store.data.get("map_message_id")
        if msg_id:
            try:
                msg = await channel.fetch_message(msg_id)
                await msg.edit(embed=e, attachments=[file], view=view)
                return
            except discord.NotFound:
                pass
        msg = await channel.send(embed=e, file=file, view=view)
        self.store.data["map_message_id"] = msg.id
        self.store.save()

    async def map_loop(self):
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await self.update_map()
            except Exception as ex:
                log.warning("Karte konnte nicht aktualisiert werden: %s", ex)
            await asyncio.sleep(MAP_INTERVAL)

    # ---------- Status ----------
    async def query(self) -> dict:
        info = {"online": False}
        try:
            lst = parse_list(await rcon.command("list"))
        except RconError:
            return info
        info["online"] = True
        if lst:
            info["count"], info["max"], info["players"] = lst
        try:
            info["mspt"] = parse_mspt(await rcon.command("tick query"))
        except RconError:
            pass
        return info

    async def build_embed(self, info: dict) -> discord.Embed:
        maint = read_maintenance()
        if maint is not None:
            return self.build_maintenance_embed(maint, info)
        if not info["online"]:
            e = discord.Embed(title="🔴 Server offline", color=0xE74C3C)
        else:
            e = discord.Embed(title="🟢 Server online", color=0x2ECC71)
        if info["online"]:
            players = info.get("players", [])
            names = "\n".join(f"• {discord.utils.escape_markdown(p)}" for p in players) or "–"
            e.add_field(name=f"Spieler ({info.get('count', '?')}/{info.get('max', '?')})",
                        value=names[:1024], inline=False)
            mspt = info.get("mspt")
            if mspt is not None:
                tps = min(20.0, 1000 / mspt) if mspt > 0 else 20.0
                icon = "🟢" if mspt < 40 else "🟡" if mspt < 50 else "🔴"
                e.add_field(name="Leistung", value=f"{icon} {tps:.1f} TPS · {mspt:.1f} ms/Tick")
            if self.online_since:
                e.add_field(name="Online seit", value=fmt_duration(time.time() - self.online_since))
        if SERVER_ADDRESS:
            e.add_field(name="Adresse", value=f"`{SERVER_ADDRESS}`", inline=False)

        mem = psutil.virtual_memory()
        e.add_field(name="Host",
                    value=f"CPU {psutil.cpu_percent():.0f} % · RAM {fmt_bytes(mem.used)} / {fmt_bytes(mem.total)}")
        if time.time() - self.world_size_at > 600:
            world = MC_DIR / WORLD_NAME
            if world.exists():
                self.world_size = await asyncio.to_thread(dir_size, world)
            self.world_size_at = time.time()
        if self.world_size:
            e.add_field(name="Weltgröße", value=fmt_bytes(self.world_size))
        e.set_footer(text="Zuletzt aktualisiert")
        e.timestamp = discord.utils.utcnow()
        return e

    def build_maintenance_embed(self, maint: str, info: dict) -> discord.Embed:
        """Schlanke Anzeige während der Wartung: Grund, seit wann, Serverzustand."""
        lines = maint.splitlines()
        title = lines[0] if lines else "Wartungsarbeiten"
        body = "\n".join(f"> {discord.utils.escape_markdown(l)}" for l in lines[1:])
        e = discord.Embed(title=f"🛠️ {title}", color=0xE67E22, description=body or None)
        try:
            since = int(MAINT_FLAG.stat().st_mtime)
            e.add_field(name="Seit", value=f"<t:{since}:R> (<t:{since}:t> Uhr)")
        except OSError:
            pass
        state = "🟢 Läuft (nur für das Team zugänglich)" if info["online"] \
            else "🔄 Wird gerade neu gestartet"
        e.add_field(name="Server", value=state)
        e.add_field(name="\u200b", value="Sobald die Wartung beendet ist, gibt es eine Meldung "
                    f"in <#{EVENT_CHANNEL_ID}>. Danke für eure Geduld!", inline=False)
        e.set_footer(text="Zuletzt aktualisiert")
        e.timestamp = discord.utils.utcnow()
        return e

    async def update_status(self):
        info = await self.query()
        # für das Webpanel (Statusleiste)
        self.last_info = dict(info, maintenance=read_maintenance() is not None, at=time.time())

        # Spieler-Sitzungen mit der echten Liste abgleichen
        if info["online"] and "players" in info:
            now_online = {p for p in info["players"] if valid_name(p)}
            # Wer im Log nicht auftauchte (Race, Timeout ohne Meldung), wird hier gemeldet.
            # Nach dem Bot-Start wird nur still übernommen, wer schon online ist.
            for p in now_online - self.announced:
                await self.player_joined(p, silent=not self.synced_once)
            for p in (self.announced | set(self.sessions)) - now_online:
                await self.player_left(p)
            self.synced_once = True

        # Statuswechsel, die nicht schon über das Log gemeldet wurden
        if self.online is not None and info["online"] != self.online:
            if info["online"]:
                self.online_since = time.time()
                self.announced_stop = False
                await self.send_event("🟢 **Server ist wieder erreichbar**")
            else:
                self.end_all_sessions()
                self.online_since = None
                if not self.announced_stop and read_maintenance() is None:
                    await self.send_event("⚠️ **Server ist nicht mehr erreichbar**")
        elif self.online is None and info["online"]:
            self.online_since = time.time()
        if self.extras:
            try:
                await self.extras.on_status(info, read_maintenance() is not None, self.announced_stop)
            except Exception:
                log.exception("Fehler in der Server-Überwachung")
        self.online = info["online"]

        channel = self.get_channel(STATUS_CHANNEL_ID)
        if not channel:
            return
        embed = await self.build_embed(info)
        msg_id = self.store.data.get("status_message_id")
        if msg_id:
            try:
                msg = await channel.fetch_message(msg_id)
                await msg.edit(embed=embed)
                return
            except discord.NotFound:
                pass
            except discord.HTTPException as e:
                log.warning("Status-Update fehlgeschlagen: %s", e)
                return
        msg = await channel.send(embed=embed)
        self.store.data["status_message_id"] = msg.id
        self.store.save()

    async def status_loop(self):
        await self.wait_until_ready()
        while not self.is_closed():
            try:
                await self.update_status()
            except Exception:
                log.exception("Fehler im Status-Loop")
            await asyncio.sleep(STATUS_INTERVAL)


bot = MCBot()


def is_admin(interaction: discord.Interaction) -> bool:
    member = interaction.user
    if not isinstance(member, discord.Member):
        return False
    if ADMIN_ROLE_ID:
        return any(r.id == ADMIN_ROLE_ID for r in member.roles)
    return member.guild_permissions.administrator


admin_only = app_commands.check(is_admin)
extras.register(bot.tree, lambda: bot.extras, admin_only)
community.register(bot.tree, lambda: bot.extras.community if bot.extras else None, admin_only)


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error):
    if isinstance(error, app_commands.CommandOnCooldown):
        text = f"⏳ Bitte warte noch {error.retry_after:.0f} s."
    elif isinstance(error, app_commands.CheckFailure):
        text = "⛔ Dafür fehlen dir die Rechte."
    else:
        text = f"❌ Fehler: {error}"
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


# ---------- Befehle für alle ----------
@bot.tree.command(name="status", description="Zeigt den aktuellen Serverstatus")
async def cmd_status(interaction: discord.Interaction):
    await interaction.response.defer()
    await interaction.followup.send(embed=await bot.build_embed(await bot.query()))


@bot.tree.command(name="spieler", description="Wer ist gerade online?")
async def cmd_spieler(interaction: discord.Interaction):
    await interaction.response.defer()
    info = await bot.query()
    if not info["online"]:
        return await interaction.followup.send("🔴 Der Server ist offline.")
    players = info.get("players", [])
    if not players:
        return await interaction.followup.send("Niemand online. 🌙")
    lines = []
    for p in players:
        e = bot.tracked(p)
        start = e.session.start if e and e.session else bot.sessions.get(p, time.time())
        lines.append(f"• **{discord.utils.escape_markdown(p)}** – seit {fmt_duration(time.time() - start)}"
                     + (" 💤 AFK" if e and e.session and e.session.is_afk else ""))
    await interaction.followup.send(f"**{len(players)} online:**\n" + "\n".join(lines))


def playtime_embed(e: playtime.Entry) -> discord.Embed:
    """Ausführliche Spielzeit eines Spielers aus der Mod KriesePlaytime."""
    def both(total: float, afk: float) -> str:
        return fmt_duration(total) + (f"\n-# davon AFK {fmt_duration(afk)}" if afk >= 60 else "")

    embed = discord.Embed(title=f"⏱️ {discord.utils.escape_markdown(e.name)}",
                          color=0x2ECC71 if e.session else 0x95A5A6)
    embed.set_thumbnail(url=f"https://mc-heads.net/avatar/{e.uuid}/100")
    for key, label in (("gesamt", "Insgesamt"), ("heute", "Heute"), ("woche", "7 Tage"), ("monat", "30 Tage")):
        days = playtime.PERIODS[key][1]
        total = e.period(days)
        embed.add_field(name=label, value=both(total, total - e.period(days, without_afk=True)))
    if e.session:
        embed.add_field(name="Aktuelle Sitzung" + (" 💤 AFK" if e.session.is_afk else ""),
                        value=both(e.session.total, e.session.afk))
    else:
        embed.add_field(name="Zuletzt online", value=f"<t:{int(e.last_seen)}:R>" if e.last_seen else "?")
        if e.sessions:
            embed.add_field(name="Letzte Sitzung", value=both(e.sessions[-1].total, e.sessions[-1].afk))
    if e.first_join:
        embed.add_field(name="Dabei seit", value=f"<t:{int(e.first_join)}:D>")
    return embed


@bot.tree.command(name="spielzeit", description="Spielzeit eines Spielers oder die Bestenliste")
@app_commands.describe(spieler="Minecraft-Name (leer = Top 10)", zeitraum="Nur für die Top 10")
@app_commands.choices(zeitraum=[app_commands.Choice(name=label, value=key)
                                for key, (label, _) in playtime.PERIODS.items()])
async def cmd_spielzeit(interaction: discord.Interaction, spieler: str | None = None,
                        zeitraum: app_commands.Choice[str] | None = None):
    esc = discord.utils.escape_markdown
    if spieler:
        match = next((n for n in bot.playtime_names() if n.lower() == spieler.strip().lower()), None)
        if not match:
            return await interaction.response.send_message(f"Keine Spielzeit für **{esc(spieler)}** erfasst.",
                                                           allowed_mentions=discord.AllowedMentions.none())
        entry = bot.tracked(match)
        if entry:
            return await interaction.response.send_message(embed=playtime_embed(entry))
        return await interaction.response.send_message(
            f"⏱️ **{esc(match)}** hat insgesamt **{fmt_duration(bot.total_playtime(match))}** gespielt.")
    label, days = playtime.PERIODS[zeitraum.value if zeitraum else "gesamt"]
    if days:
        if not bot.tracked_all():
            return await interaction.response.send_message(
                "Zeiträume gibt es nur mit der Mod KriesePlaytime auf dem Server.", ephemeral=True)
        times = {n: e.period(days, PLAYTIME_WITHOUT_AFK) for n, e in bot.tracked_all().items()
                 if n.lower() not in PLAYTIME_HIDE}
    else:
        times = {n: bot.total_playtime(n) for n in bot.playtime_names()}
    top = sorted((n for n, t in times.items() if t >= 60), key=times.get, reverse=True)[:10]
    if not top:
        return await interaction.response.send_message("Noch keine Spielzeiten erfasst.")
    medals = ["🥇", "🥈", "🥉"] + ["▫️"] * 7
    lines = [f"{medals[i]} **{esc(n)}** – {fmt_duration(times[n])}" for i, n in enumerate(top)]
    await interaction.response.send_message(f"**Spielzeit-Bestenliste** ({label})\n" + "\n".join(lines))


@bot.tree.command(name="karte", description="Aktualisiert die Serverkarte im Karten-Kanal")
@app_commands.checks.cooldown(1, 60)
async def cmd_karte(interaction: discord.Interaction):
    if not (MAP_CHANNEL_ID and BLUEMAP_URL):
        return await interaction.response.send_message("Die Karte ist nicht eingerichtet.", ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    try:
        await bot.update_map()
    except Exception as ex:
        log.exception("Fehler bei /karte")
        return await interaction.followup.send(f"🔴 {ex}", ephemeral=True)
    await interaction.followup.send(f"✅ Karte in <#{MAP_CHANNEL_ID}> aktualisiert", ephemeral=True)


@bot.tree.command(name="tps", description="Zeigt die Serverleistung (TPS/MSPT)")
async def cmd_tps(interaction: discord.Interaction):
    await interaction.response.defer()
    try:
        mspt = parse_mspt(await rcon.command("tick query"))
    except RconError as e:
        return await interaction.followup.send(f"🔴 {e}")
    if mspt is None:
        return await interaction.followup.send("Konnte die Tick-Zeit nicht auslesen.")
    tps = min(20.0, 1000 / mspt) if mspt > 0 else 20.0
    await interaction.followup.send(f"⚙️ **{tps:.1f} TPS** · {mspt:.1f} ms pro Tick (Limit: 50 ms)")


# ---------- Admin-Befehle ----------
@bot.tree.command(name="befehl", description="[Admin] Führt einen Konsolenbefehl aus")
@app_commands.describe(befehl="z. B. time set day (ohne /)")
@admin_only
async def cmd_befehl(interaction: discord.Interaction, befehl: str):
    await interaction.response.defer(ephemeral=True)
    try:
        out = await rcon.command(befehl.lstrip("/"))
    except RconError as e:
        return await interaction.followup.send(f"🔴 {e}", ephemeral=True)
    log.info("%s führte aus: %s", interaction.user, befehl)
    await interaction.followup.send(f"```\n{(out or '(keine Ausgabe)')[:1900]}\n```", ephemeral=True)


@bot.tree.command(name="whitelist", description="[Admin] Whitelist verwalten")
@app_commands.describe(aktion="Was soll passieren?", spieler="Minecraft-Name")
@app_commands.choices(aktion=[
    app_commands.Choice(name="hinzufügen", value="add"),
    app_commands.Choice(name="entfernen", value="remove"),
    app_commands.Choice(name="anzeigen", value="list"),
])
@admin_only
async def cmd_whitelist(interaction: discord.Interaction, aktion: app_commands.Choice[str],
                        spieler: str | None = None):
    await interaction.response.defer(ephemeral=True)
    if aktion.value != "list" and not spieler:
        return await interaction.followup.send("Bitte einen Spielernamen angeben.", ephemeral=True)
    cmd = "whitelist list" if aktion.value == "list" else f"whitelist {aktion.value} {spieler}"
    try:
        out = await rcon.command(cmd)
    except RconError as e:
        return await interaction.followup.send(f"🔴 {e}", ephemeral=True)
    await interaction.followup.send(out[:1900] or "OK", ephemeral=True)


@bot.tree.command(name="say", description="[Admin] Nachricht im Minecraft-Chat senden")
@admin_only
async def cmd_say(interaction: discord.Interaction, text: str):
    await interaction.response.defer(ephemeral=True)
    try:
        await rcon.command(f"say [Discord] {text}")
    except RconError as e:
        return await interaction.followup.send(f"🔴 {e}", ephemeral=True)
    await interaction.followup.send("✅ Gesendet", ephemeral=True)


@bot.event
async def on_message(message: discord.Message):
    """Chat-Brücke Discord -> Minecraft."""
    if not CHAT_CHANNEL_ID or message.channel.id != CHAT_CHANNEL_ID:
        return
    if message.author.bot or message.webhook_id:
        return
    text = " ".join(message.clean_content.split())
    if message.attachments:
        text = (text + " [Anhang]").strip()
    if not text:
        return
    if len(text) > 256:
        text = text[:253] + "..."
    name = message.author.display_name[:32]
    payload = ["", {"text": "[Discord] ", "color": "blue"},
               {"text": name, "color": "aqua"},
               {"text": ": " + text, "color": "white"}]
    try:
        await rcon.command("tellraw @a " + json.dumps(payload, ensure_ascii=False))
    except RconError:
        try:
            await message.add_reaction("⚠️")   # Server offline
        except discord.HTTPException:
            pass


@bot.event
async def on_ready():
    log.info("Eingeloggt als %s", bot.user)


if __name__ == "__main__":
    bot.run(TOKEN, log_handler=None)
