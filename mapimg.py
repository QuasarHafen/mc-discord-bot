"""Baut aus den Lowres-Kacheln von BlueMap ein Übersichtsbild (Draufsicht) mit Spielermarkern.

Kachelformat (BlueMap LowresTile): Bild ist (tileSize+1) breit und 2*(tileSize+1) hoch.
Obere Hälfte = Farbe (ARGB), untere Hälfte = Höhe in den Bits 0-15 (Grün/Blau, mit Vorzeichen).
Kachel-URL: maps/<map>/tiles/<lod>/x<ziffern>/z<ziffern>.png, z. B. x=-12 -> "x-1/2".
"""
import asyncio
import io
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont

BACKGROUND = (24, 27, 32)


def xz(v) -> tuple[int, int]:
    """Koordinaten aus {x, z}, {x, y, z}, [x, z] oder [x, y, z]."""
    if isinstance(v, dict):
        return int(float(v.get("x", 0))), int(float(v.get("z", 0)))
    if isinstance(v, (list, tuple)):
        if len(v) >= 3:
            return int(float(v[0])), int(float(v[2]))
        if len(v) == 2:
            return int(float(v[0])), int(float(v[1]))
    return 0, 0


def num(v, default: int) -> int:
    """Zahl aus 500, [500, 500] oder {"x": 500, ...}."""
    if isinstance(v, (list, tuple)) and v:
        v = v[0]
    elif isinstance(v, dict):
        v = v.get("x", next(iter(v.values()), default))
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def split_number(n: int) -> str:
    s = ""
    if n < 0:
        s, n = "-", -n
    return s + "".join(ch + "/" for ch in str(n))


def tile_path(x: int, z: int) -> str:
    return ("x" + split_number(x) + "z" + split_number(z))[:-1]


def decode_tile(data: bytes, tile: int):
    """Liefert (rgba[tile,tile,4], height[tile,tile]) aus einer Lowres-Kachel."""
    img = Image.open(io.BytesIO(data)).convert("RGBA")
    arr = np.asarray(img)
    size = arr.shape[1]                       # tileSize + 1
    color = arr[:tile, :tile].astype(np.float32)
    meta = arr[size:size + tile, :tile].astype(np.int32)
    if meta.shape[:2] != (tile, tile):        # unerwartetes Format: ohne Höhen
        return color, None
    h = (meta[..., 1] << 8) | meta[..., 2]
    h = np.where(h > 0x8000, h - 0x10000, h).astype(np.float32)
    return color, h


def choose_lod(span_blocks: int, lod_factor: int, lod_count: int, max_px: int) -> int:
    for lod in range(1, lod_count + 1):
        if span_blocks / lod_factor ** (lod - 1) <= max_px:
            return lod
    return lod_count


async def render(fetch, settings: dict, center: tuple[int, int], radius: int,
                 max_px: int = 2048, players: list[dict] | None = None,
                 places: list[dict] | None = None) -> bytes:
    """fetch(pfad) -> bytes | None, Pfad relativ zum Kartenordner (z. B. 'tiles/1/x0/z0.png')."""
    low = settings.get("lowres") if isinstance(settings.get("lowres"), dict) else {}
    tile = num(low.get("tileSize"), 500)
    factor = num(low.get("lodFactor"), 5)
    lod_count = num(low.get("lodCount"), 3)

    cx, cz = center
    min_x, max_x, min_z, max_z = cx - radius, cx + radius, cz - radius, cz + radius
    lod = choose_lod(2 * radius, factor, lod_count, max_px)
    bpp = factor ** (lod - 1)                 # Blöcke pro Pixel
    tile_blocks = tile * bpp

    tx0, tx1 = math.floor(min_x / tile_blocks), math.floor((max_x - 1) / tile_blocks)
    tz0, tz1 = math.floor(min_z / tile_blocks), math.floor((max_z - 1) / tile_blocks)
    w, h = (tx1 - tx0 + 1) * tile, (tz1 - tz0 + 1) * tile
    color = np.zeros((h, w, 4), np.float32)
    height = np.full((h, w), np.nan, np.float32)

    sem = asyncio.Semaphore(8)

    async def load(tx, tz):
        async with sem:
            data = await fetch(f"tiles/{lod}/{tile_path(tx, tz)}.png")
        if not data:
            return
        try:
            c, hh = await asyncio.to_thread(decode_tile, data, tile)
        except Exception:
            return
        oy, ox = (tz - tz0) * tile, (tx - tx0) * tile
        color[oy:oy + tile, ox:ox + tile] = c
        if hh is not None:
            height[oy:oy + tile, ox:ox + tile] = hh

    await asyncio.gather(*(load(tx, tz) for tx in range(tx0, tx1 + 1) for tz in range(tz0, tz1 + 1)))
    found = bool((color[..., 3] > 0).any())

    def compose() -> bytes:
        rgb = color[..., :3]
        alpha = color[..., 3:4] / 255.0
        # Schummerung: Licht von Nordwesten
        if not np.isnan(height).all():
            hh = np.nan_to_num(height, nan=float(np.nanmean(height)))
            slope = (hh - np.roll(np.roll(hh, 1, 0), 1, 1)) / bpp
            shade = np.clip(1 + 0.12 * slope, 0.7, 1.25)[..., None]
            rgb = np.clip(rgb * shade, 0, 255)
        bg = np.array(BACKGROUND, np.float32)
        img_arr = (rgb * alpha + bg * (1 - alpha)).astype(np.uint8)

        # auf den gewünschten Bereich zuschneiden
        ox = (min_x - tx0 * tile_blocks) // bpp
        oz = (min_z - tz0 * tile_blocks) // bpp
        span = (2 * radius) // bpp
        img = Image.fromarray(img_arr, "RGB").crop((ox, oz, ox + span, oz + span))

        scale = 1
        while img.width * (scale + 1) <= max_px and img.width * scale < 900:
            scale += 1
        if scale > 1:
            img = img.resize((img.width * scale, img.height * scale), Image.NEAREST)
        px_per_block = scale / bpp

        draw = ImageDraw.Draw(img)
        font_size = max(14, img.width // 70)
        unit = "Blöcke"
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", font_size)
        except OSError:
            font = ImageFont.load_default(size=font_size)
            unit = "Bloecke"           # Standardschrift kann kein ö
        r = max(5, img.width // 160)

        # Mittelpunkt / Spawn
        sx, sz = (cx - min_x) * px_per_block, (cz - min_z) * px_per_block
        draw.line((sx - r, sz, sx + r, sz), fill=(255, 255, 255), width=2)
        draw.line((sx, sz - r, sx, sz + r), fill=(255, 255, 255), width=2)

        # Gespeicherte Orte: blaue Raute mit Namen
        for pl in places or []:
            px = (pl["x"] - min_x) * px_per_block
            pz = (pl["z"] - min_z) * px_per_block
            if not (0 <= px < img.width and 0 <= pz < img.height):
                continue
            d = r + 2
            draw.polygon([(px, pz - d), (px + d, pz), (px, pz + d), (px - d, pz)],
                         fill=(52, 152, 219), outline=(255, 255, 255))
            draw.text((px + d + 4, pz), pl.get("name", "?"), font=font, anchor="lm",
                      fill=(190, 225, 255), stroke_width=3, stroke_fill=(0, 0, 0))

        for p in players or []:
            if not isinstance(p, dict) or p.get("foreign") or p.get("position") is None:
                continue
            x, z = xz(p.get("position"))
            px = (x - min_x) * px_per_block
            pz = (z - min_z) * px_per_block
            if not (0 <= px < img.width and 0 <= pz < img.height):
                continue
            draw.ellipse((px - r, pz - r, px + r, pz + r), fill=(255, 196, 0), outline=(0, 0, 0), width=2)
            draw.text((px + r + 4, pz), p.get("name", "?"), font=font, anchor="lm",
                      fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0))

        # Maßstab unten links
        bar_blocks = next(b for b in (50, 100, 250, 500, 1000, 2500, 5000, 10000)
                          if b * px_per_block >= img.width / 8)
        bar = bar_blocks * px_per_block
        y = img.height - 24
        draw.rectangle((16, y, 16 + bar, y + 6), fill=(255, 255, 255), outline=(0, 0, 0))
        draw.text((16, y - 6), f"{bar_blocks} {unit}", font=font, anchor="ld",
                  fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0))

        out = io.BytesIO()
        img.save(out, "JPEG", quality=85, optimize=True)
        return out.getvalue()

    if not found:
        raise LookupError("Keine Kartenkacheln gefunden (rendert BlueMap schon?)")
    return await asyncio.to_thread(compose)
