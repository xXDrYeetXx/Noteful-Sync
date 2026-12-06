"""The .noteful container.

Layout::

    AABBCCDE                        magic
    object bytes ...                each object is either a TLV record or a raw file (pdf/jpg/png)
    footer TLV record               the object index
    AABBCCDE u64 footer_offset u32 footer_length

Footer fields:
  1 f32        package format version (1.2)
  2 [str]      document ids
  3 [str]      file object ids (pdf / images)
  4 [str]      record object ids (ink layers ...)
  10 [str]     object names in storage order; ``n:<doc>`` notebook info, ``d:<doc>`` document
  11 [i64]     offsets
  12 [i64]     lengths
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

from .tlv import Field, Record, parse_record, serialize_record

MAGIC = bytes.fromhex("AABBCCDE")


@dataclass
class Container:
    footer: Record
    # name -> raw bytes, in storage order
    objects: dict[str, bytes] = field(default_factory=dict)
    index_order: list[str] = field(default_factory=list)

    @classmethod
    def read(cls, path: str | Path) -> Container:
        return cls.parse(Path(path).read_bytes())

    @classmethod
    def parse(cls, d: bytes) -> Container:
        if d[:4] != MAGIC or d[-16:-12] != MAGIC:
            raise ValueError("not a .noteful file")
        off, ln = struct.unpack(">QI", d[-12:])
        footer = parse_record(d[off : off + ln])
        names, offs, lens = footer.get(10), footer.get(11), footer.get(12)
        # Objects are stored by offset; the index lists them in its own order.
        stored = sorted(zip(offs, names, lens))
        objects = {n: d[o : o + l] for o, n, l in stored}
        return cls(footer=footer, objects=objects, index_order=list(names))

    # -- identity -----------------------------------------------------------
    @property
    def doc_id(self) -> str:
        return self.footer.get(2)[0]

    def record(self, name: str) -> Record:
        return parse_record(self.objects[name])

    @property
    def info(self) -> Record:
        return self.record("n:" + self.doc_id)

    @property
    def document(self) -> Record:
        return self.record("d:" + self.doc_id)

    def file_ids(self) -> list[str]:
        return list(self.footer.get(3) or [])

    def record_ids(self) -> list[str]:
        return list(self.footer.get(4) or [])

    # -- writing ------------------------------------------------------------
    def put_record(self, name: str, rec: Record) -> None:
        self.objects[name] = serialize_record(rec)

    def add_object(self, name: str, data: bytes, kind: str) -> None:
        """kind: 'file' (raw pdf/image) or 'record' (TLV)."""
        if name in self.objects:
            raise ValueError(f"object {name} exists")
        self.objects[name] = data
        self.index_order.append(name)
        key = 3 if kind == "file" else 4
        f = self.footer.field(key)
        if f is None:  # notebooks without ink / files have no such index yet
            f = Field(key, 0x04, 0x05, [])
            self.footer.fields.append(f)
        f.value = sorted(f.value + [name])

    def serialize(self) -> bytes:
        out = bytearray(MAGIC)
        where: dict[str, tuple[int, int]] = {}
        for name, data in self.objects.items():
            where[name] = (len(out), len(data))
            out += data
        names = [n for n in self.index_order if n in where]
        names += [n for n in where if n not in names]
        self.index_order = names
        self.footer.set(10, names)
        self.footer.set(11, [where[n][0] for n in names])
        self.footer.set(12, [where[n][1] for n in names])
        foot = serialize_record(self.footer)
        foot_off = len(out)
        out += foot
        out += MAGIC + struct.pack(">QI", foot_off, len(foot))
        return bytes(out)

    def write(self, path: str | Path) -> None:
        Path(path).write_bytes(self.serialize())


__all__ = ["Container", "Field", "Record"]
