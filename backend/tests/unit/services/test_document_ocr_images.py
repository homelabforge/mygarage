"""What Tesseract (or PaddleOCR) gets handed for an uploaded photo.

A phone stores a portrait shot sideways with an EXIF turn, and a screenshot
can be transparent. Both have to reach the OCR engine upright, RGB, on
white, or it reads nothing. HEIC has to open without leaning on some other
module having registered the codec first. And nothing an upload can name
(pixel count, page count, OCR time) is unbounded.
"""

from __future__ import annotations

import asyncio
import gc
import io
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pymupdf
import pytesseract
import pytest
from PIL import Image, ImageFile, UnidentifiedImageError

from app import pdf_worker
from app.services import document_images, document_ocr, read_budget
from app.services.document_images import PhotoTooLargeError, open_upright, to_images
from app.services.document_ocr import DocumentOCRService
from app.services.window_sticker_ocr import WindowStickerOCRService
from tests._logged import CaplogOnly, problems
from tests._pdf_bombs import nested_forms_pdf
from tests._pymupdf import drain_pymupdf_thread, pymupdf_busy, rendered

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


@pytest.mark.parametrize("service", SERVICES)
async def test_a_page_keeps_tesseracts_own_layout(service: type):
    # Window stickers, invoices and policies run in columns; only a receipt is one block.
    _, kwargs = await _handed_to_tesseract(_sideways_jpeg(), service)
    assert "--psm" not in kwargs.get("config", "")


async def test_a_receipt_is_read_as_one_block():
    seen: list[dict[str, Any]] = []

    def _capture(_image: Image.Image, *_a: Any, **kwargs: Any) -> dict[str, list[Any]]:
        seen.append(kwargs)
        return {
            "block_num": [1, 1],
            "par_num": [1, 1],
            "line_num": [1, 1],
            "text": ["C", "Loves"],
            "conf": [62, 94],
        }

    with patch("pytesseract.image_to_data", side_effect=_capture):
        text = await DocumentOCRService().extract_text_from_bytes(
            _sideways_jpeg(), is_pdf=False, single_column=True
        )
    # Read word by word so the logo's stray "C" can come off (test_receipt_stray_marks).
    assert text == "Loves"
    assert [kwargs["config"] for kwargs in seen] == ["--psm 6"]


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


class _Paddle:
    """Stands in for PaddleOCR: notes the array's shape and the thread it ran on."""

    def __init__(self) -> None:
        self.shapes: list[tuple[int, ...]] = []
        self.threads: list[threading.Thread] = []

    def ocr(self, array: Any, cls: bool = True) -> list[Any]:
        self.shapes.append(array.shape)
        self.threads.append(threading.current_thread())
        return [[[None, ("Progressive", 0.99)]]]


def _engine_ready(monkeypatch: pytest.MonkeyPatch, engine: Any) -> None:
    """The shared PaddleOCR engine is already built, and it's `engine`."""
    built: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    built.set_result(engine)
    monkeypatch.setattr(document_ocr, "_paddle_build", built)


@pytest.mark.parametrize("service_type", SERVICES)
async def test_paddleocr_gets_the_photo_upright_off_the_event_loop(
    service_type: type, monkeypatch: pytest.MonkeyPatch
):
    paddle = _Paddle()
    service = service_type()
    _engine_ready(monkeypatch, paddle)
    assert await service._paddleocr_extract_bytes(_sideways_jpeg()) == "Progressive"
    assert paddle.shapes == [(400, 200, 3)]
    # Seconds of CPU per page; on the loop it stalls every other request.
    assert paddle.threads and paddle.threads[0] is not threading.main_thread()


async def test_window_sticker_paddleocr_by_path_runs_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    photo = tmp_path / "sticker.jpg"
    photo.write_bytes(_sideways_jpeg())
    paddle = _Paddle()
    service = WindowStickerOCRService()
    _engine_ready(monkeypatch, paddle)
    assert await service._paddleocr_extract(str(photo)) == "Progressive"
    assert paddle.shapes == [(400, 200, 3)]
    assert paddle.threads and paddle.threads[0] is not threading.main_thread()


class _SlowPaddleModule:
    """Stands in for the ``paddleocr`` package: building the engine blocks
    for a second, as loading its models does, and is counted."""

    def __init__(self) -> None:
        self.built: list[threading.Thread] = []

    def PaddleOCR(self, **_kwargs: Any) -> _Paddle:  # noqa: N802 - the package's own name
        self.built.append(threading.current_thread())
        time.sleep(1.0)
        return _Paddle()


@pytest.fixture
def fresh_paddle(monkeypatch: pytest.MonkeyPatch) -> _SlowPaddleModule:
    """A fake ``paddleocr`` whose build blocks for a second, and no engine built yet."""
    fake = _SlowPaddleModule()
    monkeypatch.setitem(sys.modules, "paddleocr", fake)
    monkeypatch.setattr(document_ocr, "_paddle_build", None)
    return fake


def _call_paddle(service: Any, method: str, photo: Path) -> Any:
    if method == "_paddleocr_extract":
        return service._paddleocr_extract(str(photo))
    return service._paddleocr_extract_bytes(photo.read_bytes())


@pytest.mark.parametrize(
    ("service_type", "method"),
    [
        (DocumentOCRService, "_paddleocr_extract_bytes"),
        (WindowStickerOCRService, "_paddleocr_extract_bytes"),
        (WindowStickerOCRService, "_paddleocr_extract"),
    ],
)
async def test_building_paddleocr_doesnt_stall_the_event_loop(
    service_type: type, method: str, tmp_path: Path, fresh_paddle: _SlowPaddleModule
):
    """A read's deadline is delivered by the event loop; a second spent
    loading models on it would hold every request, and the 422, behind it."""
    fake = fresh_paddle
    photo = tmp_path / "sticker.jpg"
    photo.write_bytes(_sideways_jpeg())
    service = service_type()
    loop = asyncio.get_running_loop()

    task = asyncio.create_task(_call_paddle(service, method, photo))
    started = loop.time()
    await asyncio.sleep(0.05)
    assert loop.time() - started < 0.5
    assert await task == "Progressive"
    assert fake.built and fake.built[0] is not threading.main_thread()

    # Built once and kept, as before.
    assert await _call_paddle(service, method, photo) == "Progressive"
    assert len(fake.built) == 1


@pytest.mark.parametrize(
    ("service_type", "method"),
    [
        (DocumentOCRService, "_paddleocr_extract_bytes"),
        (WindowStickerOCRService, "_paddleocr_extract_bytes"),
        (WindowStickerOCRService, "_paddleocr_extract"),
    ],
)
async def test_two_first_reads_at_once_build_one_engine(
    service_type: type, method: str, tmp_path: Path, fresh_paddle: _SlowPaddleModule
):
    """The build runs in a thread, so a second read can arrive while it's
    loading; it waits for that engine instead of loading another."""
    fake = fresh_paddle
    photo = tmp_path / "sticker.jpg"
    photo.write_bytes(_sideways_jpeg())
    service = service_type()

    first, second = await asyncio.gather(
        _call_paddle(service, method, photo), _call_paddle(service, method, photo)
    )

    assert (first, second) == ("Progressive", "Progressive")
    assert len(fake.built) == 1


async def test_a_read_cancelled_mid_build_leaves_the_engine_for_the_next(
    fresh_paddle: _SlowPaddleModule,
):
    """A deadline can cancel the read that started the build; the build goes
    on, and the next read gets that engine instead of loading another."""
    first = asyncio.create_task(document_ocr.shared_paddleocr())
    await asyncio.sleep(0.1)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    engine = await document_ocr.shared_paddleocr()

    assert isinstance(engine, _Paddle)
    assert len(fresh_paddle.built) == 1


async def test_every_service_and_request_shares_one_engine(
    tmp_path: Path, fresh_paddle: _SlowPaddleModule
):
    """A window sticker service is made per request; the engine outlives it,
    and the policy and receipt OCR use the same one."""
    photo = tmp_path / "sticker.jpg"
    photo.write_bytes(_sideways_jpeg())
    for service, method in (
        (WindowStickerOCRService(), "_paddleocr_extract"),
        (WindowStickerOCRService(), "_paddleocr_extract_bytes"),
        (DocumentOCRService(), "_paddleocr_extract_bytes"),
    ):
        assert await _call_paddle(service, method, photo) == "Progressive"
    assert len(fresh_paddle.built) == 1


async def test_a_build_that_fails_is_tried_again(monkeypatch: pytest.MonkeyPatch):
    """A failed build isn't kept: the next read builds afresh."""
    attempts: list[int] = []

    class _FlakyPaddleModule:
        def PaddleOCR(self, **_kwargs: Any) -> _Paddle:  # noqa: N802 - the package's own name
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("model download failed")
            return _Paddle()

    monkeypatch.setitem(sys.modules, "paddleocr", _FlakyPaddleModule())
    monkeypatch.setattr(document_ocr, "_paddle_build", None)
    with pytest.raises(RuntimeError, match="model download failed"):
        await document_ocr.shared_paddleocr()
    assert isinstance(await document_ocr.shared_paddleocr(), _Paddle)
    assert len(attempts) == 2


class _OverlapCountingPaddle:
    """A shared engine that notes how many ``ocr`` calls run at once."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self.running = 0
        self.most = 0

    def ocr(self, _array: Any, cls: bool = True) -> list[Any]:
        with self._guard:
            self.running += 1
            self.most = max(self.most, self.running)
        time.sleep(0.2)
        with self._guard:
            self.running -= 1
        return [[[None, ("Progressive", 0.99)]]]


async def test_the_shared_engine_reads_one_page_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Paddle's inference isn't thread-safe, and a policy and a sticker read
    can reach the one engine at once."""
    engine = _OverlapCountingPaddle()
    _engine_ready(monkeypatch, engine)
    photo = tmp_path / "sticker.jpg"
    photo.write_bytes(_sideways_jpeg())

    texts = await asyncio.gather(
        _call_paddle(DocumentOCRService(), "_paddleocr_extract_bytes", photo),
        _call_paddle(WindowStickerOCRService(), "_paddleocr_extract_bytes", photo),
        _call_paddle(WindowStickerOCRService(), "_paddleocr_extract", photo),
    )

    assert texts == ["Progressive"] * 3
    assert engine.most == 1


async def test_a_failed_build_nobody_waited_for_reports_nothing(
    monkeypatch: pytest.MonkeyPatch,
):
    """Its only reader was cancelled by a deadline before the build failed;
    the failure mustn't surface later as an unretrieved task exception."""

    class _FailingPaddleModule:
        def PaddleOCR(self, **_kwargs: Any) -> _Paddle:  # noqa: N802 - the package's own name
            time.sleep(0.2)
            raise RuntimeError("model download failed")

    monkeypatch.setitem(sys.modules, "paddleocr", _FailingPaddleModule())
    monkeypatch.setattr(document_ocr, "_paddle_build", None)
    loop = asyncio.get_running_loop()
    reported: list[dict[str, Any]] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    try:
        reader = asyncio.create_task(document_ocr.shared_paddleocr())
        await asyncio.sleep(0.05)
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
        build = document_ocr._paddle_build
        assert build is not None
        await asyncio.wait({build})
        # Straight assignment: monkeypatch would hold on to the task for its undo.
        document_ocr._paddle_build = None
        del build, reader
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)
    # Only this test's failure counts: the gc sweep can also turn up a task
    # some earlier test left behind on the shared loop.
    ours = [
        context
        for context in reported
        if isinstance(context.get("exception"), RuntimeError)
        and str(context["exception"]) == "model download failed"
    ]
    assert ours == []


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


@pytest.fixture
def _fresh_languages(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(document_ocr, "_tesseract_lang", None)


@pytest.mark.parametrize(
    ("installed", "lang"),
    [
        (["eng", "fra", "osd"], "eng+fra"),
        (["eng", "osd"], "eng"),
        (["fra"], "fra"),
    ],
)
async def test_policy_photos_are_read_in_english_and_french(
    installed: list[str], lang: str, _fresh_languages: None
):
    """The French parser reads what Tesseract hands it, so French needs its
    pack. One that isn't installed is left out, not a failure on every photo."""
    with patch("pytesseract.get_languages", return_value=installed):
        _, kwargs = await _handed_to_tesseract(_sideways_jpeg())
    assert kwargs.get("lang") == lang


async def test_no_language_list_reads_english(_fresh_languages: None):
    with patch("pytesseract.get_languages", side_effect=pytesseract.TesseractNotFoundError()):
        _, kwargs = await _handed_to_tesseract(_sideways_jpeg())
    assert kwargs.get("lang") == "eng"


async def test_a_failed_language_list_is_asked_again(_fresh_languages: None):
    """A hiccup on the first photo mustn't leave French off until a restart."""
    answers = [RuntimeError("busy"), ["eng", "fra"]]

    def _list(**_k: Any) -> list[str]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    with patch("pytesseract.get_languages", side_effect=_list) as listing:
        assert await document_ocr.tesseract_languages() == "eng"
        assert await document_ocr.tesseract_languages() == "eng+fra"
        assert await document_ocr.tesseract_languages() == "eng+fra"
    assert listing.call_count == 2


async def test_the_language_list_runs_off_the_event_loop(_fresh_languages: None):
    threads: list[threading.Thread] = []

    def _list(**_k: Any) -> list[str]:
        threads.append(threading.current_thread())
        return ["eng"]

    with patch("pytesseract.get_languages", side_effect=_list):
        await document_ocr.tesseract_languages()
    assert threads and threads[0] is not threading.main_thread()


@pytest.mark.skipif(
    os.environ.get("MYGARAGE_REQUIRE_TESSERACT") != "1", reason="only the test image pins packs"
)
def test_the_test_image_ships_the_french_pack():
    assert {"eng", "fra"} <= set(pytesseract.get_languages(config=""))


def test_a_huge_png_is_refused_before_it_is_decoded():
    """60 MP of one-bit PNG is a few KB on the wire. It's refused off the
    header, never decoded."""
    buffer = io.BytesIO()
    Image.new("1", (10000, 6000), 1).save(buffer, format="PNG")
    with (
        patch.object(ImageFile.ImageFile, "load", side_effect=AssertionError("decoded")),
        pytest.raises(PhotoTooLargeError, match="too large"),
    ):
        open_upright(buffer.getvalue())


async def test_a_huge_photo_is_not_read_as_unreadable():
    """The OCR service hands the refusal up instead of reading it as no text,
    so the route can say "too large" rather than "try a clearer one"."""
    buffer = io.BytesIO()
    Image.new("1", (10000, 6000), 1).save(buffer, format="PNG")
    with patch("pytesseract.image_to_string", return_value="text") as ocr:
        with pytest.raises(PhotoTooLargeError):
            await DocumentOCRService()._ocr_image_bytes(buffer.getvalue())
    ocr.assert_not_called()


def test_a_tiff_is_not_opened():
    buffer = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(buffer, format="TIFF")
    with pytest.raises(UnidentifiedImageError):
        open_upright(buffer.getvalue())


def test_sixteen_bit_greyscale_keeps_its_ink():
    """A 16-bit greyscale scan (PNG opens it as I;16) is paper near 65535 and
    ink near 0. Converted straight to RGB everything over 255 clips to white,
    the ink included."""
    page = Image.new("I", (120, 60), 60000)
    page.paste(4000, (0, 0, 30, 30))
    buffer = io.BytesIO()
    page.convert("I;16").save(buffer, format="PNG")
    assert Image.open(io.BytesIO(buffer.getvalue())).mode == "I;16"
    image = open_upright(buffer.getvalue())
    assert image.mode == "RGB"
    assert _is_dark(image.getpixel((10, 10)))
    assert _is_light(image.getpixel((100, 50)))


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
    """Stands in for Page.get_pixmap: records the zoom and the page size, then
    renders a thumbnail so nothing big is ever allocated. Needs
    ``pdf_jobs_in_thread``, so the render runs where the patch is."""

    def __init__(self) -> None:
        self.calls: list[tuple[float, float, float]] = []
        self._real = pymupdf.Page.get_pixmap

    def method(self) -> Any:
        """A plain function, so it binds to the page like the real method."""

        def get_pixmap(page: Any, *args: Any, matrix: Any = None, **kwargs: Any) -> Any:
            self.calls.append((matrix.a, page.rect.width, page.rect.height))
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
    await to_images(pdf, "scan.pdf", "application/pdf")


RENDERERS = [
    pytest.param(_render_document, id="document"),
    pytest.param(_render_window_sticker, id="window_sticker"),
    pytest.param(_render_for_vision, id="vision"),
]


@pytest.mark.parametrize("render", RENDERERS)
async def test_a_huge_page_renders_within_the_pixel_budget(
    render: Any, tmp_path: Path, pdf_jobs_in_thread: None
):
    """A 200-inch page at 2x is 830 MP; it renders smaller."""
    spy = _PixmapSpy()
    with patch.object(pymupdf.Page, "get_pixmap", new=spy.method()):
        await render(_one_page_pdf(14400), tmp_path)
    ((zoom, width, height),) = spy.calls
    assert zoom < 2
    assert width * zoom * height * zoom <= document_images.MAX_OCR_PIXELS


async def test_a_page_too_big_to_render_readably_is_skipped(
    caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly, pdf_jobs_in_thread: None
):
    spy = _PixmapSpy()
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
        patch.object(pymupdf.Page, "get_pixmap", new=spy.method()),
    ):
        pages = await document_images.render_pdf_pages(_one_page_pdf(100000), max_pages=5)
    assert pages == []
    assert spy.calls == []
    assert any("too big to render" in r.getMessage() for r in caplog.records)


async def test_pages_past_the_cap_are_logged(
    caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
    ):
        pages = await document_images.render_pdf_pages(_blank_pdf(7), max_pages=5)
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


async def _window_sticker_scan(pdf: bytes, tmp: Path) -> None:
    scan = tmp / "sticker.pdf"
    scan.write_bytes(pdf)
    await WindowStickerOCRService()._ocr_pdf(str(scan))


async def _window_sticker_extract(pdf: bytes, tmp: Path) -> None:
    sticker = tmp / "sticker.pdf"
    sticker.write_bytes(pdf)
    await WindowStickerOCRService().extract_data_from_file(str(sticker))


async def _window_sticker_test(pdf: bytes, tmp: Path) -> None:
    sticker = tmp / "sticker.pdf"
    sticker.write_bytes(pdf)
    await WindowStickerOCRService().test_extraction(str(sticker))


async def _text_layer_check(pdf: bytes, _tmp: Path) -> None:
    await document_images.has_text_layer(pdf)


async def _layout(pdf: bytes, _tmp: Path) -> None:
    await document_images.pdf_layout_pages(pdf, max_pages=4)


async def _page_count(pdf: bytes, _tmp: Path) -> None:
    await document_images.pdf_page_count(pdf)


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(_text_document, id="document_text"),
        pytest.param(_text_window_sticker, id="window_sticker_text"),
        pytest.param(_text_layer_check, id="has_text_layer"),
        *RENDERERS,
        pytest.param(_layout, id="layout"),
        pytest.param(_page_count, id="page_count"),
    ],
)
async def test_pymupdf_never_runs_in_the_app(
    read: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """PyMuPDF holds the GIL for a whole call, so a slow page anywhere in the
    app's own process stops all of it. Every reader hands the file to the PDF
    reader's process instead: nothing of pymupdf runs here, on any thread."""
    pdf = _text_pdf()
    jobs: list[str] = []
    run_job = document_images._run_job

    def _counted(deadline: float, abandon: threading.Event, name: str, args: Any) -> Any:
        jobs.append(name)
        return run_job(deadline, abandon, name, args)

    monkeypatch.setattr(document_images, "_run_job", _counted)
    ran_here: list[str] = []

    def _watch(frame: Any, event: str, _arg: Any) -> None:
        code = frame.f_code
        # A finalizer of some earlier test's document isn't a read.
        if (
            event == "call"
            and f"{os.sep}pymupdf{os.sep}" in code.co_filename
            and code.co_name != "__del__"
        ):
            ran_here.append(code.co_qualname)

    gc.collect()
    threading.setprofile_all_threads(_watch)
    try:
        with patch.object(DocumentOCRService, "_ocr_image_bytes", new=AsyncMock(return_value="")):
            await read(pdf, tmp_path)
    finally:
        threading.setprofile_all_threads(None)
    assert jobs, "the read never went to the reader"
    assert ran_here == []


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


async def test_a_text_read_stops_at_the_page_cap(
    caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly, pdf_jobs_in_thread: None
):
    """Thousands of pages on the one PyMuPDF thread would stall every other upload."""
    calls, spy = _count_get_text()
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
        patch.object(pymupdf.Page, "get_text", new=spy),
    ):
        text = await document_images.pdf_text(_numbered_pdf(25))
    assert len(calls) == 20
    assert "marker page 20 end" in text
    assert "marker page 21 end" not in text
    assert any("first 20 of 25" in r.getMessage() for r in caplog.records)


async def test_a_text_read_stops_at_the_character_cap(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    monkeypatch.setattr(document_images, "MAX_TEXT_PDF_CHARS", 30)
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
    ):
        text = await document_images.pdf_text(_numbered_pdf(5))
    assert len(text) == 30
    assert any("30 characters" in r.getMessage() for r in caplog.records)


async def test_a_read_cut_short_by_characters_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    """The character cap stopped it after two pages, so the log says two and
    the character cap, not the page cap's twenty."""
    monkeypatch.setattr(document_images, "MAX_TEXT_PDF_CHARS", 30)
    with (
        caplog_only(document_images.__name__),
        caplog.at_level(logging.INFO, logger=document_images.__name__),
    ):
        await document_images.pdf_text(_numbered_pdf(25))
    messages = [r.getMessage() for r in caplog.records]
    assert any("first 2 of 25" in m and "character cap" in m for m in messages), messages
    assert not any("first 20 of" in m for m in messages), messages


async def test_the_text_layer_check_stops_at_the_page_cap(pdf_jobs_in_thread: None):
    calls, spy = _count_get_text()
    with patch.object(pymupdf.Page, "get_text", new=spy):
        assert await document_images.has_text_layer(_blank_pdf(25)) is False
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
async def test_a_busy_reader_fails_the_read_instead_of_hanging(
    read: Any, monkeypatch: pytest.MonkeyPatch
):
    with pymupdf_busy(monkeypatch), pytest.raises(document_images.PdfBusyError):
        await read(_blank_pdf(1))


async def test_a_waiting_read_takes_no_default_executor_thread(monkeypatch: pytest.MonkeyPatch):
    """Twenty uploads a minute each parked on a default-executor thread would
    starve backups, uploads and LLM calls. A waiting read costs no thread."""
    loop = asyncio.get_running_loop()
    default_jobs: list[Any] = []
    real = loop.run_in_executor

    def _spy(executor: Any, func: Any, *args: Any) -> Any:
        if executor is None:
            default_jobs.append(func)
        return real(executor, func, *args)

    with pymupdf_busy(monkeypatch, wait=0.2):
        monkeypatch.setattr(loop, "run_in_executor", _spy)
        with pytest.raises(document_images.PdfBusyError):
            await document_images.pdf_text(_numbered_pdf(1))
        monkeypatch.undo()
    assert default_jobs == []


async def test_a_read_that_gave_up_never_runs(
    monkeypatch: pytest.MonkeyPatch, pdf_jobs_in_thread: None
):
    """The request already got its 503, so its queued job is dropped instead
    of reading a PDF nobody is waiting for."""
    ran: list[bytes] = []
    monkeypatch.setattr(pdf_worker, "pdf_text", lambda pdf, *_limits: ran.append(pdf))
    with pymupdf_busy(monkeypatch), pytest.raises(document_images.PdfBusyError):
        await document_images.pdf_text(b"queued")
    drain_pymupdf_thread()
    assert ran == []


def test_the_wait_ends_before_cloudflare_gives_up():
    """Cloudflare's default 100 s proxy timeout drops the request; the 503 has
    to get there first."""
    assert document_images.PDF_WAIT_SECONDS == 45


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
        pytest.param(
            lambda pdf, _tmp: DocumentOCRService().test_insurance_extraction(file_bytes=pdf),
            id="insurance_test_parse",
        ),
        pytest.param(_text_window_sticker, id="window_sticker"),
        pytest.param(_window_sticker_scan, id="window_sticker_scan"),
        pytest.param(_window_sticker_extract, id="window_sticker_extract"),
        pytest.param(_window_sticker_test, id="window_sticker_test"),
    ],
)
async def test_the_busy_error_gets_past_the_ocr_service(
    read: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The services' catch-alls would turn it into "no text": a window sticker
    replacement then cleared the sticker on file, and the next step would only
    wait all over again."""
    with pymupdf_busy(monkeypatch), pytest.raises(document_images.PdfBusyError):
        await read(_blank_pdf(1), tmp_path)


async def test_a_page_just_under_the_budget_still_renders_under_it(pdf_jobs_in_thread: None):
    """A 3605.55 pt square at 2x is 51,999,963 px on paper, but MuPDF rounds
    each side up to 7212, which is 52,012,944."""
    spy = _PixmapSpy()
    pdf = _one_page_pdf(3605.55)
    with patch.object(pymupdf.Page, "get_pixmap", new=spy.method()):
        await document_images.render_pdf_pages(pdf, max_pages=1)
    ((zoom, width, height),) = spy.calls
    rendered = (pymupdf.Rect(0, 0, width, height) * pymupdf.Matrix(zoom, zoom)).irect
    assert rendered.width * rendered.height <= document_images.MAX_OCR_PIXELS


async def test_a_huge_photo_on_the_file_path_is_refused(tmp_path: Path):
    buffer = io.BytesIO()
    Image.new("1", (10000, 6000), 1).save(buffer, format="PNG")
    photo = tmp_path / "policy.png"
    photo.write_bytes(buffer.getvalue())
    with patch("pytesseract.image_to_string", return_value="text") as ocr:
        with pytest.raises(PhotoTooLargeError):
            await DocumentOCRService()._extract_text_from_image(str(photo))
    ocr.assert_not_called()


async def _scan_document(pdf: bytes, _tmp: Path) -> str:
    return await DocumentOCRService().extract_text_from_bytes(pdf, is_pdf=True)


async def _scan_window_sticker(pdf: bytes, tmp: Path) -> str:
    scan = tmp / "sticker.pdf"
    scan.write_bytes(pdf)
    return await WindowStickerOCRService()._ocr_pdf(str(scan))


@pytest.mark.parametrize(
    "scan",
    [
        pytest.param(_scan_document, id="document"),
        pytest.param(_scan_window_sticker, id="window_sticker"),
    ],
)
@pytest.mark.usefixtures("warm_pdf_reader")
async def test_a_slow_scan_stops_in_time_and_keeps_what_it_read(
    scan: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
):
    """Five pages at 60 s each would be five minutes, long past Cloudflare's
    default 100 s proxy timeout. The scan stops when its time is up, and each page only gets what's
    left. Scaled down: 2.5 s for the scan, 1 s a page."""
    monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 2.5)
    monkeypatch.setattr(document_ocr, "_tesseract_lang", "eng")
    timeouts: list[int] = []

    def _slow(image: Any, *_a: Any, timeout: int = 0, **_k: Any) -> str:
        timeouts.append(timeout)
        time.sleep(1)
        return f"page {len(timeouts)}"

    with (
        caplog_only(document_ocr.__name__),
        caplog.at_level(logging.INFO, logger=document_ocr.__name__),
        patch("pytesseract.image_to_string", side_effect=_slow),
    ):
        text = await scan(_blank_pdf(7), tmp_path)

    assert text == "page 1\npage 2"
    assert timeouts == [2, 1]
    assert any("after 2 of 5 scanned pages" in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("warm_pdf_reader")
async def test_a_caller_can_give_the_scan_less_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog_only: CaplogOnly
):
    """The policy read with AI on keeps the model's share of the budget by
    handing the OCR a shorter clock. Scaled down: 2.5 s instead of 10 s."""
    monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 10.0)
    monkeypatch.setattr(document_ocr, "_tesseract_lang", "eng")
    timeouts: list[int] = []

    def _slow(image: Any, *_a: Any, timeout: int = 0, **_k: Any) -> str:
        timeouts.append(timeout)
        time.sleep(1)
        return f"page {len(timeouts)}"

    with (
        caplog_only(document_ocr.__name__),
        patch("pytesseract.image_to_string", side_effect=_slow),
    ):
        text = await DocumentOCRService().extract_text_from_bytes(
            _blank_pdf(7), is_pdf=True, ocr_seconds=2.5
        )

    assert text == "page 1\npage 2"
    assert timeouts == [2, 1]


async def _read_window_sticker_pdf(pdf: bytes, tmp: Path) -> str:
    sticker = tmp / "sticker.pdf"
    sticker.write_bytes(pdf)
    return await WindowStickerOCRService()._extract_text_from_pdf(str(sticker))


def _png_page() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.parametrize(
    "scan",
    [
        pytest.param(_scan_document, id="document"),
        pytest.param(_read_window_sticker_pdf, id="window_sticker"),
    ],
)
async def test_one_clock_covers_the_text_read_render_and_ocr(
    scan: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pdf_jobs_in_thread: None
):
    """The text read and the render come out of the same budget as the OCR, so a
    slow one leaves less for Tesseract instead of adding to the total. Scaled
    down: 3.5 s in all, each step 1 s, so one page fits."""
    monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 3.5)
    monkeypatch.setattr(document_ocr, "_tesseract_lang", "eng")

    def _slow_text(_pdf: bytes, *_limits: Any) -> pdf_worker.TextRead:
        time.sleep(1)
        return pdf_worker.TextRead(text="", read=1, total=1, stopped_by="", cut=False)

    def _slow_render(_pdf: bytes, max_pages: int, *_limits: Any) -> Any:
        time.sleep(1)
        return rendered([_png_page()] * max_pages)

    reads: list[int] = []

    def _slow_ocr(_image: Any, *_a: Any, timeout: int = 0, **_k: Any) -> str:
        reads.append(timeout)
        time.sleep(1)
        return "page"

    monkeypatch.setattr(pdf_worker, "pdf_text", _slow_text)
    monkeypatch.setattr(pdf_worker, "render_pages", _slow_render)
    began = time.monotonic()
    with patch("pytesseract.image_to_string", side_effect=_slow_ocr):
        text = await scan(_blank_pdf(1), tmp_path)
    took = time.monotonic() - began

    assert took < 3.8, took
    assert reads == [1]
    assert text == "page"


@pytest.mark.parametrize(
    "scan",
    [
        pytest.param(_scan_document, id="document"),
        pytest.param(_read_window_sticker_pdf, id="window_sticker"),
    ],
)
async def test_a_render_that_outlasts_the_budget_gives_up_in_time(
    scan: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pdf_jobs_in_thread: None
):
    """The render's wait is cut to what's left, not a fresh 45 s. Nobody else
    held the reader, so that's this scan's time running out, not a busy reader:
    it reads as nothing instead of a 503."""
    monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 2.0)
    ran: list[bool] = []

    def _slow_render(_pdf: bytes, *_limits: Any) -> Any:
        ran.append(True)
        time.sleep(4)
        return rendered([])

    monkeypatch.setattr(pdf_worker, "render_pages", _slow_render)
    began = time.monotonic()
    try:
        assert await scan(_blank_pdf(1), tmp_path) == ""
        assert time.monotonic() - began < 2.6
    finally:
        drain_pymupdf_thread()
    # A fake the render can't call fails at once, and "" in time proves nothing.
    assert ran == [True]


async def test_a_job_the_reader_never_got_to_is_busy(monkeypatch: pytest.MonkeyPatch):
    """Held by another upload the whole wait: that's the 503 case."""
    with pymupdf_busy(monkeypatch, wait=5.0), pytest.raises(document_images.PdfBusyError):
        await document_images.pdf_text(_blank_pdf(1), wait=0.2)


async def test_a_job_that_ran_out_of_its_own_time_is_not_busy():
    """The reader was free and got to the file; the file just took longer than
    the caller had left. Retrying later wouldn't help, so it's no 503."""
    with pytest.raises(document_images.PdfOutOfTimeError) as raised:
        await document_images.pdf_text(nested_forms_pdf(7), wait=1.0)
    assert not isinstance(raised.value, document_images.PdfBusyError)


async def test_the_vision_render_running_out_of_time_is_read_timed_out(
    monkeypatch: pytest.MonkeyPatch,
):
    """Not "not a readable PDF": the route's own 422 read_timed_out says what happened."""
    monkeypatch.setattr(document_images, "PDF_WAIT_SECONDS", 1.0)
    with pytest.raises(read_budget.ReadTimedOutError):
        await to_images(nested_forms_pdf(7), "scan.pdf", "application/pdf")


@pytest.mark.parametrize(
    "scan",
    [
        pytest.param(_scan_document, id="document"),
        pytest.param(_read_window_sticker_pdf, id="window_sticker"),
    ],
)
async def test_a_text_read_that_runs_out_of_time_reads_as_nothing(
    scan: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The text layer read is this file's own work too, so running out of the
    scan's time there isn't a busy reader either."""
    monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 1.0)
    began = time.monotonic()
    assert await scan(nested_forms_pdf(7), tmp_path) == ""
    assert time.monotonic() - began < 1.6


def _slow_tesseract(seconds: float, timeouts: list[int]) -> Any:
    """A Tesseract that takes ``seconds`` a page and keeps to the timeout it's given."""

    def _read(_image: Any, *_a: Any, timeout: int = 0, **_k: Any) -> str:
        timeouts.append(timeout)
        if timeout and timeout < seconds:
            time.sleep(timeout)
            raise RuntimeError("Tesseract process timeout")
        time.sleep(seconds)
        return f"page {len(timeouts)}"

    return _read


@pytest.mark.usefixtures("warm_pdf_reader")
async def test_a_scan_the_clock_cut_short_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog_only: CaplogOnly
):
    """Scaled down: 2.5 s for the scan, 1 s a page, five pages. Two get read,
    and the caller is told the rest weren't."""
    monkeypatch.setattr(document_ocr, "_tesseract_lang", "eng")
    timeouts: list[int] = []
    with (
        caplog_only(document_ocr.__name__),
        patch("pytesseract.image_to_string", side_effect=_slow_tesseract(1, timeouts)),
    ):
        read = await DocumentOCRService().read_pdf(_blank_pdf(5), ocr_seconds=2.5)

    assert read.text == "page 1\npage 2"
    assert read.cut_short is True


async def test_a_scan_read_to_the_end_isnt_cut_short(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(document_ocr, "_tesseract_lang", "eng")
    with patch("pytesseract.image_to_string", return_value="page"):
        read = await DocumentOCRService().read_pdf(_blank_pdf(2), ocr_seconds=10)
    assert read.text == "page\npage"
    assert read.cut_short is False


@pytest.mark.usefixtures("warm_pdf_reader")
async def test_a_last_page_cut_by_the_clock_still_counts_as_cut_short(
    monkeypatch: pytest.MonkeyPatch, caplog_only: CaplogOnly
):
    """No page is left over to skip, but the one Tesseract was stopped on wasn't read."""
    monkeypatch.setattr(document_ocr, "_tesseract_lang", "eng")
    timeouts: list[int] = []
    with (
        caplog_only(document_ocr.__name__),
        patch("pytesseract.image_to_string", side_effect=_slow_tesseract(3, timeouts)),
    ):
        read = await DocumentOCRService().read_pdf(_blank_pdf(1), ocr_seconds=1.5)
    assert timeouts == [1]
    assert (read.text, read.cut_short) == ("", True)


async def test_a_render_that_ran_out_of_time_is_cut_short(
    monkeypatch: pytest.MonkeyPatch, pdf_jobs_in_thread: None
):
    monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 1.5)

    def _slow_render(_pdf: bytes, *_limits: Any) -> Any:
        time.sleep(3)
        return rendered([])

    monkeypatch.setattr(pdf_worker, "render_pages", _slow_render)
    try:
        read = await DocumentOCRService().read_pdf(_blank_pdf(1))
    finally:
        drain_pymupdf_thread()
    assert (read.text, read.cut_short) == ("", True)


@pytest.mark.parametrize(
    ("scan", "logger_name"),
    [
        pytest.param(_scan_document, document_ocr.__name__, id="document"),
        pytest.param(_scan_window_sticker, "app.services.window_sticker_ocr", id="window_sticker"),
    ],
)
@pytest.mark.usefixtures("warm_pdf_reader")
async def test_a_page_the_clock_stopped_isnt_logged_as_an_error(
    scan: Any,
    logger_name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
):
    """A planned stop: an INFO line, not "Error OCR-ing image bytes"."""
    monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 1.5)
    monkeypatch.setattr(document_ocr, "_tesseract_lang", "eng")
    timeouts: list[int] = []
    with (
        caplog_only(document_ocr.__name__, logger_name),
        caplog.at_level(logging.INFO),
        patch("pytesseract.image_to_string", side_effect=_slow_tesseract(3, timeouts)),
    ):
        assert await scan(_blank_pdf(1), tmp_path) == ""

    assert timeouts == [1]
    assert problems(caplog, document_ocr.__name__) == []
    assert problems(caplog, logger_name) == []
    assert any("out of time" in r.getMessage() for r in caplog.records)


class _SlowPaddleEngine:
    """A built PaddleOCR engine that takes ``seconds`` a page."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.pages = 0
        self.threads: list[str] = []

    def ocr(self, _array: Any, cls: bool = True) -> list[Any]:
        self.threads.append(threading.current_thread().name)
        time.sleep(self.seconds)
        self.pages += 1
        return [[[None, (f"paddle {self.pages}", 0.99)]]]


@pytest.fixture
def paddle_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(document_ocr, "PADDLEOCR_ENABLED", True)
    monkeypatch.setattr("app.services.window_sticker_ocr.PADDLEOCR_ENABLED", True)
    monkeypatch.setattr(document_ocr, "_tesseract_lang", "eng")


@pytest.mark.parametrize(
    "scan",
    [
        pytest.param(_scan_document, id="document"),
        pytest.param(_scan_window_sticker, id="window_sticker"),
    ],
)
@pytest.mark.usefixtures("warm_pdf_reader")
async def test_a_paddle_page_past_the_clock_keeps_what_was_read(
    scan: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    paddle_on: None,
    caplog_only: CaplogOnly,
):
    """A page Paddle is still chewing on when the time runs out is given up,
    and the pages already read stay. Tesseract doesn't get another go at it
    on time the scan no longer has."""
    monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 2.5)

    class _FirstFastThenStuck(_SlowPaddleEngine):
        def ocr(self, _array: Any, cls: bool = True) -> list[Any]:
            self.seconds = 0.2 if self.pages == 0 else 5.0
            return super().ocr(_array, cls)

    engine = _FirstFastThenStuck(0.2)
    _engine_ready(monkeypatch, engine)
    began = time.monotonic()
    with (
        caplog_only(document_ocr.__name__, "app.services.window_sticker_ocr"),
        patch("pytesseract.image_to_string", return_value="tesseract") as tesseract,
    ):
        text = await scan(_blank_pdf(5), tmp_path)
    took = time.monotonic() - began
    _drain_paddle()

    assert text == "paddle 1"
    assert took < 3.4, took
    tesseract.assert_not_called()


async def test_a_paddle_read_waiting_its_turn_takes_no_default_executor_thread(
    monkeypatch: pytest.MonkeyPatch, paddle_on: None
):
    """Waiting on the one engine used to park a default-executor thread on a lock."""
    engine = _SlowPaddleEngine(0.3)
    _engine_ready(monkeypatch, engine)
    loop = asyncio.get_running_loop()
    default_jobs: list[Any] = []
    real = loop.run_in_executor

    def _spy(executor: Any, func: Any, *args: Any) -> Any:
        if executor is None:
            default_jobs.append(getattr(func, "__name__", repr(func)))
        return real(executor, func, *args)

    monkeypatch.setattr(loop, "run_in_executor", _spy)
    image = await asyncio.to_thread(open_upright, _sideways_jpeg())
    default_jobs.clear()
    results = await asyncio.gather(
        *(document_ocr.run_paddleocr(engine, image, timeout=5) for _ in range(3))
    )
    monkeypatch.undo()

    assert len(results) == 3
    assert default_jobs == []
    assert all(name.startswith("paddleocr") for name in engine.threads)


def _drain_paddle() -> None:
    """Wait for anything still running on the Paddle thread."""
    document_ocr._PADDLE_POOL.submit(lambda: None).result(timeout=10)


async def test_with_its_full_wait_used_a_busy_reader_is_still_busy_before_the_model(
    monkeypatch: pytest.MonkeyPatch,
):
    """The vision read would only wait all over again, past the read's budget,
    so a render that waited the whole turn stays a 503 even with the model next."""
    with pymupdf_busy(monkeypatch, wait=0.2), pytest.raises(document_images.PdfBusyError):
        await document_ocr.ocr_rendered_pdf(
            _blank_pdf(1), AsyncMock(return_value="text"), time.monotonic(), 30.0, vision_next=True
        )
