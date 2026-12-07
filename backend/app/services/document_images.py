"""Turn an uploaded document into the few JPEG images a vision model reads (#211).

A PDF is rasterised page by page with PyMuPDF; an image (JPEG, PNG, WebP,
HEIC/HEIF through pillow-heif) is opened with Pillow, its EXIF orientation
applied, and re-encoded. Everything is bounded: at most ``max_pages`` pages,
the longest side at most ``max_side`` pixels, and the JPEG quality lowered
until the batch fits ``max_total_bytes``, so a 20 MB scan costs the endpoint
a couple of megabytes at most.

Every PyMuPDF call runs in the PDF reader, a process of its own
(``app.pdf_worker``), one job at a time, queued on one thread here
(``_PYMUPDF_POOL``); so the PDF helpers here are async. PyMuPDF holds the GIL
for a whole call, so in the app's own process a slow page would stop everything
else; a job past its wait loses its process instead. Pillow work is plain
sync; callers run it in a thread.
"""

from __future__ import annotations

import asyncio
import io
import logging
import math
import os
import pickle
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

from PIL import Image, ImageOps

from app import pdf_worker
from app.pdf_worker import PageImage, PdfLayout, RenderStats, TextRead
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
#: The PDF reader's queue: one job at a time, and this thread is the only one
#: that starts, talks to, kills or reaps the reader. Waiting uploads queue here,
#: not in the default executor, so they can't starve the backups, uploads and
#: LLM calls that share that one.
_PYMUPDF_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pymupdf")
#: How long one PDF step waits for the reader, queue and work together. Under
#: Cloudflare's default 100 s proxy timeout, so the 503 reaches the browser
#: instead of a tunnel timeout; uploads are rate limited, so the queue stays short.
PDF_WAIT_SECONDS = 45.0
#: Text-layer reads stop here. Policies and stickers say what matters up front,
#: and a crafted file with thousands of pages would hold the reader for all of them.
MAX_TEXT_PDF_PAGES = 20
MAX_TEXT_PDF_CHARS = 200_000
#: The most one frame from the reader may be (a page's PNG, a layout). Five
#: 144 dpi pages are a few MB; a 52 MP photographic page is about 100 MB.
MAX_REPLY_BYTES = 256 * 1024 * 1024
#: The reader's address space. A 52 MP render peaks around 720 MB.
PDF_READER_MEMORY = 2 * 1024 * 1024 * 1024
#: How often a job talking to the reader looks at its deadline.
_SLICE_SECONDS = 0.1
_BUSY = "Another document is still being read. Try again in a moment."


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


class PdfUnreadableError(ValueError):
    """PyMuPDF couldn't read the file: it raised, or the reader died on it (a
    crash, its memory cap). A ValueError, so a caller reads it as an
    unreadable file, as it did PyMuPDF's own errors."""


class _StopError(Exception):
    """The job's deadline passed, or its caller went away."""


class _BrokenError(Exception):
    """The reader's end misbehaved: closed, or sent a frame too big or garbled."""


#: A reader that died mid-send is an EPIPE, not a SIGPIPE.
_NO_SIGPIPE = getattr(socket, "MSG_NOSIGNAL", 0)


class _Channel:
    """Length-prefixed frames over the reader's socket, every wait in short
    slices so a deadline, or a caller that left, is seen in time."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock

    def _slice(self, deadline: float, abandon: threading.Event) -> None:
        left = deadline - time.monotonic()
        if left <= 0 or abandon.is_set():
            raise _StopError
        self.sock.settimeout(min(_SLICE_SECONDS, left))

    def send(self, payload: bytes, deadline: float, abandon: threading.Event) -> None:
        """Send one frame. A slice that times out just looks at the clock and
        carries on, so a reader still starting up gets a large file whole."""
        for part in (pdf_worker.HEADER.pack(len(payload)), payload):
            view = memoryview(part)
            while view:
                self._slice(deadline, abandon)
                try:
                    sent = self.sock.send(view, _NO_SIGPIPE)
                except TimeoutError:
                    continue
                view = view[sent:]

    def recv(self, deadline: float, abandon: threading.Event, limit: int) -> bytearray:
        """One frame, refused off its length before anything is allocated if
        it's over ``limit``."""
        (size,) = pdf_worker.HEADER.unpack(self._read(pdf_worker.HEADER.size, deadline, abandon))
        if size > limit:
            raise _BrokenError(f"a {size} byte reply, over the {limit} byte cap")
        return self._read(size, deadline, abandon)

    def _read(self, size: int, deadline: float, abandon: threading.Event) -> bytearray:
        buffer = bytearray(size)
        view = memoryview(buffer)
        got = 0
        while got < size:
            self._slice(deadline, abandon)
            try:
                count = self.sock.recv_into(view[got:])
            except TimeoutError:
                continue
            if count == 0:
                raise _BrokenError("the reader closed its end")
            got += count
        view.release()
        return buffer

    def close(self) -> None:
        self.sock.close()


class _ReplyUnpickler(pickle.Unpickler):
    """The reader's own shapes and nothing else: the rest of a reply is
    builtins, which pickle writes without naming a class. The reader parses
    uploads, so what it says isn't trusted."""

    _ALLOWED = frozenset(
        ("app.pdf_worker", name) for name in ("PageImage", "LayoutPage", "PdfLayout")
    )

    def find_class(self, module: str, name: str, /) -> Any:
        if (module, name) in self._ALLOWED:
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"{module}.{name} has no place in a PDF reader reply")


def _decode(frame: bytearray) -> tuple[Any, ...]:
    try:
        reply = _ReplyUnpickler(io.BytesIO(frame)).load()
    except Exception as exc:  # noqa: BLE001 - whatever garbled it, the reader is broken
        raise _BrokenError(f"an unreadable reply ({exc})") from exc
    match reply:
        case ("page", bytes()) | ("ok", _) | ("err", str(), str()) if isinstance(reply, tuple):
            return reply
        case _:
            raise _BrokenError("a reply of the wrong shape")


class _Reader:
    """The reader's process and the socket to it."""

    def __init__(self, proc: subprocess.Popen[bytes], channel: _Channel) -> None:
        self.proc = proc
        self.channel = channel


_reader: _Reader | None = None
#: Guards ``_reader`` and ``_closing`` between the queue thread, which owns the
#: reader, and ``shutdown_pdf_worker``, which only signals it.
_reader_lock = threading.Lock()
#: Set while the app shuts the reader down: a job then starts no new one.
_closing = False
#: Tests that fake a job (``app.pdf_worker``, or a pymupdf method) run it right
#: on the queue thread, where their patch applies. Set by ``pdf_jobs_in_thread``.
_in_thread = False


def _spawn() -> _Reader:
    ours, theirs = socket.socketpair()
    # The folder holding the ``app`` this process imported, so the reader
    # imports the same file however the app was started.
    root = str(Path(pdf_worker.__file__).resolve().parents[1])
    code = (
        f"import sys; sys.path.insert(0, {root!r}); from app.pdf_worker import main; "
        f"main({theirs.fileno()}, {os.getpid()}, {PDF_READER_MEMORY})"
    )
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            pass_fds=(theirs.fileno(),),
            cwd=root,
            stdin=subprocess.DEVNULL,
        )
    except BaseException:
        ours.close()
        raise
    finally:
        theirs.close()
    return _Reader(proc, _Channel(ours))


def _drop_reader() -> int | None:
    """Kill and reap the reader (queue thread only). Its exit code, None if
    there was none to drop or it wouldn't go."""
    global _reader
    with _reader_lock:
        reader, _reader = _reader, None
    if reader is None:
        return None
    reader.channel.close()
    reader.proc.kill()
    try:
        return reader.proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        logger.warning("The PDF reader (pid %d) didn't go after a kill", reader.proc.pid)
        return None


def _ensure_reader() -> _Reader:
    """The live reader, started if there's none (queue thread only). While the
    app shuts down it starts none: the job gets the 503 the app is answering
    anyway."""
    global _reader
    reader = _reader
    if reader is not None and reader.proc.poll() is None:
        return reader
    if reader is not None:
        code = _drop_reader()
        logger.warning("The PDF reader had stopped (exit %s); starting another", code)
    if _closing:
        raise PdfBusyError(_BUSY)
    reader = _spawn()
    with _reader_lock:
        _reader = reader
        closing = _closing
    if closing:
        # The shutdown began while it started, too soon to see it.
        _drop_reader()
        raise PdfBusyError(_BUSY)
    return reader


type _Reply = tuple[list[bytes], Any]


def _run_here(name: str, args: tuple[Any, ...]) -> _Reply:
    pages: list[bytes] = []
    try:
        return pages, pdf_worker.run(name, args, pages.append)
    except Exception as exc:  # noqa: BLE001 - as the reader answers any failure
        raise PdfUnreadableError(f"{type(exc).__name__}: {exc}") from exc


def _run_job(deadline: float, abandon: threading.Event, name: str, args: tuple[Any, ...]) -> _Reply:
    """Job ``name`` in the reader, done by ``deadline`` (queue thread only):
    the pages a render sent, and the result.

    This is the one place the reader is started, killed and reaped, and the
    one that ends a job on time: past the deadline, or once its caller left,
    the reader is killed mid-call. A reader that dies on a file makes it
    PdfUnreadableError; the next job starts another.
    """
    if time.monotonic() >= deadline or abandon.is_set():
        raise PdfBusyError(_BUSY)
    if _in_thread:
        return _run_here(name, args)
    try:
        reader = _ensure_reader()
    except OSError as exc:
        logger.error("Couldn't start the PDF reader: %s", exc)
        raise PdfBusyError(_BUSY) from exc
    request = pickle.dumps((name, args, MAX_REPLY_BYTES), protocol=pickle.HIGHEST_PROTOCOL)
    pages: list[bytes] = []
    try:
        reader.channel.send(request, deadline, abandon)
        while True:
            reply = _decode(reader.channel.recv(deadline, abandon, MAX_REPLY_BYTES))
            if reply[0] != "page":
                break
            pages.append(reply[1])
    except _StopError:
        _drop_reader()
        raise PdfOutOfTimeError("Reading the PDF took longer than the time left") from None
    except (_BrokenError, OSError) as exc:
        code = _drop_reader()
        if _closing:
            raise PdfBusyError(_BUSY) from exc
        logger.warning("The PDF reader stopped on a file (exit %s): %s", code, exc)
        raise PdfUnreadableError("The PDF reader stopped on this file") from exc
    except BaseException:
        # Out mid-exchange any other way (no memory for a reply, say): the rest
        # of it is still on the socket, where the next job would read it.
        _drop_reader()
        raise
    if reply[0] == "err":
        raise PdfUnreadableError(f"{reply[1]}: {reply[2]}")
    return pages, reply[1]


async def _on_pymupdf_thread(wait: float | None, name: str, *args: Any) -> _Reply:
    """Run PDF job ``name`` within the wait: ``PDF_WAIT_SECONDS``, or less when
    the caller has less time left.

    Past the wait it's PdfBusyError if the job never got the reader (another
    upload held it): it's dropped from the queue and never runs. One the
    reader got to is killed at the wait, PdfOutOfTimeError, heard once the
    reader is reaped (5 s at most); so is one whose caller goes away.
    """
    timeout = PDF_WAIT_SECONDS if wait is None else min(PDF_WAIT_SECONDS, wait)
    abandon = threading.Event()
    job = _PYMUPDF_POOL.submit(_run_job, time.monotonic() + timeout, abandon, name, args)
    waiter = asyncio.wrap_future(job)
    try:
        try:
            return await asyncio.wait_for(asyncio.shield(waiter), timeout)
        except TimeoutError as exc:
            # cancel() only lands on a job that never started.
            if job.cancel():
                raise PdfBusyError(_BUSY) from exc
            if _in_thread:
                # A faked job can't be killed: it finishes on its own.
                raise PdfOutOfTimeError("Reading the PDF took longer than the time left") from exc
        # The queue thread ends it by the deadline, with a kill if it must.
        return await waiter
    finally:
        abandon.set()
        # A caller that left never hears how its job ended; this does, so
        # asyncio doesn't log it as an exception nobody retrieved.
        waiter.add_done_callback(_ended)


def _ended(waiter: asyncio.Future[_Reply]) -> None:
    if not waiter.cancelled():
        waiter.exception()


def open_pdf_worker() -> None:
    """Start the reader now, so the first upload doesn't wait for it."""
    deadline = time.monotonic() + PDF_WAIT_SECONDS
    started = _PYMUPDF_POOL.submit(_run_job, deadline, threading.Event(), "ping", ())
    started.add_done_callback(_log_start)


def _log_start(started: Future[_Reply]) -> None:
    if not started.cancelled() and (exc := started.exception()) is not None:
        logger.warning("The PDF reader didn't start: %s", exc)


async def shutdown_pdf_worker(timeout: float = 5.0) -> None:
    """Kill the reader, and reap it on the queue thread. A job it was on, and
    any queued behind it, get PdfBusyError: a shutting-down app answers 503."""
    global _closing
    with _reader_lock:
        _closing = True
        reader = _reader
        if reader is not None:
            # Checks returncode first, so a reaped pid is never signalled.
            reader.proc.kill()
    closed = asyncio.wrap_future(_PYMUPDF_POOL.submit(_close))
    try:
        # Shielded: a wait that runs out leaves the clean-up queued, or
        # _closing would stay set and every later read would be busy.
        await asyncio.wait_for(asyncio.shield(closed), timeout)
    except TimeoutError:
        logger.warning("The PDF reader's queue didn't empty within %.0f s of shutdown", timeout)


def _close() -> None:
    global _closing
    try:
        _drop_reader()
    finally:
        with _reader_lock:
            _closing = False


def is_pdf(filename: str | None, content_type: str | None) -> bool:
    name = (filename or "").lower()
    return name.endswith(".pdf") or (content_type or "").lower() == "application/pdf"


async def has_text_layer(pdf_bytes: bytes, *, min_chars: int = MIN_TEXT_CHARS) -> bool:
    """Whether the PDF carries a usable text layer (it is not a scan). A file
    PyMuPDF can't read has none."""
    try:
        _, found = await _on_pymupdf_thread(
            None, "has_text_layer", pdf_bytes, min_chars, MAX_TEXT_PDF_PAGES
        )
    except PdfUnreadableError as exc:
        logger.info("PDF text layer check failed: %s", exc)
        return False
    return bool(found)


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


async def pdf_text(pdf_bytes: bytes, *, wait: float | None = None) -> str:
    """The text layer of the first ``MAX_TEXT_PDF_PAGES`` pages, joined and cut at
    ``MAX_TEXT_PDF_CHARS``. ``wait`` caps the wait for the reader."""
    _, result = await _on_pymupdf_thread(
        wait, "pdf_text", pdf_bytes, MAX_TEXT_PDF_PAGES, MAX_TEXT_PDF_CHARS
    )
    read = cast(TextRead, result)
    if read["stopped_by"]:
        logger.info(
            "Read the text of the first %d of %d PDF pages, %d skipped (%s cap)",
            read["read"],
            read["total"],
            read["total"] - read["read"],
            read["stopped_by"],
        )
    if read["cut"]:
        logger.info("Cut a PDF's text at %d characters", MAX_TEXT_PDF_CHARS)
    return read["text"]


#: Past this many images on a page their areas are summed, capped at the box
#: round them all, rather than merged: the exact union is quadratic in them,
#: and it's worked out on the app's event loop.
MAX_UNION_BOXES = 100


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


async def pdf_page_count(pdf_bytes: bytes, *, wait: float | None = None) -> int:
    """How many pages the PDF has. ``wait`` caps the wait for the reader."""
    _, count = await _on_pymupdf_thread(wait, "page_count", pdf_bytes)
    return cast(int, count)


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
    _, layout = await _on_pymupdf_thread(wait, "layout_pages", pdf_bytes, max_pages)
    return cast(PdfLayout, layout)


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
    pages, result = await _on_pymupdf_thread(
        wait,
        "render_pages",
        pdf_bytes,
        max_pages,
        zoom,
        only_page,
        MAX_OCR_PIXELS,
        MIN_RENDER_ZOOM,
    )
    stats = cast(RenderStats, result)
    for number, width, height in stats["too_big"]:
        logger.warning(
            "Skipped PDF page %d: %.0fx%.0f pt is too big to render", number, width, height
        )
    if stats["total"] > max_pages:
        logger.info(
            "Read the first %d of %d PDF pages, %d skipped",
            max_pages,
            stats["total"],
            stats["total"] - max_pages,
        )
    return pages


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
