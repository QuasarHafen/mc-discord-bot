"""Liest Spielerdaten vom Minecraft-Server (ohne Discord-Abhängigkeit):
Minecraft-Statistiken, Advancements, ChatMod-Spielzeit und die Namensliste."""
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import playtime as ptmod

# Alle Fortbewegungsarten, die zur "Strecke" zählen (Werte in cm)
DISTANCE_KEYS = (
    "walk_one_cm", "sprint_one_cm", "crouch_one_cm", "swim_one_cm", "walk_on_water_one_cm",
    "walk_under_water_one_cm", "climb_one_cm", "fly_one_cm", "aviate_one_cm", "boat_one_cm",
    "horse_one_cm", "minecart_one_cm", "pig_one_cm", "strider_one_cm", "happy_ghast_one_cm",
)
DIAMOND_BLOCKS = ("minecraft:diamond_ore", "minecraft:deepslate_diamond_ore")

# Kategorien für Bestenlisten: Schlüssel -> (Anzeigename, Einheit)
CATEGORIES = {
    "spielzeit": ("Spielzeit", "time"),
    "tode": ("Tode", "count"),
    "mobkills": ("Besiegte Mobs", "count"),
    "diamanten": ("Abgebaute Diamanten", "count"),
    "strecke": ("Zurückgelegte Strecke", "km"),
    "abbau": ("Abgebaute Blöcke", "count"),
    "spruenge": ("Sprünge", "count"),
    "advancements": ("Advancements", "count"),
}


@dataclass
class PlayerStats:
    uuid: str
    name: str
    playtime: float = 0.0          # Sekunden
    deaths: int = 0
    mob_kills: int = 0
    player_kills: int = 0
    diamonds: int = 0
    distance_km: float = 0.0
    mined: int = 0
    jumps: int = 0
    advancements: int = 0
    first_join: float | None = None   # Unix-Zeit
    last_join: float | None = None
    extra: dict = field(default_factory=dict)

    def value(self, category: str) -> float:
        return {
            "spielzeit": self.playtime, "tode": self.deaths, "mobkills": self.mob_kills,
            "diamanten": self.diamonds, "strecke": self.distance_km, "abbau": self.mined,
            "spruenge": self.jumps, "advancements": self.advancements,
        }[category]

    def metrics(self) -> dict[str, float]:
        return {c: self.value(c) for c in CATEGORIES}


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_usercache(mc_dir: Path) -> dict[str, str]:
    """UUID (klein) -> Spielername."""
    data = _read_json(mc_dir / "usercache.json") or []
    return {str(e.get("uuid", "")).lower(): e.get("name") for e in data
            if isinstance(e, dict) and e.get("name")}


def _first_dir(*candidates: Path) -> Path | None:
    return next((d for d in candidates if d.is_dir()), None)


def count_advancements(data: dict | None) -> int:
    """Erledigte Advancements ohne Rezepte."""
    if not isinstance(data, dict):
        return 0
    n = 0
    for key, entry in data.items():
        if key == "DataVersion" or "recipes/" in key or not isinstance(entry, dict):
            continue
        if entry.get("done"):
            n += 1
    return n


def parse_stats(data: dict | None) -> dict:
    """Wichtige Werte aus einer Minecraft-Statistikdatei."""
    stats = (data or {}).get("stats", {}) if isinstance(data, dict) else {}
    custom = stats.get("minecraft:custom", {})
    mined = stats.get("minecraft:mined", {})
    killed = stats.get("minecraft:killed", {})
    ticks = custom.get("minecraft:play_time") or custom.get("minecraft:play_one_minute") or 0
    cm = sum(custom.get(f"minecraft:{k}", 0) for k in DISTANCE_KEYS)
    return {
        "playtime": ticks / 20,
        "deaths": custom.get("minecraft:deaths", 0),
        "mob_kills": custom.get("minecraft:mob_kills", 0) or sum(killed.values()),
        "player_kills": custom.get("minecraft:player_kills", 0),
        "diamonds": sum(mined.get(b, 0) for b in DIAMOND_BLOCKS),
        "distance_km": cm / 100_000,
        "mined": sum(mined.values()),
        "jumps": custom.get("minecraft:jump", 0),
    }


def read_all(mc_dir: Path, world_name: str, online: set[str] | None = None,
             without_afk: bool = False) -> dict[str, PlayerStats]:
    """Alle Spieler mit ihren Werten, nach UUID. Spielzeit und Join-Daten kommen bevorzugt aus
    der Mod KriesePlaytime, dann aus ChatMod, sonst aus den Minecraft-Statistiken."""
    tracked = ptmod.load(mc_dir)
    world = mc_dir / world_name
    # Die usercache.json vergisst Spieler nach einem Monat, die Mod nicht
    names = {u: e.name for u, e in tracked.items()} | load_usercache(mc_dir)
    stats_dir = _first_dir(world / "players" / "stats", world / "stats")
    adv_dir = _first_dir(world / "players" / "advancements", world / "advancements")
    chatmod = _read_json(world / "chatmod_playerdata.json") or {}
    chatmod = {k.lower(): v for k, v in chatmod.items() if isinstance(v, dict)}
    try:
        chatmod_saved = (world / "chatmod_playerdata.json").stat().st_mtime
    except OSError:
        chatmod_saved = 0
    online = online or set()

    uuids = set(chatmod) | set(tracked)
    if stats_dir:
        uuids |= {f.stem.lower() for f in stats_dir.glob("*.json")}
    out: dict[str, PlayerStats] = {}
    now = time.time()
    for uuid in uuids:
        name = names.get(uuid)
        if not name:
            continue
        p = PlayerStats(uuid=uuid, name=name)
        if stats_dir:
            values = parse_stats(_read_json(stats_dir / f"{uuid}.json"))
            for k, v in values.items():
                setattr(p, k, v)
        if adv_dir:
            p.advancements = count_advancements(_read_json(adv_dir / f"{uuid}.json"))
        cm = chatmod.get(uuid)
        if cm:
            p.playtime = (cm.get("totalPlaytimeMillis") or 0) / 1000
            if name in online:
                since = max((cm.get("lastLoginTimeMillis") or 0) / 1000, chatmod_saved)
                p.playtime += max(0.0, now - since)
            if cm.get("firstLoginTimeMillis"):
                p.first_join = cm["firstLoginTimeMillis"] / 1000
            if cm.get("lastLoginTimeMillis"):
                p.last_join = cm["lastLoginTimeMillis"] / 1000
        tr = tracked.get(uuid)
        if tr:
            p.playtime = tr.period(0, without_afk)
            p.first_join = tr.first_join or p.first_join
            p.last_join = tr.last_seen or p.last_join
        out[uuid] = p
    return out


def leaderboard(players: dict[str, PlayerStats], category: str, hide: set[str] | None = None,
                limit: int = 10) -> list[tuple[str, float]]:
    hide = hide or set()
    rows = [(p.name, p.value(category)) for p in players.values()
            if p.name.lower() not in hide and p.value(category) > 0]
    rows.sort(key=lambda r: r[1], reverse=True)
    return rows[:limit]


def weekly_deltas(old: dict[str, dict], players: dict[str, PlayerStats]) -> dict[str, list[tuple[str, float]]]:
    """Zuwachs je Kategorie seit dem letzten Schnappschuss, absteigend sortiert."""
    result: dict[str, list[tuple[str, float]]] = {c: [] for c in CATEGORIES}
    for uuid, p in players.items():
        before = old.get(uuid, {})
        now = p.metrics()
        for c in CATEGORIES:
            # Neue Spieler (nicht im alten Schnappschuss) zählen voll für diese Woche
            diff = now[c] - before.get(c, 0)
            if diff > 0:
                result[c].append((p.name, diff))
    for c in result:
        result[c].sort(key=lambda r: r[1], reverse=True)
    return result


def snapshot(players: dict[str, PlayerStats]) -> dict[str, dict]:
    return {uuid: p.metrics() for uuid, p in players.items()}
