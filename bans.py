"""Banns des Servers lesen (nur lesend): banned-players.json von Minecraft und punishments.json von fiw admin utils."""
import json
import time
from datetime import datetime
from pathlib import Path

DATE_FORMAT = "%Y-%m-%d %H:%M:%S %z"   # so schreibt Minecraft Zeitpunkte


def _timestamp(text) -> float | None:
    try:
        return datetime.strptime(str(text), DATE_FORMAT).timestamp()
    except ValueError:
        return None


def _matches(wanted: str, uuid, name, names: dict[str, str]) -> bool:
    return wanted in (str(name or "").lower(), str(names.get(str(uuid or "").lower()) or "").lower())


def _vanilla(path: Path, wanted: str, names: dict[str, str]) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{path.name} hat ein unerwartetes Format")
    out = []
    for e in data:
        if not isinstance(e, dict) or not _matches(wanted, e.get("uuid"), e.get("name"), names):
            continue
        raw = str(e.get("expires") or "forever")
        expires = None if raw == "forever" else _timestamp(raw)
        out.append({"reason": e.get("reason") or "", "created": _timestamp(e.get("created")), "expires": expires,
                    "expires_raw": raw if raw != "forever" and expires is None else None})
    return out


def _fiw(folder: Path, wanted: str, names: dict[str, str]) -> list[dict]:
    """/fiw ban, /fiw tempban und /fiw punish. Zeiten in Millisekunden, expiryMillis 0 = dauerhaft."""
    try:
        data = json.loads((folder / "punishments.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []   # Mod nicht installiert oder noch niemand bestraft
    try:
        config = json.loads((folder / "punishment.json").read_text(encoding="utf-8"))
        if config.get("enabled") is False:
            return []   # Strafen abgeschaltet, dann setzt die Mod auch Banns nicht durch
    except (OSError, ValueError, AttributeError):
        pass
    players = data.get("players") if isinstance(data, dict) else None
    if not isinstance(players, dict):
        raise ValueError("punishments.json hat ein unerwartetes Format")
    out = []
    for uuid, rec in players.items():
        if not isinstance(rec, dict) or not _matches(wanted, uuid, rec.get("name"), names):
            continue
        ban = rec.get("activeBan")
        if isinstance(ban, dict):
            out.append({"reason": ban.get("reason") or "", "created": (ban.get("issuedAtMillis") or 0) / 1000 or None,
                        "expires": (ban.get("expiryMillis") or 0) / 1000 or None, "expires_raw": None})
    return out


def find_ban(mc_dir: Path, fiw_dir: Path, name: str, names: dict[str, str] | None = None) -> dict | None:
    """Aktiver Bann eines Spielers als {reason, created, expires, expires_raw}, sonst None.

    expires ist None bei einem dauerhaften Bann. Steht dort etwas Unlesbares, ist zusätzlich
    expires_raw gesetzt. names: UUID -> aktueller Name (usercache), falls sich jemand umbenannt hat.
    Gibt es mehrere Banns, zählt der, der am längsten gilt.
    Wirft OSError/ValueError, wenn eine Datei nicht lesbar ist: "unbekannt" ist nicht "nicht gebannt".
    """
    wanted, names = name.lower(), names or {}
    found = _vanilla(mc_dir / "banned-players.json", wanted, names) + _fiw(fiw_dir, wanted, names)
    # Abgelaufene Einträge räumen Minecraft und fiw erst später weg
    active = [b for b in found if b["expires"] is None or b["expires"] > time.time()]
    return max(active, key=lambda b: b["expires"] or float("inf"), default=None)
