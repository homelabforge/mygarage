"""PyMuPDF in a process of its own, so the app can kill a PDF that takes too long.

PyMuPDF holds the GIL for a whole call. On a thread of the app, a slow page
froze every request, MQTT ingest and the scheduler until it returned, and no
wait could cut it short; a couple of kilobytes of nested forms can take
minutes. Here a job past its wait just loses its process.

``app.services.document_images`` starts this with ``python -c "from
app.pdf_worker import main; main(...)"`` (never ``-m``: under ``-m`` the
NamedTuples below would pickle as ``__main__``) and talks to it over a socket.
A request is ``(job name, args, reply cap)``. The answer is ``("ok", result)``
or ``("err", type, message)``; a render sends a ``("page", png)`` first for
each page. Each frame is an 8-byte big-endian length, then a pickle.

It imports only the standard library and pymupdf. ``app`` has no
``__init__``, so nothing else of the app (its config, the database) loads
here. It holds no policy either: every limit comes with the request, and the
app does the logging.
"""

from __future__ import annotations

import ctypes
import math
import os
import pickle
import signal
import socket
import struct
import sys
from collections.abc import Callable, Generator
from types import GeneratorType
from typing import Any, NamedTuple, TypedDict, cast

#: A frame's length, ahead of its pickle.
HEADER = struct.Struct(">Q")

#: What the app may ask for, looked up by name when a job runs (so a test's
#: monkeypatch of one reaches it). Anything else is refused.
JOB_NAMES = frozenset(
    {"has_text_layer", "pdf_text", "layout_pages", "page_count", "render_pages", "ping"}
)

#: Whether the kernel kills this process when the app dies (Linux only).
_dies_with_app = False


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


class TextRead(TypedDict):
    """A text-layer read: the text, how many of the pages it came from, and
    what stopped it early ("page", "character" or "")."""

    text: str
    read: int
    total: int
    stopped_by: str
    cut: bool


class RenderStats(TypedDict):
    """What a render didn't send: the page count, and the pages too big to
    render readably (number, width, height in points)."""

    total: int
    too_big: list[tuple[int, float, float]]


def has_text_layer(pdf_bytes: bytes, min_chars: int, max_pages: int) -> bool:
    """Whether the first ``max_pages`` pages hold ``min_chars`` of text."""
    import pymupdf

    total = 0
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for index, page in enumerate(doc.pages()):
            if index >= max_pages:
                break
            text = page.get_text()
            # Plain get_text() is always a str; its stub says str | list | dict.
            if isinstance(text, str):
                total += len(text.strip())
            if total >= min_chars:
                return True
    return False


def pdf_text(pdf_bytes: bytes, max_pages: int, max_chars: int) -> TextRead:
    """The text layer of the first ``max_pages`` pages, cut at ``max_chars``."""
    import pymupdf

    texts: list[str] = []
    length = 0
    stopped_by = ""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        total = doc.page_count
        for index, page in enumerate(doc.pages()):
            if index >= max_pages:
                stopped_by = "page"
                break
            if length >= max_chars:
                stopped_by = "character"
                break
            text = page.get_text()
            # Plain get_text() is always a str; its stub says str | list | dict.
            if isinstance(text, str):
                texts.append(text)
                length += len(text) + 1
    joined = "\n".join(texts)
    return TextRead(
        text=joined[:max_chars],
        read=len(texts),
        total=total,
        stopped_by=stopped_by,
        cut=len(joined) > max_chars,
    )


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


def layout_pages(pdf_bytes: bytes, max_pages: int) -> PdfLayout:
    """The first ``max_pages`` pages' words, one printed row per line, columns
    separated by `` | ``, with the images on each page; and the page count."""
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


def page_count(pdf_bytes: bytes) -> int:
    """How many pages the PDF has."""
    import pymupdf

    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return doc.page_count


def _render_pixels(width: float, height: float, zoom: float) -> int:
    """The most pixels a page renders to at ``zoom``: MuPDF rounds each side out."""
    return (math.floor(width * zoom) + 1) * (math.floor(height * zoom) + 1)


def _fitted_zoom(
    width: float, height: float, zoom: float, max_pixels: int, min_zoom: float
) -> float | None:
    """``zoom``, or less if that would render over ``max_pixels``. None when
    the page only fits below ``min_zoom``."""
    if width <= 0 or height <= 0:
        return None
    fitted = min(zoom, math.sqrt(max_pixels / (width * height)))
    # Counted with the rounding, so a page just under the budget on paper
    # can't come out a row of pixels over it.
    while fitted >= min_zoom and _render_pixels(width, height, fitted) > max_pixels:
        fitted *= 0.99
    return fitted if fitted >= min_zoom else None


def render_pages(
    pdf_bytes: bytes,
    max_pages: int,
    zoom: float,
    only_page: int | None,
    max_pixels: int,
    min_zoom: float,
) -> Generator[bytes, None, RenderStats]:
    """The first ``max_pages`` pages as PNGs, one at a time, each within
    ``max_pixels``; of those, just ``only_page`` (0-based) when given."""
    import pymupdf

    too_big: list[tuple[int, float, float]] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        total = doc.page_count
        for index, page in enumerate(doc.pages()):
            if index >= max_pages:
                break
            if only_page is not None and index != only_page:
                continue
            # The page size comes from the file, so a few bytes can ask for a
            # gigapixel. Checked before anything is allocated.
            width, height = page.rect.width, page.rect.height
            fitted = _fitted_zoom(width, height, zoom, max_pixels, min_zoom)
            if fitted is None:
                too_big.append((index + 1, width, height))
                continue
            yield page.get_pixmap(matrix=pymupdf.Matrix(fitted, fitted)).tobytes("png")
    return RenderStats(total=total, too_big=too_big)


def ping() -> dict[str, Any]:
    """Who answered: this file, its pid, and whether anything of the app
    beyond this module got imported here."""
    return {
        "pid": os.getpid(),
        "file": __file__,
        "app_config": "app.config" in sys.modules,
        "sqlalchemy": "sqlalchemy" in sys.modules,
        "dies_with_app": _dies_with_app,
    }


def run(name: str, args: tuple[Any, ...], emit: Callable[[bytes], None]) -> Any:
    """Job ``name`` on ``args``. A render hands each page to ``emit`` as it's
    made, and returns its stats."""
    if name not in JOB_NAMES:
        raise ValueError(f"No such PDF job: {name!r}")
    result = globals()[name](*args)
    if not isinstance(result, GeneratorType):
        return result
    pages = cast(Generator[bytes, None, Any], result)
    while True:
        try:
            page = next(pages)
        except StopIteration as done:
            return done.value
        emit(page)


class _ReplyTooLargeError(Exception):
    """A reply over the cap the app set."""


class _AppGoneError(Exception):
    """The app's end of the socket went away mid-job."""


def _frame(message: object, max_bytes: int) -> bytes:
    data = pickle.dumps(message, protocol=pickle.HIGHEST_PROTOCOL)
    if len(data) > max_bytes:
        raise _ReplyTooLargeError(f"{len(data)} bytes, over the {max_bytes} byte cap")
    return data


def _send(sock: socket.socket, data: bytes) -> None:
    sock.sendall(HEADER.pack(len(data)))
    sock.sendall(data)


def _read(sock: socket.socket, size: int) -> bytearray:
    buffer = bytearray(size)
    view = memoryview(buffer)
    got = 0
    while got < size:
        count = sock.recv_into(view[got:])
        if count == 0:
            raise EOFError
        got += count
    view.release()
    return buffer


def _serve(sock: socket.socket) -> None:
    """Answer the app's jobs, one at a time, until it closes the socket."""
    while True:
        try:
            (size,) = HEADER.unpack(_read(sock, HEADER.size))
            # From the app that started us, over a socket only it holds. The
            # app unpickles our replies the careful way, since we parse uploads.
            name, args, max_reply = pickle.loads(_read(sock, size))
        except EOFError, OSError:
            return

        def emit(page: bytes, max_reply: int = max_reply) -> None:
            data = _frame(("page", page), max_reply)
            try:
                _send(sock, data)
            except OSError as exc:
                raise _AppGoneError from exc

        try:
            reply = _frame(("ok", run(name, args, emit)), max_reply)
        except _AppGoneError:
            return
        except Exception as exc:  # noqa: BLE001 - every failure goes back to the app
            reply = pickle.dumps(("err", type(exc).__name__, str(exc)[:500]))
        try:
            _send(sock, reply)
        except OSError:
            return


def _die_with_app(app_pid: int) -> None:
    """Have the kernel kill this process when the app dies, mid-job or not:
    EOF only reaches one that's waiting for a job."""
    global _dies_with_app
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        pr_set_pdeathsig = 1
        _dies_with_app = (
            libc.prctl(ctypes.c_int(pr_set_pdeathsig), ctypes.c_ulong(signal.SIGKILL), 0, 0, 0) == 0
        )
    # The app may have died before that took hold.
    if os.getppid() != app_pid:
        os._exit(0)


def _limit_memory(limit: int) -> None:
    import resource

    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


def main(fd: int, app_pid: int, memory: int) -> None:
    """Serve the app's PDF jobs on the socket ``fd`` until it closes, in at
    most ``memory`` bytes of address space."""
    _die_with_app(app_pid)
    _limit_memory(memory)
    # Loaded now, while the app's first request is still on its way.
    import pymupdf  # noqa: F401  # pyright: ignore[reportUnusedImport]  # loaded for the jobs

    with socket.socket(fileno=fd) as sock:
        _serve(sock)
