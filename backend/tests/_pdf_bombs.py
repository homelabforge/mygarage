"""Tiny PDFs that take PyMuPDF a long time, for the PDF worker's tests.

A form XObject that draws another form ``fan`` times, ``depth`` deep, makes
``fan ** depth`` draws out of a couple of kilobytes: every reader (text, words,
image info, render) walks all of them. A Type3 font can hide the same walk
inside a glyph, where MuPDF runs it outside the page's own drawing.
"""

from __future__ import annotations


def _pdf(objects: list[bytes]) -> bytes:
    out = bytearray(b"%PDF-1.7\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def _stream(entries: bytes, data: bytes) -> bytes:
    return b"<< " + entries + b" /Length %d >>\nstream\n" % len(data) + data + b"\nendstream"


def _forms(first: int, depth: int, fan: int, bbox: bytes) -> list[bytes]:
    """Form 0 fills a 1-unit square; form k draws form k-1 ``fan`` times.
    Object numbers start at ``first``."""
    forms: list[bytes] = []
    for level in range(depth + 1):
        if level == 0:
            data, resources = b"0 0 1 1 re f\n", b""
        else:
            data = b"/F%d Do\n" % (level - 1) * fan
            resources = b"/Resources << /XObject << /F%d %d 0 R >> >>" % (
                level - 1,
                first + level - 1,
            )
        forms.append(
            _stream(b"/Type /XObject /Subtype /Form /BBox " + bbox + b" " + resources, data)
        )
    return forms


def nested_forms_pdf(depth: int, fan: int = 10) -> bytes:
    """One page that draws ``fan ** depth`` squares through nested forms."""
    first = 5
    page = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /XObject << /F%d %d 0 R >> >> >>" % (depth, first + depth)
    )
    return _pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            page,
            _stream(b"", b"/F%d Do\n" % depth),
            *_forms(first, depth, fan, b"[0 0 612 792]"),
        ]
    )


def type3_glyph_pdf(depth: int, fan: int = 10) -> bytes:
    """One page showing one character of a Type3 font whose glyph draws
    ``fan ** depth`` squares through nested forms."""
    first = 7
    font = (
        b"<< /Type /Font /Subtype /Type3 /FontBBox [0 0 1000 1000] "
        b"/FontMatrix [0.001 0 0 0.001 0 0] /CharProcs << /A 6 0 R >> "
        b"/Encoding << /Type /Encoding /Differences [65 /A] >> "
        b"/FirstChar 65 /LastChar 65 /Widths [1000] "
        b"/Resources << /XObject << /F%d %d 0 R >> >> >>" % (depth, first + depth)
    )
    return _pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /T 5 0 R >> >> >>",
            _stream(b"", b"BT /T 12 Tf 10 10 Td (A) Tj ET\n"),
            font,
            _stream(b"", b"1000 0 0 0 1000 1000 d1\n/F%d Do\n" % depth),
            *_forms(first, depth, fan, b"[0 0 1000 1000]"),
        ]
    )
