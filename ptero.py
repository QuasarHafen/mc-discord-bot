"""Kleiner Client für die Client-API von Pterodactyl (Server starten/stoppen, Backups)."""
import asyncio

import aiohttp


class PteroError(Exception):
    pass


class Ptero:
    def __init__(self, url: str, api_key: str, server_id: str, timeout: float = 20):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.server = server_id
        self.headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json",
                        "Content-Type": "application/json"}

    async def _req(self, method: str, path: str, json=None):
        if not self.url.startswith(("http://", "https://")):
            raise PteroError("Keine Panel-Adresse eingetragen (PTERO_URL)")
        url = f"{self.url}/api/client/servers/{self.server}{path}"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout)) as s:
                async with s.request(method, url, headers=self.headers, json=json) as r:
                    if r.status == 204:
                        return None
                    try:
                        data = await r.json(content_type=None)
                    except ValueError:
                        data = None
                    if r.status >= 400:
                        detail = ""
                        if isinstance(data, dict) and data.get("errors"):
                            detail = data["errors"][0].get("detail", "")
                        raise PteroError(f"Panel antwortet mit {r.status}: {detail or 'unbekannter Fehler'}")
                    return data
        except (asyncio.TimeoutError, TimeoutError) as e:
            raise PteroError(f"Panel antwortet nicht unter {self.url} (Zeitüberschreitung)") from e
        except aiohttp.ClientError as e:
            raise PteroError(f"Panel unter {self.url} nicht erreichbar ({type(e).__name__})") from e

    async def state(self) -> str:
        """running, starting, stopping oder offline."""
        data = await self._req("GET", "/resources")
        return (data or {}).get("attributes", {}).get("current_state", "unknown")

    async def power(self, signal: str):
        if signal not in ("start", "stop", "restart", "kill"):
            raise ValueError(signal)
        await self._req("POST", "/power", {"signal": signal})

    async def backup(self, name: str) -> dict:
        data = await self._req("POST", "/backups", {"name": name})
        return (data or {}).get("attributes", {})

    async def backups(self) -> list[dict]:
        data = await self._req("GET", "/backups")
        return [b.get("attributes", {}) for b in (data or {}).get("data", [])]
