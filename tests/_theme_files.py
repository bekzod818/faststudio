"""Small branding files for theme tests (ADR-0026): just their leading signatures."""

from __future__ import annotations

import struct
from pathlib import Path

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 24
GIF = b"GIF89a" + b"\x00" * 32
ICO = b"\x00\x00\x01\x00\x01\x00" + b"\x00" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>'

#: WOFF2 known-table indexes (WOFF2 spec, section 5.1).
GLYF, LOCA, HMTX, NAME, FVAR = 10, 11, 3, 5, 47


def base128(value: int) -> bytes:
    """Encode `value` as a WOFF2 UIntBase128."""
    groups = [value & 0x7F]
    value >>= 7
    while value:
        groups.append(0x80 | (value & 0x7F))
        value >>= 7
    return bytes(reversed(groups))


def entry(index: int | bytes, length: int = 10, *, version: int = 0) -> bytes:
    """One table directory entry: a known index or an arbitrary 4-byte tag."""
    transformed = (version != 3) if index in {GLYF, LOCA} else version != 0
    if isinstance(index, bytes):
        head = bytes([63 | (version << 6)]) + index
    else:
        head = bytes([index | (version << 6)])
    return head + base128(length) + (base128(length // 2) if transformed else b"")


def woff2(*entries: bytes, tables: int | None = None) -> bytes:
    """A WOFF2 header, then the table directory (no font data is needed)."""
    count = len(entries) if tables is None else tables
    header = b"wOF2" + b"\x00\x01\x00\x00" + struct.pack(">IHH", 0, count, 0) + b"\x00" * 32
    return header + b"".join(entries) + b"\x00" * 16


STATIC_FONT = woff2(entry(GLYF), entry(LOCA), entry(NAME), entry(HMTX, version=1))
VARIABLE_FONT = woff2(entry(GLYF, version=3), entry(LOCA, version=3), entry(FVAR))
TAGGED_VARIABLE_FONT = woff2(entry(NAME), entry(b"fvar"))


def write(directory: Path, name: str, data: bytes) -> Path:
    """Write `data` to `directory / name` and return the path."""
    path = directory / name
    path.write_bytes(data)
    return path
