"""Turn an uploaded document into the few JPEG images a vision model reads (#211).

A PDF is rasterised page by page with PyMuPDF; an image (JPEG, PNG, WebP,
HEIC/HEIF through pillow-heif) is opened with Pillow, its EXIF orientation
applied, and re-encoded. Everything is bounded: at most ``max_pages`` pages,
the longest side at most ``max_side`` pixels, and the JPEG quality lowered
until the batch fits ``max_total_bytes``, so a 20 MB scan costs the endpoint
a couple of megabytes at most.

Every PyMuPDF call runs on one dedicated thread (``_PYMUPDF_POOL``), so the
PDF helpers here are async. Pillow work is plain sync; callers run it in a
thread.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, NamedTuple, cast

from PIL import Image, ImageOps

from app.services.read_budget import ReadTimedOutError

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
#: What an uploaded photo may be. Anything else (TIFF, BMP, PSD...) is refused
#: before Pillow tries a decoder on it. JPEG covers a phone's MPO too.
PHOTO_FORMATS = ("JPEG", "PNG", "WEBP", "HEIF")
#: A receipt can also be a scan or a screenshot in an older format, as it
#: always could. A multi-frame TIFF or GIF is read from its first frame.
RECEIPT_FORMATS = (*PHOTO_FORMATS, "GIF", "BMP", "TIFF")
#: Below this zoom (about 7 dpi) a page is too small to read, so one that only
#: fits the budget smaller is skipped.
MIN_RENDER_ZOOM = 0.1
#: PyMuPDF isn't thread-safe, so all of it runs on this one thread. Waiting
#: uploads queue here, not in the default executor, so they can't starve the
#: backups, uploads and LLM calls that share that one.
_PYMUPDF_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pymupdf")
#: How long one PDF step waits for that thread, queue and work together. Under
#: Cloudflare's default 100 s proxy timeout, so the 503 reaches the browser
#: instead of a tunnel timeout; uploads are rate limited, so the queue stays short.
PDF_WAIT_SECONDS = 45.0
#: Text-layer reads stop here. Policies and stickers say what matters up front,
#: and a crafted file with thousands of pages would hold the reader for all of them.
MAX_TEXT_PDF_PAGES = 20
MAX_TEXT_PDF_CHARS = 200_000


class PdfBusyError(RuntimeError):
    """The PDF reader didn't get to this file within ``PDF_WAIT_SECONDS``. The
    app answers it with a 503 and Retry-After; nothing in between should
    swallow it as "no text"."""


class PdfOutOfTimeError(ReadTimedOutError):
    """The PDF reader got to this file, but reading it ran past the time the
    caller had left. Nobody else held the reader, so it's no 503: a scan stops
    there and keeps what it read, anything else answers ``read_timed_out``."""


class PhotoTooLargeError(ValueError):
    """A photo over ``MAX_OCR_PIXELS`` that can't decode smaller. The app answers
    it with a 422 ``photo_too_large``; a caller that only catches ValueError
    still reads it as unreadable."""


async def _on_pymupdf_thread[*Ts, T](wait: float | None, fn: Callable[[*Ts], T], *args: *Ts) -> T:
    """Run ``fn`` on the PyMuPDF thread within the wait: ``PDF_WAIT_SECONDS``,
    or less when the caller has less time left.

    Past the wait it's PdfBusyError if the job never got the thread (another
    upload held it), and PdfOutOfTimeError if it did and just ran long. A job
    still in the queue is cancelled and never runs; one already running
    finishes on its own.
    """
    timeout = PDF_WAIT_SECONDS if wait is None else min(PDF_WAIT_SECONDS, wait)
    job = _PYMUPDF_POOL.submit(fn, *args)
    try:
        return await asyncio.wait_for(asyncio.wrap_future(job), timeout)
    except TimeoutError as exc:
        # cancel() only lands on a job that never started.
        if job.cancel():
            raise PdfBusyError(
                "Another document is still being read. Try again in a moment."
            ) from exc
        raise PdfOutOfTimeError("Reading the PDF took longer than the time left") from exc


def is_pdf(filename: str | None, content_type: str | None) -> bool:
    name = (filename or "").lower()
    return name.endswith(".pdf") or (content_type or "").lower() == "application/pdf"


def _has_text_layer(pdf_bytes: bytes, min_chars: int) -> bool:
    try:
        import pymupdf

        total = 0
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            for index, page in enumerate(doc.pages()):
                if index >= MAX_TEXT_PDF_PAGES:
                    break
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


async def has_text_layer(pdf_bytes: bytes, *, min_chars: int = MIN_TEXT_CHARS) -> bool:
    """Whether the PDF carries a usable text layer (it is not a scan)."""
    return await _on_pymupdf_thread(None, _has_text_layer, pdf_bytes, min_chars)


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


def open_within_budget(image_bytes: bytes, formats: tuple[str, ...] = PHOTO_FORMATS) -> Image.Image:
    """An uploaded photo, opened lazily and checked against ``MAX_OCR_PIXELS``
    before anything is decoded. Only ``formats`` open.

    Raises PhotoTooLargeError for one over the budget that can't decode smaller,
    and for one Pillow's own size guard refuses.
    """
    try:
        opened = Image.open(io.BytesIO(image_bytes), formats=formats)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        # Pillow refuses these before we get to look; the warning only lands
        # here when a warnings filter turns it into an error.
        raise PhotoTooLargeError(f"The photo is too large to read ({exc})") from exc
    width, height = opened.size
    if width * height > MAX_OCR_PIXELS:
        # A JPEG decodes at 1/2, 1/4 or 1/8 for free. Asking for half the budget's
        # side lands at or under the budget; other formats ignore it.
        scale = math.sqrt(MAX_OCR_PIXELS / (width * height)) / 2
        opened.draft(opened.mode, (max(1, int(width * scale)), max(1, int(height * scale))))
        if opened.size[0] * opened.size[1] > MAX_OCR_PIXELS:
            raise PhotoTooLargeError(f"The photo is too large to read ({width}x{height})")
    return opened


def _to_8bit(image: Image.Image) -> Image.Image:
    """16 and 32-bit greyscale scaled down to 0-255. A plain convert() clips
    everything over 255 to white, ink included."""
    wide = image.convert("I")
    top = 65535 if image.mode.startswith("I;16") else max(wide.getextrema()[1], 255)
    return wide.point(lambda value: value * (255 / top)).convert("L")


def open_upright(image_bytes: bytes, formats: tuple[str, ...] = PHOTO_FORMATS) -> Image.Image:
    """A photo as OCR should see it: EXIF turn applied, RGB, any see-through
    bits laid on white (transparent black reads as a black page). HEIC opens
    too, since importing this module registers the codec.

    Raises PhotoTooLargeError for one over ``MAX_OCR_PIXELS`` that can't decode
    smaller, before anything is decoded.
    """
    opened = open_within_budget(image_bytes, formats)
    image = ImageOps.exif_transpose(opened) or opened
    if image.mode.startswith("I"):
        image = _to_8bit(image)
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat
    return image if image.mode == "RGB" else image.convert("RGB")


def _pdf_text(pdf_bytes: bytes) -> str:
    import pymupdf

    texts: list[str] = []
    length = 0
    stopped_by = ""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        total = doc.page_count
        for index, page in enumerate(doc.pages()):
            if index >= MAX_TEXT_PDF_PAGES:
                stopped_by = "page"
                break
            if length >= MAX_TEXT_PDF_CHARS:
                stopped_by = "character"
                break
            text = page.get_text()
            # Plain get_text() is always a str; its stub says str | list | dict.
            if isinstance(text, str):
                texts.append(text)
                length += len(text) + 1
    if stopped_by:
        read = len(texts)
        logger.info(
            "Read the text of the first %d of %d PDF pages, %d skipped (%s cap)",
            read,
            total,
            total - read,
            stopped_by,
        )
    joined = "\n".join(texts)
    if len(joined) > MAX_TEXT_PDF_CHARS:
        logger.info("Cut a PDF's text at %d characters", MAX_TEXT_PDF_CHARS)
        joined = joined[:MAX_TEXT_PDF_CHARS]
    return joined


async def pdf_text(pdf_bytes: bytes, *, wait: float | None = None) -> str:
    """The text layer of the first ``MAX_TEXT_PDF_PAGES`` pages, joined and cut at
    ``MAX_TEXT_PDF_CHARS``. ``wait`` caps the wait for the reader."""
    return await _on_pymupdf_thread(wait, _pdf_text, pdf_bytes)


#: Past this many images on a page their areas are summed, capped at the box
#: round them all, rather than merged: the exact union is quadratic in them,
#: and the PDF reader is one thread.
MAX_UNION_BOXES = 100


class PageImage(NamedTuple):
    """An image shown on a page: its picture, as the PDF describes it without
    decoding it (width, height, stored size: the same picture on two pages
    is the same), and its box as the page is shown, clipped to it."""

    picture: tuple[int, int, int]
    box: tuple[float, float, float, float]


class LayoutPage(NamedTuple):
    """One page's words as laid out, the images shown on it, and its area."""

    text: str
    images: tuple[PageImage, ...]
    area: float


class PdfLayout(NamedTuple):
    """The pages read, and how many the PDF has."""

    pages: list[LayoutPage]
    page_count: int


def _union_area(boxes: list[tuple[float, float, float, float]]) -> float:
    """The area under (x0, y0, x1, y1) boxes, an overlap counted once: in each
    slab between two box edges, the boxes across it merge into runs."""
    edges = sorted({x for box in boxes for x in (box[0], box[2])})
    area = 0.0
    for left, right in zip(edges, edges[1:], strict=False):
        runs = sorted((y0, y1) for x0, y0, x1, y1 in boxes if x0 <= left and x1 >= right)
        top = bottom = None
        for y0, y1 in runs:
            if bottom is None or y0 > bottom:
                if top is not None and bottom is not None:
                    area += (bottom - top) * (right - left)
                top, bottom = y0, y1
            else:
                bottom = max(bottom, y1)
        if top is not None and bottom is not None:
            area += (bottom - top) * (right - left)
    return area


def image_cover(images: Iterable[PageImage], area: float) -> float:
    """How much of a page of ``area`` the ``images`` cover, 0 to 1, an overlap
    counted once; past ``MAX_UNION_BOXES`` of them, their areas summed, but
    no more than the box round them all."""
    boxes = [image.box for image in images]
    if len(boxes) > MAX_UNION_BOXES:
        x0s, y0s, x1s, y1s = zip(*boxes, strict=True)
        round_them = (max(x1s) - min(x0s)) * (max(y1s) - min(y0s))
        return min(sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in boxes), round_them) / area
    return _union_area(boxes) / area


def _page_images(page: Any) -> tuple[PageImage, ...]:
    import pymupdf

    # Displayed, inline ones too; not just referenced (a shared resource list).
    # Their boxes are on the page as stored: turned the way it's shown, and
    # only the part on it counts. Never hashes=True: that decodes each image
    # every time it's drawn.
    rect, turn = page.rect, page.rotation_matrix
    images: list[PageImage] = []
    for info in page.get_image_info():
        box = (pymupdf.Rect(info["bbox"]) * turn) & rect
        # A box off the page comes back inside out, and would take area away.
        if not box.is_empty:
            picture = (info["width"], info["height"], info["size"])
            images.append(PageImage(picture, (box.x0, box.y0, box.x1, box.y1)))
    return tuple(images)


def _pdf_layout_pages(pdf_bytes: bytes, max_pages: int) -> PdfLayout:
    import pymupdf

    pages: list[LayoutPage] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for index, page in enumerate(doc.pages()):
            if index >= max_pages:
                break
            images = _page_images(page)
            area = page.rect.get_area()
            found = page.get_text("words")
            # "words" is a list of (x0, y0, x1, y1, text, ...); the stub says str | list | dict.
            if not isinstance(found, list):
                pages.append(LayoutPage("", images, area))
                continue
            entries = cast(list[tuple[Any, ...]], found)
            words = sorted(entries, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
            rows: list[tuple[float, list[tuple[Any, ...]]]] = []
            for word in words:
                middle = (word[1] + word[3]) / 2
                height = word[3] - word[1]
                if rows and abs(rows[-1][0] - middle) <= height * 0.45:
                    rows[-1][1].append(word)
                else:
                    rows.append((middle, [word]))
            out: list[str] = []
            for _, row in rows:
                row.sort(key=lambda w: w[0])
                line = ""
                previous = None
                for word in row:
                    if previous is not None:
                        gap = word[0] - previous[2]
                        line += "  |  " if gap > (previous[3] - previous[1]) * 1.2 else " "
                    line += word[4]
                    previous = word
                out.append(line)
            pages.append(LayoutPage("\n".join(out), images, area))
        return PdfLayout(pages, doc.page_count)


def _pdf_page_count(pdf_bytes: bytes) -> int:
    import pymupdf

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return doc.page_count


async def pdf_page_count(pdf_bytes: bytes, *, wait: float | None = None) -> int:
    """How many pages the PDF has. ``wait`` caps the wait for the reader."""
    return await _on_pymupdf_thread(wait, _pdf_page_count, pdf_bytes)


async def pdf_layout_pages(
    pdf_bytes: bytes, *, max_pages: int, wait: float | None = None
) -> PdfLayout:
    """The first ``max_pages`` pages' words, a page each ("" for a page with
    no text layer), one printed row per line, columns separated by `` | ``;
    and the PDF's page count. ``wait`` caps the wait for the reader.

    Plain text puts every table cell on its own line, column by column, which
    leaves a model to guess which price belongs to which part. Grouping words
    by their vertical centre keeps a row together.
    """
    return await _on_pymupdf_thread(wait, _pdf_layout_pages, pdf_bytes, max_pages)


def _render_pixels(width: float, height: float, zoom: float) -> int:
    """The most pixels a page renders to at ``zoom``: MuPDF rounds each side out."""
    return (math.floor(width * zoom) + 1) * (math.floor(height * zoom) + 1)


def _fitted_zoom(width: float, height: float, zoom: float) -> float | None:
    """``zoom``, or less if that would render over ``MAX_OCR_PIXELS``. None when
    the page only fits below ``MIN_RENDER_ZOOM``."""
    if width <= 0 or height <= 0:
        return None
    fitted = min(zoom, math.sqrt(MAX_OCR_PIXELS / (width * height)))
    # Counted with the rounding, so a page just under the budget on paper
    # can't come out a row of pixels over it.
    while fitted >= MIN_RENDER_ZOOM and _render_pixels(width, height, fitted) > MAX_OCR_PIXELS:
        fitted *= 0.99
    return fitted if fitted >= MIN_RENDER_ZOOM else None


def _render_pdf_pages(
    pdf_bytes: bytes,
    max_pages: int,
    zoom: float,
    stop: threading.Event | None = None,
    only_page: int | None = None,
) -> list[bytes]:
    import pymupdf

    pages: list[bytes] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        total = doc.page_count
        for index, page in enumerate(doc.pages()):
            if index >= max_pages:
                break
            if only_page is not None and index != only_page:
                continue
            if stop is not None and stop.is_set():
                logger.info("Stopped rendering a PDF after %d pages: nobody waits for it", index)
                return pages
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


async def render_pdf_pages(
    pdf_bytes: bytes,
    *,
    max_pages: int,
    zoom: float = _PDF_ZOOM,
    wait: float | None = None,
    only_page: int | None = None,
) -> list[bytes]:
    """The first ``max_pages`` pages as PNGs, each within ``MAX_OCR_PIXELS``;
    of those, just ``only_page`` (0-based) when given. ``wait`` caps the wait
    for the reader."""
    # A render whose wait ended stops after the page it's on, so the next job on
    # the reader (this request's vision render, say) doesn't wait out the rest.
    # PyMuPDF can't be stopped mid-page; the read's own budget bounds that one.
    stop = threading.Event()
    try:
        return await _on_pymupdf_thread(
            wait,
            _render_pdf_pages,
            pdf_bytes,
            max_pages,
            zoom,
            stop,
            only_page,
        )
    finally:
        stop.set()


def _jpegs(
    sources: list[Image.Image],
    *,
    max_side: int,
    quality: int,
    max_total_bytes: int,
) -> list[tuple[bytes, str]]:
    prepared = [_prepare(image, max_side) for image in sources]
    for q in range(quality, 39, -10):
        encoded = [_encode(image, q) for image in prepared]
        if sum(len(e) for e in encoded) <= max_total_bytes:
            return [(e, JPEG) for e in encoded]
    # Still too big at the lowest quality: halve the side and try once more.
    smaller = [_prepare(image, max_side // 2) for image in prepared]
    encoded = [_encode(image, 40) for image in smaller]
    return [(e, JPEG) for e in encoded]


def _open_sources(pages: list[bytes], *, photo: bool) -> list[Image.Image]:
    if photo:
        # Same road as the offline read: budget, EXIF turn, transparency on white.
        return [open_upright(pages[0])]
    return [Image.open(io.BytesIO(png), formats=("PNG",)) for png in pages]


async def to_images(
    file_bytes: bytes,
    filename: str | None,
    content_type: str | None,
    *,
    max_pages: int = 2,
    max_side: int = 1600,
    quality: int = 85,
    max_total_bytes: int = 2_000_000,
    only_page: int | None = None,
) -> list[tuple[bytes, str]]:
    """The document as JPEG ``(bytes, mime)`` pairs, bounded as described above.
    ``only_page`` (0-based) picks one page of a PDF out of the first ``max_pages``.

    Raises ValueError for a file neither PyMuPDF nor Pillow can open, and its
    PhotoTooLargeError subclass for a photo over the pixel budget. A render
    that runs past its wait is PdfBusyError or PdfOutOfTimeError.
    """
    photo = not is_pdf(filename, content_type)
    try:
        pages = (
            [file_bytes]
            if photo
            else await render_pdf_pages(file_bytes, max_pages=max_pages, only_page=only_page)
        )
        sources = await asyncio.to_thread(_open_sources, pages, photo=photo) if pages else []
    except PdfBusyError, PdfOutOfTimeError, PhotoTooLargeError:
        raise
    except Exception as exc:  # noqa: BLE001 - both libraries raise broadly
        raise ValueError("The file is not a readable PDF or image") from exc
    if not sources:
        raise ValueError("The document has no pages")
    return await asyncio.to_thread(
        _jpegs,
        sources[:max_pages],
        max_side=max_side,
        quality=quality,
        max_total_bytes=max_total_bytes,
    )
