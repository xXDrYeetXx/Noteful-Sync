"""Ink layer stroke stream (field 2 of a layer record, type 0x06).

The stream is a sequence of records:

``f1 01`` stroke::

    +0   f1 01
    +2   u64   stroke id (random)
    +10  u16   tool flags: bit 0 = points carry pressure (pen),
               bit 1 = partly erased (segment mask present), bit 2 = tape revealed
    +12  u64   clock created   (µs since 2001-01-01, HLC style)
    +20  u64   clock 2
    +28  u64   clock modified
    +36  u32   0
    +40  f64   base width
    +48  u32   0
    +52  u32   point count n
    [bit 1]  u32 0, u32 n-1, (n-1) * (f32 a, f32 b)   erased part of each segment, see ``Stroke.runs``
    d = 3 values per point with pressure (x, y, pressure), else 2 (x, y)
    n <= 4:  n * d * f32
    n >= 5:  f32 (min, range) per value, then n * d * u16 normalised to 0..65535

``f1 02`` colour change (applies to following strokes)::

    +2   f64 r, g, b, a
    +34  u16 style: 0 pen, 1 highlighter, 2 tape
    +36  6 bytes 0, u16 0

The tool flags only describe the point layout; how a stroke looks comes from the style.
Highlighter and tape widths are half the band width. Bit 2 marks a tape the user tapped open
(revealed: drawn as an outline, the content under it readable).

The layout was verified on every stroke of a live library (~37k strokes) and against the app.
"""

from __future__ import annotations

import os
import struct
import time
from dataclasses import dataclass, field

STROKE, COLOR = b"\xf1\x01", b"\xf1\x02"
APPLE_EPOCH = 978307200  # 2001-01-01 in unix seconds

TOOL_PEN = 1
TOOL_HIGHLIGHTER = 0
F_PRESSURE = 1  # tool bit: points carry pressure (pen); clear for highlighter and tape
F_ERASED = 2  # tool bit: a per-segment mask of what the pixel eraser removed
F_REVEALED = 4  # tool bit: tape tapped open

STYLE_PEN, STYLE_HIGHLIGHTER, STYLE_TAPE = 0, 1, 2

_last_clock = 0


def new_clock() -> bytes:
    """Monotonic µs-since-2001 clock, like Noteful's own."""
    global _last_clock
    now = int((time.time() - APPLE_EPOCH) * 1_000_000)
    _last_clock = max(now, _last_clock + 1)
    return struct.pack(">Q", _last_clock)


def new_id64() -> bytes:
    return os.urandom(8)


@dataclass
class Stroke:
    points: list[tuple[float, float, float]]  # x, y, pressure
    color: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)
    width: float = 1.299
    tool: int = TOOL_PEN
    id: bytes = field(default_factory=new_id64)
    clocks: tuple[bytes, bytes, bytes] | None = None
    mask: list[tuple[float, float]] | None = None  # per segment, only for erased strokes
    style: int = STYLE_PEN

    @property
    def highlighter(self) -> bool:
        return self.style == STYLE_HIGHLIGHTER

    @property
    def tape(self) -> bool:
        return self.style == STYLE_TAPE

    @property
    def revealed(self) -> bool:
        return bool(self.tool & F_REVEALED)

    def runs(self) -> list[list[tuple[float, float, float]]]:
        """Polylines still visible after pixel erasing.

        Mask pair (a, b) of segment i (points i -> i+1) is what the eraser removed: [0, b] from
        its start and [1 - a, 1] towards its end. (0, 0) is untouched, (1, 1) fully erased;
        Noteful keeps fully erased strokes in the stream.
        """
        pts = self.points
        if not self.mask or len(pts) < 2:
            return [pts] if pts else []

        def at(i: int, t: float) -> tuple[float, float, float]:
            (x0, y0, p0), (x1, y1, p1) = pts[i], pts[i + 1]
            return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, p0 + (p1 - p0) * t

        out: list[list[tuple[float, float, float]]] = []
        cur: list[tuple[float, float, float]] = []
        for i, (a, b) in enumerate(self.mask[: len(pts) - 1]):
            if a <= 0 and b <= 0:
                cur = cur or [pts[i]]
                cur.append(pts[i + 1])
                continue
            if a + b >= 1.0:
                if len(cur) > 1:
                    out.append(cur)
                cur = []
                continue
            if b > 0:
                if len(cur) > 1:
                    out.append(cur)
                cur = [at(i, b)]
            else:
                cur = cur or [pts[i]]
            cur.append(at(i, 1.0 - a))
            if a > 0:
                out.append(cur)
                cur = []
        if len(cur) > 1:
            out.append(cur)
        return out

    def bbox(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return min(xs), min(ys), max(xs), max(ys)


@dataclass
class Opaque:
    """A record we do not understand; kept verbatim."""

    raw: bytes


def _dims(tool: int) -> int:
    return 3 if tool & F_PRESSURE else 2


def _stroke_len(b: bytes, o: int) -> int | None:
    if o + 56 > len(b):
        return None
    tool = struct.unpack_from(">H", b, o + 10)[0]
    if tool > 7:
        return None
    n = struct.unpack_from(">I", b, o + 52)[0]
    d = _dims(tool)
    mask = 8 * n if tool & F_ERASED else 0
    return 56 + mask + (4 * d * n if n <= 4 else 8 * d + 2 * d * n)


def _resync(b: bytes, o: int) -> int:
    """Find the next plausible record start after an unknown record."""
    i = o + 2
    while True:
        i = b.find(b"\xf1", i)
        if i < 0 or i + 2 > len(b):
            return len(b)
        if b[i : i + 2] == COLOR:
            return i
        if b[i : i + 2] == STROKE and i + 14 <= len(b) and b[i + 12 : i + 14] == b"\x00\x02":
            return i
        i += 1


def decode(b: bytes) -> list[Stroke | Opaque]:
    out: list[Stroke | Opaque] = []
    color = (0.0, 0.0, 0.0, 1.0)
    style = STYLE_PEN
    o = 0
    while o < len(b):
        tag = b[o : o + 2]
        if tag == COLOR and o + 44 <= len(b):
            r, g, bl, a = struct.unpack_from(">4d", b, o + 2)
            color = (r, g, bl, a)
            style = struct.unpack_from(">H", b, o + 34)[0]
            out.append(Opaque(b[o : o + 44]))
            o += 44
            continue
        ln = _stroke_len(b, o) if tag == STROKE else None
        if ln is None or o + ln > len(b):
            nxt = _resync(b, o)
            out.append(Opaque(b[o:nxt]))
            o = nxt
            continue
        tool = struct.unpack_from(">H", b, o + 10)[0]
        clocks = (b[o + 12 : o + 20], b[o + 20 : o + 28], b[o + 28 : o + 36])
        width = struct.unpack_from(">d", b, o + 40)[0]
        n = struct.unpack_from(">I", b, o + 52)[0]
        d, q = _dims(tool), o + 56
        mask = None
        if tool & F_ERASED:
            v = struct.unpack_from(f">{2 * (n - 1)}f", b, q + 8) if n > 1 else ()
            mask = list(zip(v[::2], v[1::2]))
            q += 8 * n
        if n <= 4:
            pts = [struct.unpack_from(f">{d}f", b, q + 4 * d * i) for i in range(n)]
        else:
            lo = struct.unpack_from(f">{2 * d}f", b, q)
            pts = []
            for i in range(n):
                u = struct.unpack_from(f">{d}H", b, q + 8 * d + 2 * d * i)
                pts.append(tuple(lo[2 * k] + u[k] / 65535 * lo[2 * k + 1] for k in range(d)))
        if d == 2:
            pts = [(x, y, 1.0) for x, y in pts]
        out.append(Stroke(pts, color, width, tool, bytes(b[o + 2 : o + 10]), clocks, mask, style))
        o += ln
    return out


def strokes(b: bytes) -> list[Stroke]:
    return [s for s in decode(b) if isinstance(s, Stroke)]


def _q(v: float, lo: float, rng: float) -> int:
    if rng <= 0:
        return 0
    return max(0, min(65535, round((v - lo) / rng * 65535)))


def encode_stroke(s: Stroke) -> bytes:
    pts = s.points
    if len(pts) < 2:
        pts = list(pts) * 2
    clocks = s.clocks or (new_clock(), new_clock(), new_clock())
    out = bytearray(STROKE)
    out += s.id
    out += struct.pack(">H", s.tool)
    out += clocks[0] + clocks[1] + clocks[2]
    out += struct.pack(">IdII", 0, s.width, 0, len(pts))
    if s.tool & F_ERASED:
        mask = list(s.mask or []) + [(1.0, 1.0)] * (len(pts) - 1 - len(s.mask or []))
        out += struct.pack(">II", 0, len(pts) - 1)
        for a, b in mask[: len(pts) - 1]:
            out += struct.pack(">2f", a, b)
    d = _dims(s.tool)
    cols = [[p[k] for p in pts] for k in range(d)]
    if len(pts) <= 4:
        for p in pts:
            out += struct.pack(f">{d}f", *p[:d])
    else:
        lo = [(min(c), max(c) - min(c)) for c in cols]
        out += struct.pack(f">{2 * d}f", *(v for mr in lo for v in mr))
        for p in pts:
            out += struct.pack(f">{d}H", *(_q(p[k], *lo[k]) for k in range(d)))
    return bytes(out)


def encode_color(rgba: tuple[float, float, float, float], style: int = STYLE_PEN) -> bytes:
    return COLOR + struct.pack(">4dH6xH", *rgba, style, 0)


def encode(items: list[Stroke], state=((0.0, 0.0, 0.0, 1.0), STYLE_PEN)) -> bytes:
    """Encode strokes, inserting colour records only when colour or style change.

    state: the (colour, style) in effect before these strokes (when appending to a stream)."""
    out = bytearray()
    cur = (tuple(state[0]), state[1])
    for s in items:
        if (tuple(s.color), s.style) != cur:
            out += encode_color(s.color, s.style)
            cur = (tuple(s.color), s.style)
        out += encode_stroke(s)
    return bytes(out)


def end_state(b: bytes) -> tuple[tuple[float, float, float, float], int]:
    """(colour, style) in effect at the end of a stroke stream."""
    state = ((0.0, 0.0, 0.0, 1.0), STYLE_PEN)
    for it in decode(b):
        if isinstance(it, Opaque) and it.raw[:2] == COLOR:
            state = (struct.unpack_from(">4d", it.raw, 2), struct.unpack_from(">H", it.raw, 34)[0])
    return state
