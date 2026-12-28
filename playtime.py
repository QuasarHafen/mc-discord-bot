"""Liest die Spielzeiten der Mod KriesePlaytime (playtime/playtime.json im Serverordner).
Ohne Discord-Abhängigkeit. Fehlt die Datei, liefert load() ein leeres Dict, und der Bot
nutzt wie bisher ChatMod bzw. die Minecraft-Statistiken."""
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("mcbot.playtime")

# Die Mod speichert alle 30 s, solange jemand online ist. Ältere Daten = Server steht.
FRESH = 120
# Zeiträume für /spielzeit: Schlüssel -> (Anzeigename, Tage; 0 = insgesamt)
PERIODS = {"gesamt": ("insgesamt", 0), "heute": ("heute", 1),
           "woche": ("letzte 7 Tage", 7), "monat": ("letzte 30 Tage", 30)}

_last_good: dict = {}   # Pfad -> zuletzt lesbarer Inhalt


@dataclass
class Session:
    start: float
    total: float
    afk: float
    is_afk: bool = False
    end: float | None = None


@dataclass
class Entry:
    """Zeiten in Sekunden, Zeitpunkte als Unix-Zeit. total enthält die AFK-Zeit."""
    uuid: str
    name: str
    total: float
    afk: float
    imported: float = 0.0
    first_join: float | None = None
    last_seen: float | None = None
    joins: int = 0
    session: Session | None = None
    sessions: list[Session] = field(default_factory=list)
    days: dict[str, tuple[float, float]] = field(default_factory=dict)
    today: date | None = None

    def period(self, days: int, without_afk: bool = False) -> float:
        """Spielzeit der letzten `days` Tage (heute zählt mit), 0 = insgesamt."""
        if days <= 0:
            total, afk = self.total, self.afk
        else:
            first = (self.today - timedelta(days=days - 1)).isoformat()
            rows = [v for d, v in self.days.items() if d >= first]
            total, afk = sum(r[0] for r in rows), sum(r[1] for r in rows)
        return max(0.0, total - afk) if without_afk else total


def _session(s: dict) -> Session:
    return Session(start=s.get("start", 0) / 1000, total=s.get("total", 0) / 1000, afk=s.get("afk", 0) / 1000,
                   is_afk=bool(s.get("isAfk")), end=(s.get("end") or 0) / 1000 or None)


def _entry(uuid: str, p: dict, updated: float, now: float, today: date) -> Entry:
    e = Entry(uuid=uuid.lower(), name=p["name"], total=p.get("total", 0) / 1000, afk=p.get("afk", 0) / 1000,
              imported=p.get("imported", 0) / 1000, first_join=(p.get("firstJoin") or 0) / 1000 or None,
              last_seen=(p.get("lastSeen") or 0) / 1000 or None, joins=p.get("joins", 0), today=today,
              sessions=[_session(s) for s in p.get("sessions") or []],
              days={d: (v[0] / 1000, v[1] / 1000) for d, v in (p.get("days") or {}).items()})
    # Ist der Server abgestürzt, steht die Sitzung noch in der Datei, wird aber nicht mehr aktualisiert
    if p.get("session") and now - updated <= FRESH:
        e.session = _session(p["session"])
        extra = max(0.0, now - updated)   # seit dem letzten Speichern vergangen
        extra_afk = extra if e.session.is_afk else 0.0
        e.total, e.afk = e.total + extra, e.afk + extra_afk
        e.session.total, e.session.afk = e.session.total + extra, e.session.afk + extra_afk
        t, a = e.days.get(today.isoformat(), (0.0, 0.0))
        e.days[today.isoformat()] = (t + extra, a + extra_afk)
        e.last_seen = now
    return e


def load(mc_dir: Path, now: float | None = None) -> dict[str, Entry]:
    """Alle Spieler nach UUID (klein), auf `now` hochgerechnet. Leer, wenn die Mod nicht läuft."""
    path = mc_dir / "playtime" / "playtime.json"
    now = time.time() if now is None else now
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("players"), dict):
            raise ValueError("unerwartetes Format")
        _last_good[path] = data
    except FileNotFoundError:
        _last_good.pop(path, None)
        return {}
    except (OSError, ValueError) as e:
        # Nicht auf ChatMod zurückfallen, sonst springen die Werte und Rollen hin und her
        log.warning("%s nicht lesbar: %s", path, e)
        data = _last_good.get(path)
        if data is None:
            return {}
    try:
        tz = ZoneInfo(data.get("timezone") or "Europe/Berlin")
    except (KeyError, ValueError):
        tz = ZoneInfo("Europe/Berlin")
    today = datetime.fromtimestamp(now, tz).date()
    updated = data.get("updatedAt", 0) / 1000
    out = {}
    for uuid, p in data["players"].items():
        if not isinstance(p, dict) or not p.get("name"):
            continue   # übernommen, aber Name noch unbekannt (kommt beim nächsten Join)
        try:
            out[uuid.lower()] = _entry(uuid, p, updated, now, today)
        except (TypeError, ValueError, IndexError, KeyError) as e:
            log.warning("Spielzeit von %s übersprungen: %s", uuid, e)
    return out
