"""Einstellungen aus dem Webpanel.

Die Werte liegen in data/settings.json und haben Vorrang vor der .env.
`apply()` wird ganz am Anfang von bot.py aufgerufen und schreibt sie in os.environ,
damit alle Module sie wie gewohnt über os.getenv lesen.

In der .env müssen nur noch DISCORD_TOKEN, GUILD_ID und PANEL_PASSWORD stehen
(plus beim allerersten Start EVENT_CHANNEL_ID und RCON_PASSWORD).
"""
import json
import os
import re
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
PATH = DATA_DIR / "settings.json"
restart_needed = False      # True, sobald gespeicherte Änderungen erst nach Neustart greifen

ANNOUNCE_KINDS = [
    ("join", "Spieler betritt den Server"), ("leave", "Spieler verlässt den Server"),
    ("death", "Tode"), ("advancement", "Fortschritte"), ("started", "Server gestartet"),
    ("stopping", "Server fährt herunter"), ("crash", "Absturz"), ("maintenance", "Wartungsmodus"),
]
WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]

# type: channel | role | text | url | int | float | bool | secret | announce | weekday | playtime_roles | names
GROUPS = [
    ("Kanäle", "Wo der Bot was postet. „Standard“ bedeutet: wie in der Beschreibung angegeben.", [
        dict(key="EVENT_CHANNEL_ID", type="channel", label="Event-Kanal", required=True,
             help="Beitritte, Tode, Fortschritte, Start/Stopp."),
        dict(key="STATUS_CHANNEL_ID", type="channel", label="Status-Kanal",
             help="Live-Status-Anzeige. Standard: Event-Kanal."),
        dict(key="CHAT_CHANNEL_ID", type="channel", label="Chat-Brücke",
             help="Minecraft ↔ Discord. Leer = aus."),
        dict(key="MAP_CHANNEL_ID", type="channel", label="Karten-Kanal", help="Leer = Karte aus."),
        dict(key="ADMIN_CHANNEL_ID", type="channel", label="Admin-Kanal",
             help="Warnungen, Absturzberichte, Whitelist-Anfragen. Standard: Event-Kanal."),
        dict(key="REPORT_CHANNEL_ID", type="channel", label="Meldungen (!report)",
             help="Standard: Admin-Kanal."),
        dict(key="RECAP_CHANNEL_ID", type="channel", label="Wochenrückblick",
             help="Standard: Event-Kanal."),
        dict(key="INGAME_ANNOUNCE_CHANNEL_ID", type="channel", label="Ankündigungen aus dem Spiel",
             help="Wohin /kb ankuendigung im Spiel postet. Standard: Event-Kanal."),
        dict(key="VICTIM_CHANNEL_ID", type="channel", label="„Heutiges Opfer“",
             help="Ankündigung mit Ping, wer heute als Erstes von einem Spieler getroffen wurde. Standard: Event-Kanal."),
    ]),
    ("Rollen", "Die Bot-Rolle muss in Discord über allen Rollen stehen, die er vergeben soll.", [
        dict(key="ADMIN_ROLE_ID", type="role", label="Admin-Rolle",
             help="Darf Admin-Befehle nutzen. Leer = nur Discord-Administratoren."),
        dict(key="LINKED_ROLE_ID", type="role", label="Rolle für verknüpfte Spieler", help="Leer = keine."),
        dict(key="PLAYTIME_ROLES", type="playtime_roles", label="Spielzeit-Rollen",
             help="Ab so vielen Stunden gibt es die Rolle. Es gilt nur die höchste erreichte."),
    ]),
    ("Meldungen", "", [
        dict(key="ANNOUNCE", type="announce", label="Was im Event-Kanal gemeldet wird",
             default="join,leave,death,advancement,started,stopping,crash,maintenance"),
        dict(key="STATUS_INTERVAL", type="int", label="Status aktualisieren alle … Sekunden",
             default="60", min=15, max=3600),
        dict(key="SERVER_ADDRESS", type="text", label="Server-Adresse (im Status angezeigt)"),
        dict(key="VICTIM_GAME", type="bool", label="„Heutiges Opfer“ auch im Spielchat verkünden", default="true"),
        dict(key="PLAYTIME_HIDE", type="names", label="In Ranglisten ausblenden",
             help="Minecraft-Namen, kommagetrennt."),
        dict(key="PLAYTIME_WITHOUT_AFK", type="bool", default="false",
             label="AFK-Zeit nicht als Spielzeit zählen (Ranglisten, Rollen, Wochenrückblick)",
             help="Braucht die Mod KriesePlaytime. Bereits vergebene Rollen können dadurch wegfallen."),
    ]),
    ("Wochenrückblick", "", [
        dict(key="RECAP_DAY", type="weekday", label="Wochentag", default="6"),
        dict(key="RECAP_HOUR", type="int", label="Uhrzeit (volle Stunde)", default="18", min=0, max=23),
        dict(key="TIMEZONE", type="text", label="Zeitzone", default="Europe/Berlin"),
    ]),
    ("Minecraft-Server", "", [
        dict(key="RCON_HOST", type="text", label="RCON-Host", default="mc",
             help="Container-Name oder IP des Minecraft-Servers.", test="rcon"),
        dict(key="RCON_PORT", type="int", label="RCON-Port", default="25575", min=1, max=65535),
        dict(key="RCON_PASSWORD", type="secret", label="RCON-Passwort", required=True),
        dict(key="WORLD_NAME", type="text", label="Weltordner", default="world",
             help="Groß-/Kleinschreibung beachten, z. B. MeineWelt."),
        dict(key="MAINTENANCE_DIR", type="text", label="Ordner von fiw-admin-tools",
             default="config/fiw-admin"),
        dict(key="LEDGER_DB", type="text", label="Pfad zur Ledger-Datenbank (SQLite)",
             help="Leer = automatisch suchen. Bei MySQL/MariaDB nicht nötig, das steht in config/ledger.toml."),
        dict(key="LEDGER_DB_HOST", type="text", label="MariaDB-Host für Ledger",
             help="Nur falls der Bot die Datenbank unter einer anderen Adresse erreicht als der Server. Leer = aus ledger.toml."),
    ]),
    ("Karte (BlueMap)", "", [
        dict(key="BLUEMAP_URL", type="url", label="Interne BlueMap-Adresse", test="bluemap",
             help="Container-Name + BlueMap-Port, z. B. http://<container>:8100"),
        dict(key="MAP_PUBLIC_URL", type="url", label="Öffentlicher Link (Button „Live-Karte“)"),
        dict(key="MAP_ID", type="text", label="Karten-ID", help="Leer = automatisch."),
        dict(key="MAP_CENTER", type="text", label="Mittelpunkt (x,z)", help="Leer = Spawn. Beispiel: -3116,-210"),
        dict(key="MAP_RADIUS", type="int", label="Radius in Blöcken", default="1500", min=100, max=20000),
        dict(key="MAP_INTERVAL", type="int", label="Aktualisieren alle … Sekunden", default="900", min=120, max=86400),
        dict(key="MAP_MAX_PX", type="int", label="Maximale Bildgröße (Pixel)", default="2048", min=256, max=4096),
    ]),
    ("Server-Steuerung (Pterodactyl)", "API-Schlüssel: Pterodactyl → Account → API Credentials.", [
        dict(key="PTERO_URL", type="url", label="Panel-Adresse", default="http://host.docker.internal",
             test="ptero"),
        dict(key="PTERO_SERVER_ID", type="text", label="Server-ID (kurz, 8 Zeichen)"),
        dict(key="PTERO_API_KEY", type="secret", label="API-Schlüssel"),
        dict(key="AUTO_RESTART", type="bool", label="Nach Absturz automatisch neu starten (max. 3× pro Stunde)",
             default="true"),
    ]),
    ("Warnungen", "Im Admin-Kanal, wenn der Wert 3 Prüfungen lang überschritten ist.", [
        dict(key="ALERT_TPS", type="float", label="TPS unter", default="15", min=1, max=20),
        dict(key="ALERT_RAM", type="float", label="RAM-Auslastung des Hosts über (%)", default="92", min=10, max=100),
    ]),
]

FIELDS = {f["key"]: f for _, _, fields in GROUPS for f in fields}
SNOWFLAKE = re.compile(r"^\d{15,22}$")
NAME = re.compile(r"^\.?\w{1,16}$")


def load() -> dict:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        return {k: str(v) for k, v in data.items() if k in FIELDS}
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        return {}


def apply():
    """Panel-Werte in die Umgebung übernehmen (vor allen anderen Modulen aufrufen)."""
    for k, v in load().items():
        os.environ[k] = v


def current() -> dict:
    """Aktuelle Werte fürs Panel. Geheimnisse werden nie zurückgegeben."""
    out = {}
    for k, f in FIELDS.items():
        v = os.getenv(k)
        if v is None:
            v = f.get("default", "")
        out[k] = {"set": bool(v)} if f["type"] == "secret" else v
    return out


def schema() -> list:
    return [{"title": t, "help": h, "fields": fields} for t, h, fields in GROUPS]


def _check(f: dict, v: str) -> str:
    t, label = f["type"], f["label"]
    if v == "":
        if f.get("required"):
            raise ValueError(f"„{label}“ darf nicht leer sein")
        return ""
    if t in ("channel", "role"):
        if not SNOWFLAKE.match(v):
            raise ValueError(f"„{label}“: ungültige ID")
    elif t in ("int", "float", "weekday"):
        try:
            n = float(v) if t == "float" else int(v)
        except ValueError:
            raise ValueError(f"„{label}“ muss eine Zahl sein")
        lo, hi = (0, 6) if t == "weekday" else (f.get("min"), f.get("max"))
        if (lo is not None and n < lo) or (hi is not None and n > hi):
            raise ValueError(f"„{label}“ muss zwischen {lo} und {hi} liegen")
        v = f"{n:g}" if t == "float" else str(n)
    elif t == "bool":
        v = "true" if v.lower() in ("1", "true", "on", "ja") else "false"
    elif t == "url":
        if not re.match(r"^https?://[^\s]+$", v):
            raise ValueError(f"„{label}“ muss mit http:// oder https:// beginnen")
        v = v.rstrip("/")
    elif t == "announce":
        kinds = {k for k, _ in ANNOUNCE_KINDS}
        parts = [p.strip() for p in v.split(",") if p.strip()]
        if any(p not in kinds for p in parts):
            raise ValueError(f"„{label}“: unbekannter Eintrag")
        v = ",".join(parts)
    elif t == "playtime_roles":
        parts = []
        for p in v.split(","):
            if not p.strip():
                continue
            h, _, r = p.partition(":")
            try:
                hours = float(h)
            except ValueError:
                raise ValueError("Spielzeit-Rollen: Stunden müssen eine Zahl sein")
            if hours <= 0 or not SNOWFLAKE.match(r.strip()):
                raise ValueError("Spielzeit-Rollen: bitte Stunden > 0 und eine Rolle wählen")
            parts.append(f"{hours:g}:{r.strip()}")
        v = ",".join(parts)
    elif t == "names":
        names = [n.strip() for n in v.split(",") if n.strip()]
        bad = [n for n in names if not NAME.match(n)]
        if bad:
            raise ValueError(f"„{label}“: ungültiger Name {bad[0]}")
        v = ",".join(names)
    elif t == "text" and ("\n" in v or len(v) > 300):
        raise ValueError(f"„{label}“ ist zu lang")
    elif t == "secret" and ("\n" in v or len(v) > 500):
        raise ValueError(f"„{label}“ ist ungültig")
    return v


def merged(updates: dict) -> dict:
    """Prüft die Eingaben und liefert alle effektiven Werte (für Tests vor dem Speichern)."""
    vals = {k: os.getenv(k, FIELDS[k].get("default", "")) for k in FIELDS}
    for k, v in (updates or {}).items():
        f = FIELDS.get(k)
        if not f:
            continue
        v = "" if v is None else str(v).strip()
        if f["type"] == "secret" and v == "":
            continue           # leer = bisheriges Geheimnis behalten
        vals[k] = _check(f, v)
    return vals


def save(updates: dict) -> list[str]:
    """Speichert Änderungen. Gibt die geänderten Schlüssel zurück."""
    vals = merged(updates)
    stored = load()
    changed = []
    for k, v in vals.items():
        before = os.getenv(k, FIELDS[k].get("default", ""))
        if k in stored or v != before:
            if v != before:
                changed.append(k)
            stored[k] = v
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(stored, indent=2, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(PATH)
    for k in changed:
        os.environ[k] = vals[k]
    global restart_needed
    restart_needed = restart_needed or bool(changed)
    return changed


def reset():
    """Alle Panel-Einstellungen verwerfen, danach gilt wieder die .env."""
    PATH.unlink(missing_ok=True)


# ---------- Verbindungstests ----------
async def test(what: str, vals: dict) -> str:
    import aiohttp

    if what == "rcon":
        from rcon import Rcon, RconError
        if not vals.get("RCON_PASSWORD"):
            raise ValueError("Kein RCON-Passwort gesetzt")
        r = Rcon(vals["RCON_HOST"], int(vals["RCON_PORT"] or 25575), vals["RCON_PASSWORD"])
        try:
            out = await r.command("list")
        except (RconError, OSError, TimeoutError) as e:
            raise ValueError(f"RCON: {e or type(e).__name__}")
        finally:
            await r.close()
        return "RCON verbunden: " + (out.splitlines()[0] if out else "OK")

    if what == "ptero":
        from ptero import Ptero, PteroError
        if not (vals.get("PTERO_URL") and vals.get("PTERO_API_KEY") and vals.get("PTERO_SERVER_ID")):
            raise ValueError("Adresse, Server-ID und API-Schlüssel ausfüllen")
        try:
            state = await Ptero(vals["PTERO_URL"], vals["PTERO_API_KEY"], vals["PTERO_SERVER_ID"], timeout=8).state()
        except PteroError as e:
            raise ValueError(str(e))
        return f"Pterodactyl verbunden, Server ist: {state}"

    if what == "bluemap":
        url = vals.get("BLUEMAP_URL")
        if not url:
            raise ValueError("Keine BlueMap-Adresse eingetragen")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
                async with s.get(url + "/settings.json") as r:
                    if r.status != 200:
                        raise ValueError(f"BlueMap antwortet mit {r.status}")
                    data = await r.json(content_type=None)
        except aiohttp.ClientError as e:
            raise ValueError(f"BlueMap nicht erreichbar ({type(e).__name__})")
        maps = data.get("maps") if isinstance(data, dict) else None
        return "BlueMap erreichbar" + (f", Karten: {', '.join(map(str, maps))}" if maps else "")

    raise ValueError("Unbekannter Test")
