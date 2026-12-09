"""Minimaler asynchroner RCON-Client für Minecraft."""
import asyncio
import re
import struct

COLOR_RE = re.compile(r"§.")


class RconError(Exception):
    pass


class Rcon:
    def __init__(self, host: str, port: int, password: str, timeout: float = 5.0):
        self.host, self.port, self.password, self.timeout = host, port, password, timeout
        self.reader = self.writer = None
        self.req_id = 0
        self.lock = asyncio.Lock()

    async def _send(self, ptype: int, payload: str) -> int:
        self.req_id = (self.req_id + 1) % 2_000_000_000
        body = struct.pack("<ii", self.req_id, ptype) + payload.encode("utf-8") + b"\x00\x00"
        self.writer.write(struct.pack("<i", len(body)) + body)
        await self.writer.drain()
        return self.req_id

    async def _recv(self) -> tuple[int, str]:
        raw = await asyncio.wait_for(self.reader.readexactly(4), self.timeout)
        (length,) = struct.unpack("<i", raw)
        body = await asyncio.wait_for(self.reader.readexactly(length), self.timeout)
        rid, _ptype = struct.unpack("<ii", body[:8])
        return rid, body[8:-2].decode("utf-8", "replace")

    async def _connect(self):
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), self.timeout)
        await self._send(3, self.password)
        rid, _ = await self._recv()
        if rid == -1:
            await self.close()
            raise RconError("RCON-Passwort ist falsch")

    async def close(self):
        if self.writer:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except Exception:
                pass
        self.reader = self.writer = None

    async def command(self, cmd: str) -> str:
        async with self.lock:
            for attempt in (1, 2):
                try:
                    if self.writer is None:
                        await self._connect()
                    rid = await self._send(2, cmd)
                    # Nur die Antwort mit unserer Nummer nehmen. Reste älterer,
                    # aufgeteilter Antworten werden verworfen.
                    for _ in range(10):
                        got, text = await self._recv()
                        if got == rid:
                            return COLOR_RE.sub("", text)
                    raise RconError("Keine passende RCON-Antwort erhalten")
                except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError) as e:
                    await self.close()
                    if attempt == 2:
                        raise RconError(f"Server nicht erreichbar ({type(e).__name__})") from e
        raise RconError("unerreichbar")


LIST_RE = re.compile(r"There are (\d+) of a max of (\d+) players online:?\s*(.*)", re.S)
MSPT_RE = re.compile(r"Average time per tick:\s*([\d.,]+)\s*ms")


NAME_RE = re.compile(r"\.?\w{1,16}")   # Java-Namen, Bedrock-Namen mit Punkt davor


def valid_name(name: str) -> bool:
    return bool(NAME_RE.fullmatch(name))


def parse_list(text: str) -> tuple[int, int, list[str]] | None:
    m = LIST_RE.search(text)
    if not m:
        return None
    first_line = m.group(3).split("\n")[0]
    names = [n.strip() for n in first_line.split(",") if valid_name(n.strip())]
    return int(m.group(1)), int(m.group(2)), names


def parse_mspt(text: str) -> float | None:
    m = MSPT_RE.search(text)
    return float(m.group(1).replace(",", ".")) if m else None
