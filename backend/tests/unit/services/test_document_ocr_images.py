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

from app.services import document_ocr
from app.services.document_images import open_upright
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


async def test_a_missing_tesseract_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    monkeypatch.setattr(document_ocr, "_missing_tesseract_logged", False)
    service = DocumentOCRService()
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
