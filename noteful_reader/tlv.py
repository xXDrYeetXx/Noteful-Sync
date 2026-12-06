"""Noteful's tagged binary record format.

Every field is ``[u16 key][u8 flags][u8 type][value]`` (big endian).

flags:
  0x04  value is an array: ``u32 count`` followed by ``count`` values of ``type``
  0x08  value is followed by an 8 byte CRDT clock (last-writer-wins register)

types:
  0x01 u8   0x02 i64  0x03 f32  0x04 f64  0x05 utf8 string (u32 len)
  0x06 raw bytes (u32 len)  0x07 nested record (u32 len)
  0x11 u16  0x12 u32  0x13 u64  0x21 two f64 (CGSize / CGPoint)

Parsing keeps enough information to serialise every record back byte for byte.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

FIXED = {
    0x01: ">B",
    0x02: ">q",
    0x03: ">f",
    0x04: ">d",
    0x11: ">H",
    0x12: ">I",
    0x13: ">Q",
    0x14: ">I",  # observed 32-bit shape enumerations (Noteful Sync addition)
    0x20: ">d",
    0x21: ">dd",
}
STRING, BYTES, RECORD = 0x05, 0x06, 0x07
F_ARRAY, F_CLOCK = 0x04, 0x08


class FormatError(ValueError):
    pass


@dataclass
class Field:
    key: int
    flags: int
    type: int
    value: Any  # scalar | tuple | str | bytes | Record | list of those
    clock: bytes | None = None

    @property
    def is_array(self) -> bool:
        return bool(self.flags & F_ARRAY)


@dataclass
class Record:
    fields: list[Field] = field(default_factory=list)
    # Bytes after the last parseable field (kept so unknown data round-trips).
    tail: bytes = b""

    def get(self, key: int, default: Any = None) -> Any:
        for f in self.fields:
            if f.key == key:
                return f.value
        return default

    def field(self, key: int) -> Field | None:
        for f in self.fields:
            if f.key == key:
                return f
        return None

    def set(self, key: int, value: Any) -> None:
        f = self.field(key)
        if f is None:
            raise KeyError(key)
        f.value = value


def _scalar(d: bytes, o: int, typ: int) -> tuple[Any, int]:
    if typ in FIXED:
        fmt = FIXED[typ]
        size = struct.calcsize(fmt)
        if o + size > len(d):
            raise FormatError("truncated scalar")
        v = struct.unpack_from(fmt, d, o)
        return (v[0] if len(v) == 1 else v), o + size
    if typ in (STRING, BYTES, RECORD):
        (n,) = struct.unpack_from(">I", d, o)
        o += 4
        if o + n > len(d):
            raise FormatError("length past end")
        raw = d[o : o + n]
        if typ == STRING:
            return raw.decode("utf-8"), o + n
        if typ == BYTES:
            return bytes(raw), o + n
        return parse_record(raw), o + n
    raise FormatError(f"unknown type 0x{typ:x}")


def parse_record(d: bytes) -> Record:
    rec = Record()
    o = 0
    while o < len(d):
        start = o
        try:
            if len(d) - o < 4:
                raise FormatError("short header")
            key, flags, typ = struct.unpack_from(">HBB", d, o)
            o += 4
            if flags & ~(F_ARRAY | F_CLOCK):
                raise FormatError(f"unknown flags 0x{flags:x}")
            if flags & F_ARRAY:
                (n,) = struct.unpack_from(">I", d, o)
                o += 4
                if n > len(d):
                    raise FormatError("absurd array count")
                vals = []
                for _ in range(n):
                    v, o = _scalar(d, o, typ)
                    vals.append(v)
                value: Any = vals
            else:
                value, o = _scalar(d, o, typ)
            clock = None
            if flags & F_CLOCK:
                if o + 8 > len(d):
                    raise FormatError("truncated clock")
                clock = bytes(d[o : o + 8])
                o += 8
        except (FormatError, struct.error, UnicodeDecodeError):
            rec.tail = bytes(d[start:])
            return rec
        rec.fields.append(Field(key, flags, typ, value, clock))
    return rec


def _enc_scalar(typ: int, v: Any) -> bytes:
    if typ in FIXED:
        return struct.pack(FIXED[typ], *(v if isinstance(v, tuple) else (v,)))
    if typ == STRING:
        b = v.encode("utf-8")
    elif typ == BYTES:
        b = bytes(v)
    elif typ == RECORD:
        b = serialize_record(v)
    else:
        raise FormatError(f"unknown type 0x{typ:x}")
    return struct.pack(">I", len(b)) + b


def serialize_field(f: Field) -> bytes:
    out = [struct.pack(">HBB", f.key, f.flags, f.type)]
    if f.flags & F_ARRAY:
        out.append(struct.pack(">I", len(f.value)))
        out.extend(_enc_scalar(f.type, v) for v in f.value)
    else:
        out.append(_enc_scalar(f.type, f.value))
    if f.flags & F_CLOCK:
        out.append(f.clock or bytes(8))
    return b"".join(out)


def serialize_record(rec: Record) -> bytes:
    return b"".join(serialize_field(f) for f in rec.fields) + rec.tail


def to_plain(v: Any, depth: int = 0, max_list: int = 20) -> Any:
    """JSON friendly view for debugging/inspection tools."""
    if isinstance(v, Record):
        out: dict[str, Any] = {}
        for f in v.fields:
            out[str(f.key)] = to_plain(f.value, depth + 1, max_list)
        if v.tail:
            out["_tail_bytes"] = len(v.tail)
        return out
    if isinstance(v, list):
        items = [to_plain(x, depth + 1, max_list) for x in v[:max_list]]
        if len(v) > max_list:
            items.append(f"... {len(v) - max_list} more")
        return items
    if isinstance(v, bytes):
        return f"<{len(v)} bytes>"
    return v
