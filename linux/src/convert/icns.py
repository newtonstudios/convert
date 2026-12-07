"""The ICNS container: a Mac icon, written by Convert itself.

ImageMagick reads ICNS but can't write it, and the format is simple enough not
to need a tool: the letters ``icns``, the file's length, then one entry per
slot -- a four-letter type, the entry's length (its own eight bytes included)
and a PNG. Every number is a big-endian uint32.

The slots and their order are ``Icon.swift``'s, which Finder, ImageIO and
``iconutil`` read. The last four are the "@2x" versions (a 16-point icon on a
Retina screen is 32 pixels), so most sizes sit in two slots and the same PNG is
written in both.
"""

from __future__ import annotations

import struct

# (type, pixel size), in the order they are written.
SLOTS = [
    ("icp4", 16), ("icp5", 32), ("ic07", 128), ("ic08", 256), ("ic09", 512), ("ic10", 1024),
    ("ic11", 32), ("ic12", 64), ("ic13", 256), ("ic14", 512),
]


def pack(pngs):
    """The ICNS file for these PNGs, given as ``{pixel size: PNG bytes}``.

    A slot whose size isn't given is left out: a small picture makes a file
    with only the small slots, rather than one blown up to fill the big ones.
    """
    entries = b""
    for kind, size in SLOTS:
        png = pngs.get(size)
        if png is None:
            continue
        entries += kind.encode("ascii") + struct.pack(">I", 8 + len(png)) + png
    return b"icns" + struct.pack(">I", 8 + len(entries)) + entries
