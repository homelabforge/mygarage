"""What Tesseract (or PaddleOCR) gets handed for an uploaded photo.

A phone stores a portrait shot sideways with an EXIF turn, and a screenshot
can be transparent. Both have to reach the OCR engine upright, RGB, on
white, or it reads nothing. HEIC has to open without leaning on some other
module having registered the codec first.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from PIL import Image

from app.services.document_ocr import DocumentOCRService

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


async def _handed_to_tesseract(data: bytes) -> Image.Image:
    seen: list[Image.Image] = []

    def _capture(image: Image.Image, *_a: Any, **_k: Any) -> str:
        seen.append(image.copy())
        return "text"

    with patch("pytesseract.image_to_string", side_effect=_capture):
        assert await DocumentOCRService()._ocr_image_bytes(data) == "text"
    (image,) = seen
    return image


async def test_a_sideways_phone_photo_reaches_tesseract_upright():
    image = await _handed_to_tesseract(_sideways_jpeg())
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
    image = await _handed_to_tesseract(buffer.getvalue())
    assert image.mode == "RGB"
    assert _is_dark(image.getpixel((10, 10)))
    # Transparent black would read as a black page; it has to be white.
    assert _is_light(image.getpixel((100, 50)))


async def test_paddleocr_gets_the_photo_upright():
    shapes: list[tuple[int, ...]] = []

    class _Paddle:
        def ocr(self, array: Any, cls: bool = True) -> list[Any]:
            shapes.append(array.shape)
            return [[[None, ("Progressive", 0.99)]]]

    service = DocumentOCRService()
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
