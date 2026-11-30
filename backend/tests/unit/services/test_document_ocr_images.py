"""What Tesseract (or PaddleOCR) gets handed for an uploaded photo.

A phone stores a portrait shot sideways with an EXIF turn, and a screenshot
can be transparent. Both have to reach the OCR engine upright, RGB, on
white, or it reads nothing. HEIC has to open without leaning on some other
module having registered the codec first. And nothing an upload can name
(pixel count, page count, OCR time) is unbounded.
"""

from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pymupdf
import pytesseract
import pytest
from PIL import Image, ImageFile

from app.services import document_images, document_ocr
from app.services.document_images import open_upright, to_images
from app.services.document_ocr import DocumentOCRService
from app.services.window_sticker_ocr import WindowStickerOCRService
from tests._logged import CaplogOnly

#: Both OCR services read uploaded photos the same way.
SERVICES = [
    pytest.param(DocumentOCRService, id="document"),
    pytest.param(WindowStickerOCRService, id="window_sticker"),
]

BACKEND = Path(__file__).resolve().parents[3]


def _upright() -> Image.Image:
    """A 200x400 portrait page, dark block in its top-left corner."""
    image = Image.new("RGB", (200, 400), "white")
    image.paste((0, 0, 0), (0, 0, 100, 100))
    return image


def _sideways_jpeg() -> bytes:
    """The portrait page as a phone stores it: turned, with EXIF orientation 6."""
    stored = _upright().transpose(Image.Transpose.ROTATE_90)
    exif = stored.getexif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    stored.save(buffer, format="JPEG", quality=95, exif=exif.tobytes())
    return buffer.getvalue()


def _is_dark(pixel: Any) -> bool:
    return sum(pixel[:3]) < 150


def _is_light(pixel: Any) -> bool:
    return sum(pixel[:3]) > 600


async def _handed_to_tesseract(
    data: bytes, service: type = DocumentOCRService
) -> tuple[Image.Image, dict[str, Any]]:
    seen: list[tuple[Image.Image, dict[str, Any]]] = []

    def _capture(image: Image.Image, *_a: Any, **kwargs: Any) -> str:
        seen.append((image.copy(), kwargs))
        return "text"

    with patch("pytesseract.image_to_string", side_effect=_capture):
        assert await service()._ocr_image_bytes(data) == "text"
    (handed,) = seen
    return handed


@pytest.mark.parametrize("service", SERVICES)
async def test_a_sideways_phone_photo_reaches_tesseract_upright(service: type):
    image, _ = await _handed_to_tesseract(_sideways_jpeg(), service)
    assert image.size == (200, 400)
    assert image.mode == "RGB"
    # The block is back in the top-left, not in some other corner.
    assert _is_dark(image.getpixel((50, 50)))
    assert _is_light(image.getpixel((150, 350)))
    assert _is_light(image.getpixel((150, 50)))


async def test_a_transparent_screenshot_is_laid_on_white():
    page = Image.new("RGBA", (120, 60), (0, 0, 0, 0))
    page.paste((0, 0, 0, 255), (0, 0, 30, 30))
    buffer = io.BytesIO()
    page.save(buffer, format="PNG")
    image, _ = await _handed_to_tesseract(buffer.getvalue())
    assert image.mode == "RGB"
    assert _is_dark(image.getpixel((10, 10)))
    # Transparent black would read as a black page; it has to be white.
    assert _is_light(image.getpixel((100, 50)))


@pytest.mark.parametrize("service_type", SERVICES)
async def test_paddleocr_gets_the_photo_upright(service_type: type):
    shapes: list[tuple[int, ...]] = []

    class _Paddle:
        def ocr(self, array: Any, cls: bool = True) -> list[Any]:
            shapes.append(array.shape)
            return [[[None, ("Progressive", 0.99)]]]

    service = service_type()
    service._paddleocr = _Paddle()
    assert await service._paddleocr_extract_bytes(_sideways_jpeg()) == "Progressive"
    assert shapes == [(400, 200, 3)]


def test_heic_opens_with_only_the_ocr_module_imported(tmp_path: Path):
    """A fresh interpreter imports the OCR service and nothing else, so the
    codec has to be registered by the OCR path itself."""
    pillow_heif = pytest.importorskip("pillow_heif")
    pillow_heif.register_heif_opener()
    buffer = io.BytesIO()
    try:
        Image.new("RGB", (320, 240), (90, 160, 30)).save(buffer, format="HEIF")
    except Exception as exc:  # noqa: BLE001 - no encoder in this build
        pytest.skip(f"no HEIF encoder: {exc}")
    heic = tmp_path / "IMG_0001.HEIC"
    heic.write_bytes(buffer.getvalue())

    script = """
import asyncio, sys
from pathlib import Path
from unittest.mock import patch
from app.services.document_ocr import DocumentOCRService

seen = []
with patch("pytesseract.image_to_string", side_effect=lambda image, *a, **k: seen.append(image.size) or "ok"):
    text = asyncio.run(DocumentOCRService()._ocr_image_bytes(Path(sys.argv[1]).read_bytes()))
print(text, seen)
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(heic)],
        cwd=BACKEND,
        env={**os.environ, "PYTHONPATH": str(BACKEND)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "ok [(320, 240)]"


@pytest.mark.parametrize("service", SERVICES)
async def test_tesseract_gets_a_time_limit(service: type):
    _, kwargs = await _handed_to_tesseract(_sideways_jpeg(), service)
    assert kwargs.get("timeout") == 60


def test_a_huge_png_is_refused_before_it_is_decoded():
    """60 MP of one-bit PNG is a few KB on the wire. It's refused off the
    header, never decoded."""
    buffer = io.BytesIO()
    Image.new("1", (10000, 6000), 1).save(buffer, format="PNG")
    with (
        patch.object(ImageFile.ImageFile, "load", side_effect=AssertionError("decoded")),
        pytest.raises(ValueError, match="too large"),
    ):
        open_upright(buffer.getvalue())


def test_a_huge_jpeg_is_decoded_small():
    """A JPEG can decode at a fraction of its size, so a 56 MP shot is read at
    a quarter of the pixels instead of being refused."""
    buffer = io.BytesIO()
    Image.new("L", (8000, 7000), 200).save(buffer, format="JPEG")
    image = open_upright(buffer.getvalue())
    assert image.size == (4000, 3500)
    assert image.mode == "RGB"


@pytest.mark.parametrize("service_type", SERVICES)
async def test_a_missing_tesseract_is_logged_once(
    service_type: type,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
):
    monkeypatch.setattr(document_ocr, "_missing_tesseract_logged", False)
    service = service_type()
    with (
        caplog_only(document_ocr.__name__),
        caplog.at_level(logging.ERROR, logger=document_ocr.__name__),
        patch("pytesseract.image_to_string", side_effect=pytesseract.TesseractNotFoundError()),
    ):
        assert await service._ocr_image_bytes(_sideways_jpeg()) == ""
        assert await service._ocr_image_bytes(_sideways_jpeg()) == ""
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1
    assert "tesseract isn't installed" in errors[0].getMessage().lower()


def _blank_pdf(pages: int) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=200, height=200)
    data = doc.tobytes()
    doc.close()
    return data


async def test_a_scanned_pdf_is_read_up_to_five_pages():
    ocr = AsyncMock(return_value="page")
    with patch.object(DocumentOCRService, "_ocr_image_bytes", new=ocr):
        text = await DocumentOCRService().extract_text_from_bytes(_blank_pdf(7), is_pdf=True)
    assert ocr.await_count == 5
    assert text == "\n".join(["page"] * 5)


async def test_scanned_pages_render_off_the_event_loop():
    threads: list[threading.Thread] = []
    render = document_ocr.render_pdf_pages

    def _spy(*args: Any, **kwargs: Any) -> list[bytes]:
        threads.append(threading.current_thread())
        return render(*args, **kwargs)

    with (
        patch.object(document_ocr, "render_pdf_pages", side_effect=_spy),
        patch.object(DocumentOCRService, "_ocr_image_bytes", new=AsyncMock(return_value="")),
    ):
        await DocumentOCRService().extract_text_from_bytes(_blank_pdf(1), is_pdf=True)
    assert threads
    assert threads[0] is not threading.main_thread()


async def test_a_sideways_window_sticker_file_reaches_tesseract_upright(tmp_path: Path):
    """The window sticker upload is OCR'd from its saved file, not from bytes."""
    photo = tmp_path / "sticker.jpg"
    photo.write_bytes(_sideways_jpeg())
    seen: list[tuple[int, int]] = []

    def _capture(image: Image.Image, *_a: Any, **_k: Any) -> str:
        seen.append(image.size)
        return "text"

    with patch("pytesseract.image_to_string", side_effect=_capture):
        assert await WindowStickerOCRService()._extract_text_from_image(str(photo)) == "text"
    assert seen == [(200, 400)]


async def test_a_scanned_window_sticker_is_read_up_to_five_pages(tmp_path: Path):
    scan = tmp_path / "sticker.pdf"
    scan.write_bytes(_blank_pdf(7))
    ocr = AsyncMock(return_value="page")
    with patch.object(WindowStickerOCRService, "_ocr_image_bytes", new=ocr):
        await WindowStickerOCRService()._ocr_pdf(str(scan))
    assert ocr.await_count == 5


class _DecodedError(Exception):
    """Raised by a patched decode: the image got past every size check."""


def test_a_50_mp_phone_photo_is_not_refused():
    """8192x6144 is what common 50 MP sensors write. It has to reach the
    decoder, not be refused off its header."""
    buffer = io.BytesIO()
    Image.new("1", (8192, 6144), 1).save(buffer, format="PNG")
    with (
        patch.object(ImageFile.ImageFile, "load", side_effect=_DecodedError),
        pytest.raises(_DecodedError),
    ):
        open_upright(buffer.getvalue())


def _one_page_pdf(side: float) -> bytes:
    doc = pymupdf.open()
    doc.new_page(width=side, height=side)
    data = doc.tobytes()
    doc.close()
    return data


class _PixmapSpy:
    """Stands in for Page.get_pixmap: records the zoom, the page size and
    whether PyMuPDF's lock was held, then renders a thumbnail so nothing big
    is ever allocated."""

    def __init__(self) -> None:
        self.calls: list[tuple[float, float, float, bool]] = []
        self._real = pymupdf.Page.get_pixmap

    def method(self) -> Any:
        """A plain function, so it binds to the page like the real method."""

        def get_pixmap(page: Any, *args: Any, matrix: Any = None, **kwargs: Any) -> Any:
            self.calls.append(
                (matrix.a, page.rect.width, page.rect.height, document_images.PYMUPDF_LOCK.locked())
            )
            return self._real(page, matrix=pymupdf.Matrix(0.01, 0.01))

        return get_pixmap


async def _render_document(pdf: bytes, _tmp: Path) -> None:
    with patch.object(DocumentOCRService, "_ocr_image_bytes", new=AsyncMock(return_value="")):
        await DocumentOCRService().extract_text_from_bytes(pdf, is_pdf=True)


async def _render_window_sticker(pdf: bytes, tmp: Path) -> None:
    scan = tmp / "sticker.pdf"
    scan.write_bytes(pdf)
    with patch.object(WindowStickerOCRService, "_ocr_image_bytes", new=AsyncMock(return_value="")):
        await WindowStickerOCRService()._extract_text_from_pdf(str(scan))


async def _render_for_vision(pdf: bytes, _tmp: Path) -> None:
    to_images(pdf, "scan.pdf", "application/pdf")


RENDERERS = [
    pytest.param(_render_document, id="document"),
    pytest.param(_render_window_sticker, id="window_sticker"),
    pytest.param(_render_for_vision, id="vision"),
]


@pytest.mark.parametrize("render", RENDERERS)
async def test_a_huge_page_renders_within_the_pixel_budget(render: Any, tmp_path: Path):
    """A 200-inch page at 2x is 830 MP; it renders smaller, under the lock."""
    spy = _PixmapSpy()
    with patch.object(pymupdf.Page, "get_pixmap", new=spy.method()):
        await render(_one_page_pdf(14400), tmp_path)
    ((zoom, width, height, locked),) = spy.calls
    assert zoom < 2
    assert width * zoom * height * zoom <= document_images.MAX_OCR_PIXELS
    assert locked


def test_a_page_too_big_to_render_readably_is_skipped(
    caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    spy = _PixmapSpy()
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
        patch.object(pymupdf.Page, "get_pixmap", new=spy.method()),
    ):
        pages = document_images.render_pdf_pages(_one_page_pdf(100000), max_pages=5)
    assert pages == []
    assert spy.calls == []
    assert any("too big to render" in r.getMessage() for r in caplog.records)


def test_pages_past_the_cap_are_logged(caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly):
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
    ):
        pages = document_images.render_pdf_pages(_blank_pdf(7), max_pages=5)
    assert len(pages) == 5
    messages = [r.getMessage() for r in caplog.records]
    assert any("first 5 of 7" in m and "2 skipped" in m for m in messages), messages


def _text_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "\n".join(f"Policy line {n} for the lock test" for n in range(8)))
    data = doc.tobytes()
    doc.close()
    return data


async def _text_document(pdf: bytes, _tmp: Path) -> None:
    await DocumentOCRService().extract_text_from_bytes(pdf, is_pdf=True)


async def _text_window_sticker(pdf: bytes, tmp: Path) -> None:
    sticker = tmp / "sticker.pdf"
    sticker.write_bytes(pdf)
    await WindowStickerOCRService()._extract_text_from_pdf(str(sticker))


async def _text_layer_check(pdf: bytes, _tmp: Path) -> None:
    document_images.has_text_layer(pdf)


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(_text_document, id="document"),
        pytest.param(_text_window_sticker, id="window_sticker"),
        pytest.param(_text_layer_check, id="has_text_layer"),
    ],
)
async def test_text_layer_reads_hold_the_pymupdf_lock(read: Any, tmp_path: Path):
    held: list[bool] = []
    real = pymupdf.Page.get_text

    def _spy(page: Any, *args: Any, **kwargs: Any) -> Any:
        held.append(document_images.PYMUPDF_LOCK.locked())
        return real(page, *args, **kwargs)

    with patch.object(pymupdf.Page, "get_text", new=_spy):
        await read(_text_pdf(), tmp_path)
    assert held
    assert all(held)


def _numbered_pdf(pages: int) -> bytes:
    doc = pymupdf.open()
    for n in range(1, pages + 1):
        doc.new_page(width=300, height=300).insert_text((20, 40), f"marker page {n} end")
    data = doc.tobytes()
    doc.close()
    return data


def _count_get_text() -> tuple[list[int], Any]:
    calls: list[int] = []
    real = pymupdf.Page.get_text

    def _spy(page: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append(page.number)
        return real(page, *args, **kwargs)

    return calls, _spy


def test_a_text_read_stops_at_the_page_cap(
    caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    """Thousands of pages under the global lock would stall every other upload."""
    calls, spy = _count_get_text()
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
        patch.object(pymupdf.Page, "get_text", new=spy),
    ):
        text = document_images.pdf_text(_numbered_pdf(25))
    assert len(calls) == 20
    assert "marker page 20 end" in text
    assert "marker page 21 end" not in text
    assert any("first 20 of 25" in r.getMessage() for r in caplog.records)


def test_a_text_read_stops_at_the_character_cap(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    monkeypatch.setattr(document_images, "MAX_TEXT_PDF_CHARS", 30)
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
    ):
        text = document_images.pdf_text(_numbered_pdf(5))
    assert len(text) == 30
    assert any("30 characters" in r.getMessage() for r in caplog.records)


def test_the_text_layer_check_stops_at_the_page_cap():
    calls, spy = _count_get_text()
    with patch.object(pymupdf.Page, "get_text", new=spy):
        assert document_images.has_text_layer(_blank_pdf(25)) is False
    assert len(calls) == 20


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(lambda pdf: document_images.pdf_text(pdf), id="pdf_text"),
        pytest.param(lambda pdf: document_images.render_pdf_pages(pdf, max_pages=1), id="render"),
        pytest.param(lambda pdf: document_images.has_text_layer(pdf), id="has_text_layer"),
        pytest.param(lambda pdf: to_images(pdf, "scan.pdf", "application/pdf"), id="vision"),
    ],
)
def test_a_held_lock_fails_the_read_instead_of_hanging(read: Any, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(document_images, "PYMUPDF_LOCK_TIMEOUT_SECONDS", 0.05)
    assert document_images.PYMUPDF_LOCK.acquire(timeout=5)
    try:
        with pytest.raises(document_images.PdfBusyError):
            read(_blank_pdf(1))
    finally:
        document_images.PYMUPDF_LOCK.release()


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(
            lambda pdf, _tmp: DocumentOCRService().extract_text_from_bytes(pdf, is_pdf=True),
            id="document",
        ),
        pytest.param(
            lambda pdf, _tmp: DocumentOCRService()._ocr_pdf_bytes(pdf),
            id="document_scan",
        ),
    ],
)
async def test_the_busy_error_gets_past_the_ocr_service(
    read: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The service's catch-alls would turn it into "no text", and the next step
    would wait on the lock all over again."""
    monkeypatch.setattr(document_images, "PYMUPDF_LOCK_TIMEOUT_SECONDS", 0.05)
    assert document_images.PYMUPDF_LOCK.acquire(timeout=5)
    try:
        with pytest.raises(document_images.PdfBusyError):
            await read(_blank_pdf(1), tmp_path)
    finally:
        document_images.PYMUPDF_LOCK.release()


def test_a_page_just_under_the_budget_still_renders_under_it():
    """A 3605.55 pt square at 2x is 51,999,963 px on paper, but MuPDF rounds
    each side up to 7212, which is 52,012,944."""
    spy = _PixmapSpy()
    pdf = _one_page_pdf(3605.55)
    with patch.object(pymupdf.Page, "get_pixmap", new=spy.method()):
        document_images.render_pdf_pages(pdf, max_pages=1)
    ((zoom, width, height, _),) = spy.calls
    rendered = (pymupdf.Rect(0, 0, width, height) * pymupdf.Matrix(zoom, zoom)).irect
    assert rendered.width * rendered.height <= document_images.MAX_OCR_PIXELS


async def test_a_huge_photo_on_the_file_path_is_refused(tmp_path: Path):
    buffer = io.BytesIO()
    Image.new("1", (10000, 6000), 1).save(buffer, format="PNG")
    photo = tmp_path / "policy.png"
    photo.write_bytes(buffer.getvalue())
    with patch("pytesseract.image_to_string", return_value="text") as ocr:
        assert await DocumentOCRService()._extract_text_from_image(str(photo)) == ""
    ocr.assert_not_called()
