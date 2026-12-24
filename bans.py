"""Banns aus der banned-players.json des Servers lesen (nur lesend)."""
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


def find_ban(mc_dir: Path, name: str, names: dict[str, str] | None = None) -> dict | None:
    """Aktiver Bann eines Spielers als {name, reason, created, expires, expires_raw}, sonst None.

    expires ist None bei einem dauerhaften Bann. Steht dort etwas Unlesbares, ist zusätzlich
    expires_raw gesetzt. names: UUID -> aktueller Name (usercache), falls sich jemand umbenannt hat.
    Wirft OSError/ValueError, wenn die Datei nicht lesbar ist: "unbekannt" ist nicht "nicht gebannt".
    """
    data = json.loads((mc_dir / "banned-players.json").read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("banned-players.json hat ein unerwartetes Format")
    wanted = name.lower()
    for entry in data:
        if not isinstance(entry, dict):
            continue
        known = {str(entry.get("name") or "").lower(),
                 str((names or {}).get(str(entry.get("uuid", "")).lower()) or "").lower()}
        if wanted not in known:
            continue
        raw = str(entry.get("expires") or "forever")
        expires = None if raw == "forever" else _timestamp(raw)
        if expires is not None and expires <= time.time():
            continue   # abgelaufen, Minecraft räumt den Eintrag erst später weg
        return {"name": entry.get("name") or name, "reason": entry.get("reason") or "",
                "created": _timestamp(entry.get("created")), "expires": expires,
                "expires_raw": raw if raw != "forever" and expires is None else None}
    return None
