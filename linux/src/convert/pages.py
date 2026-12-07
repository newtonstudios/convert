"""Pages documents (.pages): their text, read straight from the file.

Mirrors ``Sources/Convert/Pages.swift``. Pages isn't needed, and isn't on
Linux anyway.

A .pages file is a zip archive. The document is in its ``Index/*.iwa`` files,
a format Apple hasn't published: Snappy-compressed chunks holding a list of
Protocol Buffers messages. Convert reads only what it needs from it, the text
and which paragraphs are headings, and steps over everything else. So what
comes out is text only: no pictures, tables, fonts or page layout.

The paragraphs become a small HTML page of Convert's own (``to_html``), which
the document conversions take from there like any other HTML file.
"""

from __future__ import annotations

import collections
import html
import re
import zipfile
import zlib

from . import markdown
from .errors import ConvertError

# ``level`` is 0 for body text, 1 for a title or top heading, 2 and 3 for the
# headings below it.
Paragraph = collections.namedtuple("Paragraph", "text level")

UNREADABLE = "Couldn't read this Pages document"
TOO_BIG = "This Pages document is too big to convert"

# No real document's text and styles come near this; a file that claims more
# is refused.
MAXIMUM_UNPACKED = 256 << 20


# ── Reading ──────────────────────────────────────────────────────────────


def paragraphs(path):
    """The document's paragraphs: the body first, then text boxes and footnotes."""
    found = paragraphs_in_index(index(path))
    if not any(p.text for p in found):
        raise ConvertError("This Pages document has no text Convert can read")
    return found


def index(path):
    """Every ``.iwa`` file of the document, unpacked and joined.

    An .iwa file is a row of chunks, so several of them in a row still are.
    """
    packed = _read_index_files(path)
    if not packed:
        raise ConvertError("Convert can't read this Pages document. It may be from Pages ’09 "
                           "or earlier: open it in Pages and save it again, or export it from there")
    # Chunks start with a zero byte. A document with a password is encrypted
    # and doesn't.
    if packed[0] != 0:
        raise ConvertError("This Pages document is protected with a password")
    return unpack(packed, MAXIMUM_UNPACKED)


def _read_index_files(path):
    """The ``Index/*.iwa`` entries, subfolders included, in the archive's order."""
    try:
        with zipfile.ZipFile(path) as archive:
            wanted = [info for info in archive.infolist()
                      if info.filename.startswith("Index/") and info.filename.endswith(".iwa")
                      and not info.is_dir()]
            # What each entry says it unpacks to is checked before anything
            # is unpacked; zipfile stops at that size, so it can't lie past it.
            if sum(info.file_size for info in wanted) > MAXIMUM_UNPACKED:
                raise ConvertError(TOO_BIG)
            return b"".join(archive.read(info) for info in wanted)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, RuntimeError,
            NotImplementedError, ValueError, zlib.error):
        # Not a zip archive, a damaged one, or an entry this zipfile can't unpack.
        raise ConvertError(UNREADABLE)


def paragraphs_in_index(data):
    """Finds the text in the unpacked index.

    The messages that hold text ("storages"), and the paragraph styles that
    say which of their paragraphs are headings.
    """
    storages = []   # (kind, text, [(start, style id)])
    styles = {}     # style id -> (name, parent id or None)
    for id, type, message in messages(data):
        if type in (2001, 2005):  # TSWP.StorageArchive
            kind = 0
            parts = []
            runs = []
            for number, value in fields(message):
                if number == 1 and isinstance(value, int):
                    kind = value
                elif number == 3 and not isinstance(value, int):
                    parts.append(bytes(value).decode("utf-8", errors="replace"))
                elif number == 5 and not isinstance(value, int):
                    # Paragraph styles: from which character each one applies.
                    for number, entry in fields(value):
                        if number != 1 or isinstance(entry, int):
                            continue
                        start = 0
                        style = 0
                        for number, item in fields(entry):
                            if number == 1 and isinstance(item, int):
                                start = item
                            if number == 2 and not isinstance(item, int):
                                style = first_number(item, 1) or 0
                        runs.append((start, style))
            storages.append((kind, "".join(parts), runs))
        elif type == 2022:  # TSWP.ParagraphStyleArchive: field 1 is its name, identifier and parent.
            base = first_bytes(message, 1)
            if base is None:
                continue
            identifier = first_bytes(base, 2)
            name = first_bytes(base, 1)
            parent = first_bytes(base, 3)
            # The identifier is the same in every language; the name is what
            # the user sees.
            label = identifier if identifier is not None else name
            styles[id] = (bytes(label).decode("utf-8", errors="replace") if label is not None else "",
                          first_number(parent, 1) if parent is not None else None)

    def level_of_style(style):
        # A style changed by hand ("Heading, but blue") has no name of its
        # own: its parent's counts.
        for _ in range(8):
            if style is None or style not in styles:
                return 0
            name, parent = styles[style]
            if name:
                return heading_level(name)
            style = parent
        return 0

    # Kinds: 0 body, 1 header or footer, 2 footnote, 3 text box, 4 note,
    # 5 table cell. A header or footer would repeat on every page, and tables
    # aren't carried over.
    found = []
    for wanted in (0, 3, 2):
        for kind, text, runs in storages:
            if kind == wanted:
                found += split(text, [(start, level_of_style(style)) for start, style in runs])
    return found


_HEADING = re.compile(r"Heading ([0-9]+)\Z")


def heading_level(style):
    """"Title", "Heading 1", "Heading 2" ... at the end of a style's identifier (or as its name)."""
    name = style.split("paragraphstyle-")[-1]
    if name in ("Title", "Heading"):
        return 1
    match = _HEADING.match(name)
    if not match or int(match.group(1)) < 1:
        return 0
    return min(int(match.group(1)), 3)


# Paragraph, section, page and column breaks; a line break inside a
# paragraph; and where a picture, table or footnote mark sits.
_BREAKS = {0x0A, 0x0D, 0x2029, 0x04, 0x05, 0x0C}
_LINE_BREAKS = {0x0B, 0x2028}
_DROPPED = {0xFFFC, 0x0E, 0xFEFF}
# What Foundation's .whitespaces trims: tab and the Unicode space separators.
_SPACES = "\t                　"


def split(text, styles):
    """Cuts a storage's text into paragraphs.

    ``styles`` says from which character (counted the way Pages does, in
    UTF-16) each heading level applies: ``[(start, level)]``.
    """
    encoded = text.encode("utf-16-le", errors="surrogatepass")
    units = [encoded[i] | encoded[i + 1] << 8 for i in range(0, len(encoded), 2)]
    found = []
    current = []
    start = 0

    def end(position):
        nonlocal current, start
        level = 0
        for run_start, run_level in styles:
            if run_start <= start:
                level = run_level
        line = b"".join(u.to_bytes(2, "little") for u in current)
        line = line.decode("utf-16-le", errors="replace").strip(_SPACES)
        found.append(Paragraph(line, level if line else 0))
        current = []
        start = position + 1

    for i, unit in enumerate(units):
        if unit in _BREAKS:
            end(i)
        elif unit in _LINE_BREAKS:
            current.append(0x20)
        elif unit not in _DROPPED:
            current.append(unit)
    if current:
        end(len(units))

    # Not more than one empty paragraph in a row, and none at either end.
    tidy = []
    for p in found:
        if not (not p.text and (not tidy or not tidy[-1].text)):
            tidy.append(p)
    if tidy and not tidy[-1].text:
        tidy.pop()
    return tidy


# ── Writing ──────────────────────────────────────────────────────────────


def to_html(paragraphs, title="", paper_a4=True):
    """The paragraphs as a page of Convert's own: headings as h1-h3, the rest as p.

    Self-contained and escaped, so every conversion that takes an HTML file
    takes this one, and nothing in it can load anything.
    """
    lines = []
    for p in paragraphs:
        if p.level:
            lines.append("<h%d>%s</h%d>" % (p.level, html.escape(p.text, quote=False), p.level))
        elif p.text:
            lines.append("<p>%s</p>" % html.escape(p.text, quote=False))
        else:
            # An empty <p> has no height in a browser; this one keeps the gap.
            lines.append("<p><br></p>")
    return markdown.page("\n".join(lines), title, paper_a4)


def to_text(paragraphs):
    """The paragraphs as plain text, one per line."""
    return "\n".join(p.text for p in paragraphs) + "\n"


# ── The .iwa format ──────────────────────────────────────────────────────


def unpack(packed, limit=None):
    """Unpacks an .iwa file: chunks of a zero byte, a three-byte length and
    that many bytes of Snappy-compressed data."""
    limit = MAXIMUM_UNPACKED if limit is None else limit
    packed = memoryview(packed)
    out = bytearray()
    i = 0
    while i < len(packed):
        if packed[i] != 0 or i + 4 > len(packed):
            raise ConvertError(UNREADABLE)
        length = packed[i + 1] | packed[i + 2] << 8 | packed[i + 3] << 16
        i += 4
        if i + length > len(packed):
            raise ConvertError(UNREADABLE)
        _unsnappy(packed, i, i + length, out, limit)
        i += length
    return bytes(out)


def _unsnappy(b, i, end, out, limit):
    """Snappy: the unpacked length, then pieces that are either new bytes or
    "the same as that many bytes, this far back"."""

    def little(i, n):
        if i + n > end:
            raise ConvertError(UNREADABLE)
        return int.from_bytes(b[i:i + n], "little"), i + n

    start = len(out)
    expected, i = varint(b, i, end)
    if expected > limit - start:
        raise ConvertError(TOO_BIG)
    while i < end:
        tag = b[i]
        i += 1
        length = tag >> 2
        if tag & 3 == 0:
            if length >= 60:
                length, i = little(i, length - 59)
            length += 1
            if i + length > end or len(out) - start + length > expected:
                raise ConvertError(UNREADABLE)
            out += b[i:i + length]
            i += length
            continue
        if tag & 3 == 1:
            length = (tag >> 2 & 7) + 4
            low, i = little(i, 1)
            offset = (tag >> 5) << 8 | low
        elif tag & 3 == 2:
            length += 1
            offset, i = little(i, 2)
        else:
            length += 1
            offset, i = little(i, 4)
        if offset <= 0 or offset > len(out) - start or len(out) - start + length > expected:
            raise ConvertError(UNREADABLE)
        if offset >= length:
            out += out[len(out) - offset:len(out) - offset + length]
        else:
            # The copy runs into the bytes it is writing: that's how runs are
            # stored, so the stretch repeats.
            stretch = out[len(out) - offset:]
            out += (stretch * (length // offset + 1))[:length]
    if len(out) - start != expected:
        raise ConvertError(UNREADABLE)


def varint(b, i, end):
    """A Protocol Buffers varint at ``i``; returns it and where the next thing starts."""
    value = 0
    shift = 0
    while True:
        if i >= end or shift >= 64:
            raise ConvertError(UNREADABLE)
        byte = b[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
        shift += 7


def messages(data):
    """Every message in the index, as ``(object id, type, message)``.

    The index is a row of objects: a length, a header that lists the
    object's messages (type and length each), then those messages.
    """
    data = memoryview(data)
    i = 0
    while i < len(data):
        header_length, i = varint(data, i, len(data))
        if i + header_length > len(data):
            raise ConvertError(UNREADABLE)
        header = data[i:i + header_length]
        i += header_length
        id = 0
        listed = []
        for number, value in fields(header):
            if number == 1 and isinstance(value, int):
                id = value
            if number == 2 and not isinstance(value, int):
                listed.append((first_number(value, 1) or 0, first_number(value, 3) or 0))
        for type, length in listed:
            if i + length > len(data):
                raise ConvertError(UNREADABLE)
            yield id, type, data[i:i + length]
            i += length


def fields(message):
    """Each field of a Protocol Buffers message: its number, and an int or the bytes."""
    end = len(message)
    i = 0
    while i < end:
        key, i = varint(message, i, end)
        wire = key & 7
        if wire == 0:
            value, i = varint(message, i, end)
            yield key >> 3, value
        elif wire == 1:
            i += 8
        elif wire == 5:
            i += 4
        elif wire == 2:
            length, i = varint(message, i, end)
            if i + length > end:
                raise ConvertError(UNREADABLE)
            yield key >> 3, message[i:i + length]
            i += length
        else:
            raise ConvertError(UNREADABLE)
        if i > end:
            raise ConvertError(UNREADABLE)


def first_number(message, wanted):
    found = None
    for number, value in fields(message):
        if number == wanted and found is None and isinstance(value, int):
            found = value
    return found


def first_bytes(message, wanted):
    found = None
    for number, value in fields(message):
        if number == wanted and found is None and not isinstance(value, int):
            found = value
    return found
