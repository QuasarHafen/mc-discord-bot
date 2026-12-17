"""PvP-Treffer und „Heutiges Opfer“ (ohne Discord-Abhängigkeit, damit es testbar bleibt).

Datenquelle ist der Server-Mod PvPLog, der jeden Treffer von Spieler zu Spieler ins Log schreibt.
Gespeichert wird in store.data:
  pvp_hits      [[zeit, angreifer, opfer, schaden, waffe], ...]   (höchstens 90 Tage / 20 000 Einträge)
  victim_today  {"date": "2026-12-14", "name": ..., "by": ..., "at": ..., "damage": ..., "weapon": ...}
  victim_counts {"name": anzahl}
"""
from collections import defaultdict
from datetime import datetime

KEEP_DAYS = 90
MAX_HITS = 20_000


def setup(data: dict):
    data.setdefault("pvp_hits", [])
    data.setdefault("victim_today", {})
    data.setdefault("victim_counts", {})


def record(data: dict, ts: float, attacker: str, victim: str, damage: float, weapon: str, tz) -> dict | None:
    """Speichert einen Treffer. Gibt den Opfer-Eintrag zurück, wenn dies heute der erste Treffer war."""
    hits = data["pvp_hits"]
    hits.append([round(ts, 1), attacker, victim, round(damage, 2), weapon])
    cutoff = ts - KEEP_DAYS * 86400
    if len(hits) > MAX_HITS or (hits and hits[0][0] < cutoff):
        hits[:] = [h for h in hits[-MAX_HITS:] if h[0] >= cutoff]

    today = datetime.fromtimestamp(ts, tz).date().isoformat()
    if data["victim_today"].get("date") == today:
        return None
    entry = {"date": today, "name": victim, "by": attacker, "at": ts, "damage": damage, "weapon": weapon}
    data["victim_today"] = entry
    data["victim_counts"][victim] = data["victim_counts"].get(victim, 0) + 1
    return entry


def summary(data: dict, since: float, player: str | None = None) -> dict:
    """Wer hat wem wie viel Schaden gemacht (Paare), dazu Summen pro Spieler."""
    pairs = defaultdict(lambda: {"damage": 0.0, "hits": 0, "last": 0.0})
    dealt = defaultdict(float)
    taken = defaultdict(float)
    recent = []
    p = player.lower() if player else None
    for ts, a, v, dmg, weapon in data["pvp_hits"]:
        if ts < since or (p and p not in (a.lower(), v.lower())):
            continue
        e = pairs[(a, v)]
        e["damage"] += dmg
        e["hits"] += 1
        e["last"] = max(e["last"], ts)
        dealt[a] += dmg
        taken[v] += dmg
        recent.append((ts, a, v, dmg, weapon))
    return {
        "pairs": sorted(pairs.items(), key=lambda kv: -kv[1]["damage"]),
        "dealt": sorted(dealt.items(), key=lambda kv: -kv[1]),
        "taken": sorted(taken.items(), key=lambda kv: -kv[1]),
        "recent": sorted(recent, reverse=True),
    }


def hearts(damage: float) -> str:
    """Schaden als Herzen (2 Schaden = 1 Herz), deutsch formatiert."""
    h = damage / 2
    return (f"{h:.1f}".rstrip("0").rstrip(".") if h < 100 else f"{h:.0f}").replace(".", ",") + " ❤"


def weapon_name(weapon: str) -> str:
    if weapon == "hand":
        return "Faust"
    return weapon.replace("minecraft:", "").replace("_", " ")


def reset_today(data: dict) -> str | None:
    """Heutiges Opfer zurücksetzen (Test oder Fehler). Gibt den Namen zurück, der zurückgenommen wurde."""
    name = data["victim_today"].get("name")
    counts = data["victim_counts"]
    if name and counts.get(name):
        counts[name] -= 1
        if not counts[name]:
            del counts[name]
    data["victim_today"] = {}
    return name
