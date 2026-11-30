"""Turn an uploaded document into the few JPEG images a vision model reads (#211).

A PDF is rasterised page by page with PyMuPDF; an image (JPEG, PNG, WebP,
HEIC/HEIF through pillow-heif) is opened with Pillow, its EXIF orientation
applied, and re-encoded. Everything is bounded: at most ``max_pages`` pages,
the longest side at most ``max_side`` pixels, and the JPEG quality lowered
until the batch fits ``max_total_bytes``, so a 20 MB scan costs the endpoint
a couple of megabytes at most. Pure CPU, synchronous; callers run it in a
thread.
"""

from __future__ import annotations

import io
import logging
import math

from PIL import Image, ImageOps

try:
    from pillow_heif.as_plugin import register_heif_opener

    register_heif_opener()
except ImportError:  # pragma: no cover - the dependency is pinned
    pass

logger = logging.getLogger(__name__)

JPEG = "image/jpeg"
#: Rasterisation scale for PDF pages: 72 dpi × 2 = 144 dpi, enough to read
#: the small print of a certificate without producing a poster.
_PDF_ZOOM = 2.0
#: The text layer a PDF needs before it counts as text (not a scan).
MIN_TEXT_CHARS = 100
#: The most pixels an uploaded photo may decode to for OCR. A 48 MP iPhone
#: HEIF Max or a 50 MP Android shot fits; HEIC can't decode smaller, so the
#: budget has to cover them whole.
MAX_OCR_PIXELS = 50_000_000


def is_pdf(filename: str | None, content_type: str | None) -> bool:
    name = (filename or "").lower()
    return name.endswith(".pdf") or (content_type or "").lower() == "application/pdf"


def has_text_layer(pdf_bytes: bytes, *, min_chars: int = MIN_TEXT_CHARS) -> bool:
    """Whether the PDF carries a usable text layer (it is not a scan)."""
    try:
        import pymupdf

        total = 0
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            for page in doc:
                text = page.get_text()
                # Plain get_text() is always a str; its stub says str | list | dict.
                if isinstance(text, str):
                    total += len(text.strip())
                if total >= min_chars:
                    return True
        return False
    except Exception as exc:  # noqa: BLE001 - an unreadable file is "no text"
        logger.info("PDF text layer check failed: %s", exc)
        return False


def _encode(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def _prepare(image: Image.Image, max_side: int) -> Image.Image:
    """Oriented, RGB, no larger than ``max_side`` on its longest side."""
    oriented = ImageOps.exif_transpose(image) or image
    if oriented.mode not in ("RGB", "L"):
        oriented = oriented.convert("RGB")
    oriented.thumbnail((max_side, max_side))
    return oriented


def open_upright(image_bytes: bytes) -> Image.Image:
    """A photo as OCR should see it: EXIF turn applied, RGB, any see-through
    bits laid on white (transparent black reads as a black page). HEIC opens
    too, since importing this module registers the codec.

    Raises ValueError for one over ``MAX_OCR_PIXELS`` that can't decode
    smaller, before anything is decoded.
    """
    opened = Image.open(io.BytesIO(image_bytes))
    width, height = opened.size
    if width * height > MAX_OCR_PIXELS:
        # A JPEG decodes at 1/2, 1/4 or 1/8 for free. Asking for half the budget's
        # side lands at or under the budget; other formats ignore it.
        scale = math.sqrt(MAX_OCR_PIXELS / (width * height)) / 2
        opened.draft(opened.mode, (max(1, int(width * scale)), max(1, int(height * scale))))
        if opened.size[0] * opened.size[1] > MAX_OCR_PIXELS:
            raise ValueError(f"The photo is too large to read ({width}x{height})")
    image = ImageOps.exif_transpose(opened) or opened
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat
    return image if image.mode == "RGB" else image.convert("RGB")


def _pdf_pages(pdf_bytes: bytes, max_pages: int) -> list[Image.Image]:
    import pymupdf

    pages: list[Image.Image] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for index, page in enumerate(doc.pages()):
            if index >= max_pages:
                break
            pix = page.get_pixmap(matrix=pymupdf.Matrix(_PDF_ZOOM, _PDF_ZOOM))
            pages.append(Image.open(io.BytesIO(pix.tobytes("png"))))
    return pages


def to_images(
    file_bytes: bytes,
    filename: str | None,
    content_type: str | None,
    *,
    max_pages: int = 2,
    max_side: int = 1600,
    quality: int = 85,
    max_total_bytes: int = 2_000_000,
) -> list[tuple[bytes, str]]:
    """The document as JPEG ``(bytes, mime)`` pairs, bounded as described above.

    Raises ValueError for a file neither PyMuPDF nor Pillow can open.
    """
    try:
        if is_pdf(filename, content_type):
            sources = _pdf_pages(file_bytes, max_pages)
        else:
            sources = [Image.open(io.BytesIO(file_bytes))]
    except Exception as exc:  # noqa: BLE001 - both libraries raise broadly
        raise ValueError("The file is not a readable PDF or image") from exc
    if not sources:
        raise ValueError("The document has no pages")

    prepared = [_prepare(image, max_side) for image in sources[:max_pages]]
    for q in range(quality, 39, -10):
        encoded = [_encode(image, q) for image in prepared]
        if sum(len(e) for e in encoded) <= max_total_bytes:
            return [(e, JPEG) for e in encoded]
    # Still too big at the lowest quality: halve the side and try once more.
    smaller = [_prepare(image, max_side // 2) for image in prepared]
    encoded = [_encode(image, 40) for image in smaller]
    return [(e, JPEG) for e in encoded]
