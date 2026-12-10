"""Minimal NBT reader/writer (big-endian, gzip): just enough to re-template a level.dat.

No third-party NBT library is available on the build box, and the verify harness needs to
synthesise test worlds for MC versions the client-gametests can't reach (<1.21.5). Tags are
represented as plain Python values wrapped in Tag(kind, value) so a round-trip preserves the
exact tag kinds Minecraft expects (an int written as a long makes the save unreadable).
"""

import gzip
import struct
from dataclasses import dataclass
from typing import Any

END, BYTE, SHORT, INT, LONG, FLOAT, DOUBLE, BYTE_ARRAY, STRING, LIST, COMPOUND, INT_ARRAY, LONG_ARRAY = range(13)

_FMT = {BYTE: ">b", SHORT: ">h", INT: ">i", LONG: ">q", FLOAT: ">f", DOUBLE: ">d"}


@dataclass
class Tag:
    kind: int
    value: Any

    def __repr__(self):
        return f"Tag({self.kind}, {self.value!r})"


class _Reader:
    def __init__(self, data: bytes):
        self.d = data
        self.i = 0

    def take(self, n: int) -> bytes:
        chunk = self.d[self.i:self.i + n]
        if len(chunk) != n:
            raise EOFError("truncated NBT")
        self.i += n
        return chunk

    def num(self, kind: int):
        fmt = _FMT[kind]
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        length = struct.unpack(">H", self.take(2))[0]
        return self.take(length).decode("utf-8", errors="replace")

    def payload(self, kind: int):
        if kind in _FMT:
            return self.num(kind)
        if kind == STRING:
            return self.string()
        if kind == BYTE_ARRAY:
            return list(self.take(self.num(INT)))
        if kind == INT_ARRAY:
            return [self.num(INT) for _ in range(self.num(INT))]
        if kind == LONG_ARRAY:
            return [self.num(LONG) for _ in range(self.num(INT))]
        if kind == LIST:
            item_kind = self.num(BYTE)
            count = self.num(INT)
            # An empty list keeps its declared element kind so it round-trips unchanged.
            return (item_kind, [self.payload(item_kind) for _ in range(count)])
        if kind == COMPOUND:
            out = {}
            while True:
                child = self.num(BYTE)
                if child == END:
                    return out
                name = self.string()
                out[name] = Tag(child, self.payload(child))
        raise ValueError(f"unknown tag kind {kind}")


class _Writer:
    def __init__(self):
        self.parts = []

    def num(self, kind: int, v):
        self.parts.append(struct.pack(_FMT[kind], v))

    def string(self, s: str):
        raw = s.encode("utf-8")
        self.parts.append(struct.pack(">H", len(raw)))
        self.parts.append(raw)

    def payload(self, kind: int, v):
        if kind in _FMT:
            self.num(kind, v)
        elif kind == STRING:
            self.string(v)
        elif kind == BYTE_ARRAY:
            self.num(INT, len(v))
            self.parts.append(bytes(b & 0xFF for b in v))
        elif kind == INT_ARRAY:
            self.num(INT, len(v))
            for x in v:
                self.num(INT, x)
        elif kind == LONG_ARRAY:
            self.num(INT, len(v))
            for x in v:
                self.num(LONG, x)
        elif kind == LIST:
            item_kind, items = v
            self.num(BYTE, item_kind)
            self.num(INT, len(items))
            for x in items:
                self.payload(item_kind, x)
        elif kind == COMPOUND:
            for name, tag in v.items():
                self.num(BYTE, tag.kind)
                self.string(name)
                self.payload(tag.kind, tag.value)
            self.num(BYTE, END)
        else:
            raise ValueError(f"unknown tag kind {kind}")

    def out(self) -> bytes:
        return b"".join(self.parts)


def load(path) -> tuple[str, Tag]:
    """Reads a gzipped NBT file, returning (root_name, root_tag)."""
    with gzip.open(path, "rb") as fh:
        r = _Reader(fh.read())
    kind = r.num(BYTE)
    if kind != COMPOUND:
        raise ValueError("NBT root is not a compound")
    name = r.string()
    return name, Tag(COMPOUND, r.payload(COMPOUND))


def dump(path, root_name: str, root: Tag) -> None:
    """Writes a gzipped NBT file."""
    w = _Writer()
    w.num(BYTE, root.kind)
    w.string(root_name)
    w.payload(root.kind, root.value)
    with gzip.open(path, "wb") as fh:
        fh.write(w.out())
