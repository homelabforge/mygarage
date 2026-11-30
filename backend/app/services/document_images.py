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
import threading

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
#: The most pixels a photo may decode to, or a PDF page render to. HEIC can't
#: decode smaller, so it covers a "50 MP" sensor whole: those write 8160x6144 or
#: 8192x6144, a touch over 50 million.
MAX_OCR_PIXELS = 52_000_000
#: Below this zoom (about 7 dpi) a page is too small to read, so one that only
#: fits the budget smaller is skipped.
MIN_RENDER_ZOOM = 0.1
#: PyMuPDF isn't thread-safe and its calls run in worker threads, so every use
#: of it takes this. Two uploads at once wait their turn.
PYMUPDF_LOCK = threading.Lock()


def is_pdf(filename: str | None, content_type: str | None) -> bool:
    name = (filename or "").lower()
    return name.endswith(".pdf") or (content_type or "").lower() == "application/pdf"


def has_text_layer(pdf_bytes: bytes, *, min_chars: int = MIN_TEXT_CHARS) -> bool:
    """Whether the PDF carries a usable text layer (it is not a scan)."""
    try:
        import pymupdf

        total = 0
        with PYMUPDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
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


def pdf_text(pdf_bytes: bytes) -> str:
    """Every page's text layer, joined. Blocking; run it in a thread."""
    import pymupdf

    with PYMUPDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        texts = [page.get_text() for page in doc]
    # Plain get_text() is always a str; its stub says str | list | dict.
    return "\n".join(text for text in texts if isinstance(text, str))


def _fitted_zoom(width: float, height: float, zoom: float) -> float | None:
    """``zoom``, or less if that would render over ``MAX_OCR_PIXELS``. None when
    the page only fits below ``MIN_RENDER_ZOOM``."""
    area = width * height
    if area <= 0:
        return None
    if area * zoom * zoom <= MAX_OCR_PIXELS:
        return zoom
    # A hair under, since the pixmap rounds its sides up.
    fitted = math.sqrt(MAX_OCR_PIXELS / area) * 0.99
    return fitted if fitted >= MIN_RENDER_ZOOM else None


def render_pdf_pages(pdf_bytes: bytes, *, max_pages: int, zoom: float = _PDF_ZOOM) -> list[bytes]:
    """The first ``max_pages`` pages as PNGs, each within ``MAX_OCR_PIXELS``.
    Blocking; run it in a thread."""
    import pymupdf

    pages: list[bytes] = []
    with PYMUPDF_LOCK, pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        total = doc.page_count
        for index, page in enumerate(doc.pages()):
            if index >= max_pages:
                break
            # The page size comes from the file, so a few bytes can ask for a
            # gigapixel. Checked before anything is allocated.
            fitted = _fitted_zoom(page.rect.width, page.rect.height, zoom)
            if fitted is None:
                logger.warning(
                    "Skipped PDF page %d: %.0fx%.0f pt is too big to render",
                    index + 1,
                    page.rect.width,
                    page.rect.height,
                )
                continue
            pages.append(page.get_pixmap(matrix=pymupdf.Matrix(fitted, fitted)).tobytes("png"))
    if total > max_pages:
        logger.info(
            "Read the first %d of %d PDF pages, %d skipped",
            max_pages,
            total,
            total - max_pages,
        )
    return pages


def _pdf_pages(pdf_bytes: bytes, max_pages: int) -> list[Image.Image]:
    return [Image.open(io.BytesIO(png)) for png in render_pdf_pages(pdf_bytes, max_pages=max_pages)]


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
