"""Liest die Datenbank der Mod Ledger (wer hat was wo abgebaut/platziert), ohne Discord-Abhängigkeit.

Die Datenbank wird vor dem Lesen kopiert, weil der Server sie gleichzeitig benutzt und der
Bot den Server-Ordner nur lesend eingebunden hat."""
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path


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


def _to_epoch(value) -> float | None:
    """Ledger speichert Zeiten je nach Version als Zahl (ms/s) oder als Text."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return value / 1000 if value > 10_000_000_000 else float(value)
    text = str(value).strip().replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:26], fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    try:
        return float(text)
    except ValueError:
        return None


def _columns(con, table: str) -> set[str]:
    return {r[1].lower() for r in con.execute(f'PRAGMA table_info("{table}")')}


def _table(con, *names: str) -> str | None:
    tables = {r[0].lower(): r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return next((tables[n.lower()] for n in names if n.lower() in tables), None)


def query(db: Path, x: int, y: int | None, z: int, radius: int = 3, since: float | None = None,
          limit: int = 15) -> list[dict]:
    """Letzte Aktionen im Umkreis. Wirft RuntimeError mit Hinweis, wenn das Schema unbekannt ist."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "ledger.sqlite"
        shutil.copy2(db, copy)
        for suffix in ("-wal", "-shm"):
            side = db.with_name(db.name + suffix)
            if side.exists():
                shutil.copy2(side, copy.with_name(copy.name + suffix))
        con = sqlite3.connect(copy)
        try:
            return _query(con, x, y, z, radius, since, limit)
        finally:
            con.close()


def _query(con, x, y, z, radius, since, limit) -> list[dict]:
    actions = _table(con, "actions")
    if not actions:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        raise RuntimeError("Tabelle 'actions' nicht gefunden. Vorhanden: " + ", ".join(tables))
    cols = _columns(con, actions)
    need = {"x", "y", "z"}
    if not need <= cols:
        raise RuntimeError(f"Unerwartete Spalten in {actions}: {', '.join(sorted(cols))}")

    select = ["a.x", "a.y", "a.z"]
    joins = []
    select.append("a.time" if "time" in cols else "NULL")

    def join(col, table_names, name_cols, alias):
        tbl = _table(con, *table_names)
        if col in cols and tbl:
            tcols = _columns(con, tbl)
            name_col = next((c for c in name_cols if c in tcols), None)
            if name_col:
                joins.append(f'LEFT JOIN "{tbl}" {alias} ON a.{col} = {alias}.id')
                select.append(f"{alias}.{name_col}")
                return
        select.append("NULL")

    join("action_id", ("ActionIdentifiers", "action_identifiers"), ("action_identifier", "identifier"), "ai")
    join("object_id", ("ObjectIdentifiers", "object_identifiers"), ("identifier",), "oi")
    join("old_object_id", ("ObjectIdentifiers", "object_identifiers"), ("identifier",), "oo")
    join("player_id", ("players",), ("player_name", "name"), "p")
    join("source", ("sources",), ("name", "source"), "s")
    join("world_id", ("worlds",), ("identifier",), "w")
    select.append("a.rolled_back" if "rolled_back" in cols else "0")

    where = ["a.x BETWEEN ? AND ?", "a.z BETWEEN ? AND ?"]
    params: list = [x - radius, x + radius, z - radius, z + radius]
    if y is not None:
        where.append("a.y BETWEEN ? AND ?")
        params += [y - radius, y + radius]
    order = "a.time DESC" if "time" in cols else "a.id DESC"
    sql = (f'SELECT {", ".join(select)} FROM "{actions}" a {" ".join(joins)} '
           f'WHERE {" AND ".join(where)} ORDER BY {order} LIMIT ?')
    params.append(limit * 5 if since else limit)

    out = []
    for row in con.execute(sql, params):
        ax, ay, az, t, action, obj, old_obj, player, source, world, rolled = row
        ts = _to_epoch(t)
        if since and ts and ts < since:
            continue
        out.append({"x": ax, "y": ay, "z": az, "time": ts,
                    "action": str(action or "?").split(":")[-1],
                    "object": str(obj or old_obj or "?").replace("minecraft:", ""),
                    "who": player or (str(source).split(":")[-1] if source else "?"),
                    "world": str(world or "").replace("minecraft:", ""),
                    "rolled_back": bool(rolled)})
        if len(out) >= limit:
            break
    return out
