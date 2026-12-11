"""Liest die Datenbank der Mod Ledger (wer hat was wo abgebaut/platziert), ohne Discord-Abhängigkeit.

Unterstützt zwei Speicherarten:
- SQLite (Standard): die Datei wird vor dem Lesen kopiert, weil der Server sie gleichzeitig benutzt
  und der Bot den Server-Ordner nur lesend eingebunden hat.
- MySQL/MariaDB über die Erweiterung „Ledger Databases“: Zugangsdaten kommen aus config/ledger.toml.
  Der Bot liest nur (SELECT), schreibt nie."""
import os
import re
import shutil
import socket
import sqlite3
import struct
import tempfile
from datetime import datetime, timezone
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None


def find_db(mc_dir: Path, world_name: str, override: str = "") -> Path | None:
    """Sucht die Ledger-Datenbank.

    LEDGER_DB darf ein Pfad im Container (/mc/...), ein Pfad relativ zum Server-Ordner
    (z. B. KrieseV2/ledger.sqlite) oder der Pfad auf dem Host (/var/lib/pterodactyl/volumes/<uuid>/...) sein.
    Ohne Treffer wird der Server-Ordner nach ledger*.sqlite / ledger*.db durchsucht.
    """
    candidates: list[Path] = []
    if override:
        o = override.strip()
        candidates.append(Path(o))
        candidates.append(mc_dir / o.lstrip("/"))
        if "/volumes/" in o:                       # Host-Pfad -> Pfad im Container
            rest = o.split("/volumes/", 1)[1].split("/", 1)
            if len(rest) == 2:
                candidates.append(mc_dir / rest[1])
    candidates += [mc_dir / world_name / "ledger.sqlite", mc_dir / "ledger.sqlite",
                   mc_dir / "world" / "ledger.sqlite", mc_dir / "config" / "ledger" / "ledger.sqlite"]
    for p in candidates:
        if p.is_file():
            return p
    # Notfall: höchstens drei Ebenen tief suchen (mods/ und Backups auslassen)
    skip = {"mods", "libraries", "versions", "backups", "crash-reports", "logs", ".fabric", "automodpack"}
    try:
        for depth in range(4):
            for p in sorted(mc_dir.glob("/".join(["*"] * depth + ["ledger*"]))):
                if p.suffix in (".sqlite", ".db") and p.is_file() and not skip & set(p.relative_to(mc_dir).parts):
                    return p
    except OSError:
        pass
    return None


def _to_epoch(value, naive_tz=timezone.utc) -> float | None:
    """Ledger speichert Zeiten je nach Version als Zahl (ms/s) oder als Text.
    Zeiten ohne Zeitzone werden als `naive_tz` gelesen (MariaDB: Ortszeit des Servers)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=naive_tz)).timestamp()
    if isinstance(value, (int, float)):
        return value / 1000 if value > 10_000_000_000 else float(value)
    text = str(value).strip().replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:26], fmt).replace(tzinfo=naive_tz).timestamp()
        except ValueError:
            continue
    try:
        return float(text)
    except ValueError:
        return None


def _local_tz():
    """Zeitzone des Servers (TIMEZONE aus den Einstellungen, Standard Europe/Berlin)."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(os.getenv("TIMEZONE") or "Europe/Berlin")
    except Exception:
        return timezone.utc


# ---------- MySQL/MariaDB ----------
def _gateway() -> str | None:
    """Standard-Gateway des Containers = der Docker-Host aus Sicht des Bots."""
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            f = line.split()
            if f[1] == "00000000":
                return socket.inet_ntoa(struct.pack("<L", int(f[2], 16)))
    except (OSError, ValueError, IndexError):
        pass
    return None


def mysql_config(mc_dir: Path, host_override: str = "") -> dict | None:
    """Liest [database_extensions] aus config/ledger.toml. None, wenn Ledger SQLite nutzt."""
    cfg_file = mc_dir / "config" / "ledger.toml"
    if tomllib is None or not cfg_file.is_file():
        return None
    try:
        data = tomllib.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ext = data.get("database_extensions") or {}
    kind = str(ext.get("database", "")).upper()
    if kind not in ("MYSQL", "MARIADB"):
        return None
    url = str(ext.get("url", "")).strip()
    # erlaubt: host:port/db, jdbc:mariadb://host:port/db?..., mysql://host/db
    url = re.sub(r"^(jdbc:)?(mysql|mariadb)://", "", url).split("?", 1)[0]
    hostport, _, dbname = url.partition("/")
    host, _, port = hostport.partition(":")
    host = host_override or host or "localhost"
    if host in ("localhost", "127.0.0.1", "::1"):
        # "localhost" meint den Host des Minecraft-Containers – im Bot-Container ist das das Gateway
        host = _gateway() or host
    return {"kind": kind, "host": host, "port": int(port or 3306), "database": dbname or "ledger",
            "user": str(ext.get("username", "")), "password": str(ext.get("password", ""))}


class _Sqlite:
    ph = "?"
    naive_tz = timezone.utc

    def __init__(self, con):
        self.con = con

    def q(self, name):
        return f'"{name}"'

    def tables(self):
        return [r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type='table'")]

    def columns(self, table):
        return {r[1].lower() for r in self.con.execute(f'PRAGMA table_info("{table}")')}

    def rows(self, sql, params):
        return list(self.con.execute(sql, params))


class _Mysql:
    ph = "%s"

    def __init__(self, con):
        self.con = con
        self.naive_tz = _local_tz()     # DATETIME-Spalten haben keine Zeitzone, Ledger schreibt Ortszeit

    def q(self, name):
        return f"`{name}`"

    def _all(self, sql, params=()):
        with self.con.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def tables(self):
        return [r[0] for r in self._all("SHOW TABLES")]

    def columns(self, table):
        return {r[0].lower() for r in self._all(f"SHOW COLUMNS FROM `{table}`")}

    def rows(self, sql, params):
        return self._all(sql, params)


def find_source(mc_dir: Path, world_name: str, override: str = "", mysql_host: str = ""):
    """Path (SQLite), dict (MySQL/MariaDB) oder None."""
    return mysql_config(mc_dir, mysql_host) or find_db(mc_dir, world_name, override)


def query(src, x: int, y: int | None, z: int, radius: int = 3, since: float | None = None,
          limit: int = 15, action_filter: list[str] | None = None, player_filter: str | None = None) -> list[dict]:
    """Letzte Aktionen im Umkreis. Wirft RuntimeError mit Hinweis, wenn etwas nicht passt."""
    if isinstance(src, dict):
        try:
            import pymysql
        except ImportError:
            raise RuntimeError("Python-Paket pymysql fehlt – Bot neu bauen (docker compose up -d --build)")
        try:
            con = pymysql.connect(host=src["host"], port=src["port"], user=src["user"], password=src["password"],
                                  database=src["database"], connect_timeout=8, read_timeout=90, charset="utf8mb4")
        except pymysql.MySQLError as e:
            code = e.args[0] if e.args else ""
            hint = {1045: "Benutzer/Passwort aus ledger.toml abgelehnt",
                    1130: "Datenbank erlaubt keine Verbindung von der IP des Bots",
                    2003: f"{src['host']}:{src['port']} nicht erreichbar (Firewall?)"}.get(code, str(e))
            raise RuntimeError(f"{src['kind']}: {hint}")
        try:
            return _query(_Mysql(con), x, y, z, radius, since, limit, action_filter, player_filter)
        finally:
            con.close()

    db = Path(src)
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "ledger.sqlite"
        shutil.copy2(db, copy)
        for suffix in ("-wal", "-shm"):
            side = db.with_name(db.name + suffix)
            if side.exists():
                shutil.copy2(side, copy.with_name(copy.name + suffix))
        con = sqlite3.connect(copy)
        try:
            return _query(_Sqlite(con), x, y, z, radius, since, limit, action_filter, player_filter)
        finally:
            con.close()


def _query(db, x, y, z, radius, since, limit, action_filter=None, player_filter=None) -> list[dict]:
    all_tables = db.tables()
    lookup = {t.lower(): t for t in all_tables}

    def table(*names):
        return next((lookup[n.lower()] for n in names if n.lower() in lookup), None)

    actions = table("actions")
    if not actions:
        raise RuntimeError("Tabelle 'actions' nicht gefunden. Vorhanden: " + ", ".join(all_tables))
    cols = db.columns(actions)
    need = {"x", "y", "z"}
    if not need <= cols:
        raise RuntimeError(f"Unerwartete Spalten in {actions}: {', '.join(sorted(cols))}")

    select = ["a.x", "a.y", "a.z"]
    joins = []
    select.append("a.time" if "time" in cols else "NULL")

    def join(col, table_names, name_cols, alias):
        tbl = table(*table_names)
        if col in cols and tbl:
            tcols = db.columns(tbl)
            name_col = next((c for c in name_cols if c in tcols), None)
            if name_col:
                joins.append(f"LEFT JOIN {db.q(tbl)} {alias} ON a.{col} = {alias}.id")
                select.append(f"{alias}.{name_col}")
                joined[alias] = (db.q(tbl), name_col, col)
                return
        select.append("NULL")

    joined: dict[str, tuple] = {}
    join("action_id", ("ActionIdentifiers", "action_identifiers"), ("action_identifier", "identifier"), "ai")
    join("object_id", ("ObjectIdentifiers", "object_identifiers"), ("identifier",), "oi")
    join("old_object_id", ("ObjectIdentifiers", "object_identifiers"), ("identifier",), "oo")
    join("player_id", ("players",), ("player_name", "name"), "p")
    join("source", ("sources",), ("name", "source"), "s")
    join("world_id", ("worlds",), ("identifier",), "w")
    select.append("a.rolled_back" if "rolled_back" in cols else "0")

    ph = db.ph
    where = [f"a.x BETWEEN {ph} AND {ph}", f"a.z BETWEEN {ph} AND {ph}"]
    params: list = [x - radius, x + radius, z - radius, z + radius]
    if y is not None:
        where.append(f"a.y BETWEEN {ph} AND {ph}")
        params += [y - radius, y + radius]
    # Filter über die IDs statt über die verknüpften Namen, damit MariaDB die Indizes
    # der großen actions-Tabelle nutzen kann (sonst wird die ganze Tabelle gelesen)
    def ids_for(alias, sql_cond, values):
        tbl, name_col, col = joined[alias]
        found = [r[0] for r in db.rows(f"SELECT id FROM {tbl} WHERE {sql_cond.format(c=name_col)}", values)]
        return col, found

    if action_filter:
        if "ai" not in joined:
            raise RuntimeError("Filtern nach Aktion geht mit dieser Ledger-Datenbank nicht")
        names = list(action_filter) + [f"ledger:{a}" for a in action_filter]   # mit/ohne Namensraum
        col, found = ids_for("ai", "{c} IN (" + ", ".join([ph] * len(names)) + ")", names)
        if not found:
            return []
        where.append(f"a.{col} IN ({', '.join([ph] * len(found))})")
        params += found
    if player_filter:
        if "p" not in joined:
            raise RuntimeError("Filtern nach Spieler geht mit dieser Ledger-Datenbank nicht")
        col, found = ids_for("p", "LOWER({c}) = " + ph, [player_filter.lower()])
        if not found:
            raise RuntimeError(f"Spieler „{player_filter}“ kommt in Ledger nicht vor")
        where.append(f"a.{col} IN ({', '.join([ph] * len(found))})")
        params += found
    # Zeitraum direkt in der Abfrage (MariaDB: DATETIME in Ortszeit). Bei SQLite ist das Format
    # je nach Version Text oder Zahl, dort wird weiter unten in Python gefiltert.
    if since and "time" in cols and isinstance(db, _Mysql):
        where.append(f"a.time >= {ph}")
        params.append(datetime.fromtimestamp(since, db.naive_tz).replace(tzinfo=None))
    order = "a.time DESC" if "time" in cols else "a.id DESC"
    sql = (f'SELECT {", ".join(select)} FROM {db.q(actions)} a {" ".join(joins)} '
           f'WHERE {" AND ".join(where)} ORDER BY {order} LIMIT {ph}')
    time_in_sql = since and "time" in cols and isinstance(db, _Mysql)
    params.append(limit * 20 if since and not time_in_sql else limit)

    out = []
    for row in db.rows(sql, params):
        ax, ay, az, t, action, obj, old_obj, player, source, world, rolled = row
        ts = _to_epoch(t, db.naive_tz)
        if since and ts and ts < since:
            continue
        act = str(action or "?").split(":")[-1]
        new, old = str(obj or ""), str(old_obj or "")
        # beim Abbauen ist der neue Zustand Luft -> den abgebauten Block zeigen
        shown = old if (act == "block-break" or new.endswith("air")) and old and not old.endswith("air") else (new or old)
        out.append({"x": ax, "y": ay, "z": az, "time": ts,
                    "action": act,
                    "object": (shown or "?").replace("minecraft:", ""),
                    "who": player or (str(source).split(":")[-1] if source else "?"),
                    "is_player": bool(player),
                    "world": str(world or "").replace("minecraft:", ""),
                    "rolled_back": bool(rolled)})
        if len(out) >= limit:
            break
    return out


def group(rows: list[dict], gap: float = 120) -> list[dict]:
    """Fasst aufeinanderfolgende gleiche Aktionen (gleicher Verursacher, gleiche Aktion, gleiches Item)
    zusammen, wenn zwischen ihnen höchstens `gap` Sekunden liegen. Ergänzt "count", "first"/"last"
    (Zeitspanne) und "spots" (Anzahl verschiedener Positionen)."""
    out: list[dict] = []
    for r in rows:
        prev = out[-1] if out else None
        if (prev and (prev["who"], prev["action"], prev["object"], prev["rolled_back"], prev["world"])
                == (r["who"], r["action"], r["object"], r["rolled_back"], r["world"])
                and prev["first"] and r["time"] and abs(prev["first"] - r["time"]) <= gap):
            prev["count"] += 1
            prev["first"] = r["time"]                 # Liste ist absteigend sortiert
            prev["_spots"].add((r["x"], r["y"], r["z"]))
            continue
        g = dict(r, count=1, first=r["time"], last=r["time"], _spots={(r["x"], r["y"], r["z"])})
        out.append(g)
    for g in out:
        g["spots"] = len(g.pop("_spots"))
    return out
