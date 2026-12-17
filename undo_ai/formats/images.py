"""Image explainer (OZ-015): dimensions and format come from the file header only.

    image changed: 800x600 -> 1024x768 (PNG, 120.0 KB -> 98.2 KB)

No pixel data is decoded, so this is cheap and safe on hostile files. When a
header cannot be read the generic binary summary is produced.
"""
from __future__ import annotations

import struct
from typing import Optional, Tuple

from ..explain import Explanation, human_size, register_format

Info = Tuple[str, int, int]       # (format name, width, height)

_SOF = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
MAX_JPEG_SCAN = 1 << 20           # OZ-015: marker walk is bounded


# OZ-015
def _png(d: bytes) -> Optional[Info]:
    if len(d) >= 24 and d[:8] == b"\x89PNG\r\n\x1a\n" and d[12:16] == b"IHDR":
        w, h = struct.unpack(">II", d[16:24])
        return "PNG", w, h
    return None


# OZ-015
def _jpeg(d: bytes) -> Optional[Info]:
    if d[:2] != b"\xff\xd8":
        return None
    i, n = 2, min(len(d), MAX_JPEG_SCAN)
    while i + 4 <= n:
        if d[i] != 0xFF:
            i += 1
            continue
        m = d[i + 1]
        if m == 0xFF:                       # fill byte
            i += 1
            continue
        if m == 0x00 or m == 0x01 or 0xD0 <= m <= 0xD8:     # no length field
            i += 2
            continue
        if m in (0xD9, 0xDA):               # EOI / start of scan: no frame header seen
            return None
        seg = struct.unpack(">H", d[i + 2:i + 4])[0]
        if m in _SOF:
            if i + 9 > len(d):
                return None
            h, w = struct.unpack(">HH", d[i + 5:i + 9])
            return "JPEG", w, h
        i += 2 + max(seg, 2)
    return None


# OZ-015
def _gif(d: bytes) -> Optional[Info]:
    if len(d) >= 10 and d[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", d[6:10])
        return "GIF", w, h
    return None


# OZ-015
def _webp(d: bytes) -> Optional[Info]:
    if len(d) < 25 or d[:4] != b"RIFF" or d[8:12] != b"WEBP":
        return None
    kind = d[12:16]
    if kind == b"VP8 " and len(d) >= 30 and d[23:26] == b"\x9d\x01\x2a":
        w, h = struct.unpack("<HH", d[26:30])
        return "WebP", w & 0x3FFF, h & 0x3FFF
    if kind == b"VP8L" and d[20] == 0x2F:
        bits = struct.unpack("<I", d[21:25])[0]
        return "WebP", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if kind == b"VP8X" and len(d) >= 30:
        w = int.from_bytes(d[24:27], "little") + 1
        h = int.from_bytes(d[27:30], "little") + 1
        return "WebP", w, h
    return None


# OZ-015
def _bmp(d: bytes) -> Optional[Info]:
    if len(d) < 22 or d[:2] != b"BM":
        return None
    hdr = struct.unpack("<I", d[14:18])[0]
    if hdr == 12:
        w, h = struct.unpack("<HH", d[18:22])
        return "BMP", w, h
    if hdr >= 40 and len(d) >= 26:
        w, h = struct.unpack("<ii", d[18:26])
        return "BMP", abs(w), abs(h)
    return None


# OZ-015
def read_dimensions(data: bytes) -> Optional[Info]:
    for fn in (_png, _jpeg, _gif, _webp, _bmp):
        try:
            r = fn(data)
        except (struct.error, IndexError):
            r = None
        if r and r[1] > 0 and r[2] > 0:
            return r
    return None


def _dim(i: Info) -> str:
    return "%dx%d" % (i[1], i[2])


# OZ-015
def explain_image(path: str, old: Optional[bytes], new: Optional[bytes]) -> Optional[Explanation]:
    io_ = read_dimensions(old) if old is not None else None
    in_ = read_dimensions(new) if new is not None else None
    osz = len(old) if old is not None else 0
    nsz = len(new) if new is not None else 0
    if (old is not None and io_ is None) or (new is not None and in_ is None):
        # unreadable header: generic binary summary
        if old is None:
            s = "binary file added (%s)" % human_size(nsz)
        elif new is None:
            s = "binary file deleted (%s)" % human_size(osz)
        else:
            s = "binary file changed (%s -> %s)" % (human_size(osz), human_size(nsz))
        return Explanation("binary", s)
    if io_ is None and in_ is not None:
        return Explanation("image", "image added: %s (%s, %s)" % (_dim(in_), in_[0], human_size(nsz)),
                           ["size: %s" % _dim(in_)])
    if in_ is None and io_ is not None:
        return Explanation("image", "image deleted: %s (%s, %s)" % (_dim(io_), io_[0], human_size(osz)),
                           ["size: %s" % _dim(io_)])
    if io_ is None or in_ is None:
        return None
    fmt = io_[0] if io_[0] == in_[0] else "%s -> %s" % (io_[0], in_[0])
    sizes = "%s -> %s" % (human_size(osz), human_size(nsz))
    if (io_[1], io_[2]) == (in_[1], in_[2]):
        summary = "image changed: %s, pixels changed (same size) (%s, %s)" % (_dim(in_), fmt, sizes)
        lines = ["dimensions: %s (unchanged)" % _dim(in_), "file size: %s" % sizes]
    else:
        summary = "image changed: %s -> %s (%s, %s)" % (_dim(io_), _dim(in_), fmt, sizes)
        lines = ["dimensions: %s -> %s" % (_dim(io_), _dim(in_)), "file size: %s" % sizes]
    return Explanation("image", summary, lines)


# OZ-015
register_format([".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"], "image", explain_image)
