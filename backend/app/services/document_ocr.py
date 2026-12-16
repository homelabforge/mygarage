"""Unified Document OCR and extraction service.

This service handles text extraction from various document types using OCR
and routes to the appropriate parser based on document type.
"""

import asyncio
import logging
import os
import subprocess
import time
import unicodedata
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytesseract

# open_upright's module registers the HEIC codec on import, so photos open here
# without counting on some route having imported it first.
from app.services import document_images
from app.services.document_images import (
    PHOTO_FORMATS,
    PdfBusyError,
    PdfOutOfTimeError,
    PhotoTooLargeError,
    open_upright,
    pdf_text,
    render_pdf_pages,
)
from app.services.document_parsers import (
    DocumentParserRegistry,
    DocumentType,
    get_parser_for_document,
)

logger = logging.getLogger(__name__)

# Check if PaddleOCR is enabled
PADDLEOCR_ENABLED = os.getenv("ENABLE_PADDLEOCR", "false").lower() == "true"

#: Tesseract gets this long per image; a page it chews on longer reads as nothing.
TESSERACT_TIMEOUT_SECONDS = 60
#: A receipt is one column of lines. Tesseract's own page layout split a fuel
#: app's receipt (white strip on a dark frame) into regions and dropped the
#: right-hand figures, so receipts are read as one block of text instead.
SINGLE_COLUMN_CONFIG = "--psm 6"
#: Below this Tesseract isn't sure of a word. At --psm 6 the Loves heart reads
#: as a lone "C" at 62, so a lone letter or mark this unsure at a line's edge
#: is a logo, not text. Real words go lower ("You" 55), so only lone ones go.
STRAY_MARK_CONFIDENCE = 70
#: Pages of a scanned PDF that get OCR'd. The declarations (insurer, policy
#: number, term, a page or so per vehicle) come first; past five it's the
#: policy wording, and each page costs Tesseract a few seconds.
MAX_OCR_PDF_PAGES = 5
#: How long reading a PDF that might be a scan gets, all of it: the text
#: layer, the render and the OCR, PyMuPDF waits included. It bounds the OCR
#: phase only; pages past it are skipped and what was read is used.
SCAN_OCR_SECONDS = 60.0
#: The languages the policy parsers read: English and French. A pack that isn't
#: installed is left out instead of failing every read.
OCR_LANGUAGES = ("eng", "fra")

_missing_tesseract_logged = False


@dataclass(frozen=True)
class ScanText:
    """What a PDF read got, and whether the scan's clock stopped it before
    every page it meant to read was read."""

    text: str
    cut_short: bool = False


class OcrTimeoutError(RuntimeError):
    """An OCR engine ran out of the time one page was given."""


def tesseract_timed_out(exc: BaseException) -> bool:
    """pytesseract's own timeout, which it raises as a bare RuntimeError."""
    return type(exc) is RuntimeError and str(exc) == "Tesseract process timeout"


def _stray_mark(word: str, conf: float) -> bool:
    """A lone letter or mark (©, ®, ♥) Tesseract isn't sure of. Digits,
    currency and punctuation are receipt text, so they never count."""
    if len(word) != 1 or conf >= STRAY_MARK_CONFIDENCE:
        return False
    category = unicodedata.category(word)
    return category.startswith("L") or category == "So"


def receipt_text_from_words(data: dict[str, list[Any]]) -> str:
    """A receipt's lines from Tesseract's words (image_to_data), minus a stray
    mark at either end of a line, which is a logo, not text. Paragraphs get a
    blank line between them like image_to_string gives."""
    lines: dict[tuple[int, int, int], list[tuple[str, float]]] = {}
    for block, par, line, text, conf in zip(
        data["block_num"],
        data["par_num"],
        data["line_num"],
        data["text"],
        data["conf"],
        strict=True,
    ):
        word = str(text).strip()
        if word:
            lines.setdefault((block, par, line), []).append((word, conf))
    out: list[str] = []
    last_par: tuple[int, int] | None = None
    for (block, par, _line), words in lines.items():
        if words and _stray_mark(*words[0]):
            words.pop(0)
        if words and _stray_mark(*words[-1]):
            words.pop()
        if not words:
            continue
        if last_par is not None and (block, par) != last_par:
            out.append("")
        last_par = (block, par)
        out.append(" ".join(word for word, _ in words))
    return "\n".join(out)


def log_missing_tesseract() -> None:
    """Say it once, for both OCR services: without the binary every photo and
    scan reads as unreadable."""
    global _missing_tesseract_logged
    if not _missing_tesseract_logged:
        _missing_tesseract_logged = True
        logger.error(
            "Tesseract isn't installed, so photos and scanned PDFs (insurance policies, "
            "window stickers) can't be read offline. Install tesseract-ocr."
        )


_tesseract_lang: str | None = None


async def tesseract_languages() -> str:
    """The installed ``OCR_LANGUAGES`` as Tesseract's ``lang``. Asking runs the
    binary, so it's done off the loop, and only a good answer is kept."""
    global _tesseract_lang
    if _tesseract_lang is None:
        try:
            installed = set(await asyncio.to_thread(pytesseract.get_languages, config=""))
        except Exception as e:  # noqa: BLE001 - read English this time, ask again next time
            logger.info("Couldn't list Tesseract's languages: %s", e)
            return "eng"
        _tesseract_lang = "+".join(lang for lang in OCR_LANGUAGES if lang in installed) or "eng"
    return _tesseract_lang


def scan_time_left(started: float, seconds: float | None = None) -> float:
    """Seconds left of ``seconds`` (``SCAN_OCR_SECONDS`` when not given) for a
    PDF read that began at ``started``."""
    return started + (SCAN_OCR_SECONDS if seconds is None else seconds) - time.monotonic()


async def ocr_rendered_pdf(
    pdf_bytes: bytes,
    read: Callable[[bytes, int], Awaitable[str]],
    started: float,
    seconds: float | None = None,
    *,
    vision_next: bool = False,
) -> ScanText:
    """Render a scan's first pages and OCR them, all inside the time left of
    ``seconds`` (``SCAN_OCR_SECONDS`` when not given) since ``started``.

    ``vision_next`` says a vision read follows a cut-short scan. Its render waits
    the full ``PDF_WAIT_SECONDS``, so a reader still busy when this render's
    shorter wait ends is a cut-short scan, not PdfBusyError.
    """
    if scan_time_left(started, seconds) < 1:
        logger.info("Skipped OCR of a scanned PDF: its text read used up the time")
        return ScanText("", cut_short=True)
    wait = scan_time_left(started, seconds)
    try:
        pages = await render_pdf_pages(pdf_bytes, max_pages=MAX_OCR_PDF_PAGES, wait=wait)
    except PdfOutOfTimeError:
        logger.info("Skipped OCR of a scanned PDF: rendering it ran out of time")
        return ScanText("", cut_short=True)
    except PdfBusyError:
        # The busy render never started, so it's dropped and the vision one won't queue behind it.
        if not vision_next or wait >= document_images.PDF_WAIT_SECONDS:
            raise
        logger.info("Skipped OCR of a scanned PDF: the reader was busy, so the model reads it")
        return ScanText("", cut_short=True)
    return await read_scanned_pages(pages, read, started, seconds)


async def read_scanned_pages(
    pages: list[bytes],
    read: Callable[[bytes, int], Awaitable[str]],
    started: float,
    seconds: float | None = None,
) -> ScanText:
    """OCR rendered pages in order until the scan's time runs out. `read` gets
    each page and the seconds it may spend on it, and raises OcrTimeoutError
    when the page doesn't fit them. Either way the result says it was cut short."""
    texts: list[str] = []
    cut_short = False
    for index, page in enumerate(pages):
        left = scan_time_left(started, seconds)
        if left < 1:
            logger.info("Stopped OCR after %d of %d scanned pages: out of time", index, len(pages))
            cut_short = True
            break
        # Tesseract takes whole seconds; left is at least 1 here.
        allowed = min(TESSERACT_TIMEOUT_SECONDS, int(left))
        try:
            text = await read(page, allowed)
        except OcrTimeoutError:
            # A planned stop, not a failure: the page didn't fit its time.
            logger.info(
                "Gave up OCR of scanned page %d of %d: out of time after %d s",
                index + 1,
                len(pages),
                allowed,
            )
            cut_short = True
            continue
        if text:
            texts.append(text)
    return ScanText("\n".join(texts), cut_short)


def build_paddleocr() -> Any:
    """A PaddleOCR engine. Loading its models takes seconds, so callers run
    this in a thread, never on the event loop."""
    from paddleocr import PaddleOCR  # pyright: ignore[reportMissingImports]  # optional dep

    return PaddleOCR(use_angle_cls=True, lang="en", show_log=False)


#: The one PaddleOCR build every OCR service shares, done or in flight.
_paddle_build: asyncio.Task[Any] | None = None


def _note_build_failure(task: asyncio.Task[Any]) -> None:
    """Read a failed build's exception, so a build whose readers were all
    cancelled doesn't warn about it at garbage collection."""
    if not task.cancelled():
        task.exception()


async def shared_paddleocr() -> Any:
    """The PaddleOCR engine, built once for every OCR service and request.

    The build is a task of its own and readers wait on it through a shield, so
    a read cancelled by its deadline leaves the build running for the next one.
    A build that failed is started again.
    """
    global _paddle_build
    build = _paddle_build
    if build is None or (build.done() and (build.cancelled() or build.exception() is not None)):
        build = asyncio.ensure_future(asyncio.to_thread(build_paddleocr))
        build.add_done_callback(_note_build_failure)
        _paddle_build = build
    return await asyncio.shield(build)


#: Paddle's inference isn't thread-safe and every read shares the one engine,
#: so it all runs on this one thread. Reads waiting their turn queue here
#: instead of each holding a default-executor thread.
_PADDLE_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="paddleocr")


async def run_paddleocr(engine: Any, image: Any, timeout: float = TESSERACT_TIMEOUT_SECONDS) -> Any:
    """``engine.ocr`` on the Paddle thread, one call at a time, inside
    ``timeout`` seconds counting the wait for the thread. Past that it's
    OcrTimeoutError: a call still queued never runs, one already running
    finishes on its own."""
    job = _PADDLE_POOL.submit(engine.ocr, image, cls=True)
    try:
        return await asyncio.wait_for(asyncio.wrap_future(job), timeout)
    except TimeoutError as exc:
        job.cancel()
        raise OcrTimeoutError(f"PaddleOCR took longer than {timeout:g} s") from exc


class DocumentOCRService:
    """Unified service for extracting data from documents using OCR."""

    def __init__(self):
        """Initialize the OCR service."""
        self.supported_formats = {".pdf", ".jpg", ".jpeg", ".png"}

    async def extract_insurance_data(
        self,
        file_path: str | None = None,
        file_bytes: bytes | None = None,
        target_vin: str | None = None,
        provider_hint: str | None = None,
    ) -> dict[str, Any]:
        """
        Extract insurance data from a document.

        Args:
            file_path: Path to the document file
            file_bytes: Raw bytes of the document (alternative to file_path)
            target_vin: Optional VIN to extract vehicle-specific data
            provider_hint: Optional hint for which provider parser to use

        Returns:
            Dictionary containing extracted insurance data
        """
        # Extract text from document
        if file_path:
            text = await self._extract_text_from_file(file_path)
        elif file_bytes:
            text = await self.extract_text_from_bytes(file_bytes)
        else:
            raise ValueError("Either file_path or file_bytes must be provided")

        return self.parse_insurance_text(text, target_vin=target_vin, provider_hint=provider_hint)

    @staticmethod
    def parse_insurance_text(
        text: str | None,
        *,
        target_vin: str | None = None,
        provider_hint: str | None = None,
    ) -> dict[str, Any]:
        """Read insurance data off text already extracted (#211: the document
        reader hands over a PDF's text layer; `extract_insurance_data` the
        text it pulled itself)."""
        if not text or len(text.strip()) < 30:
            logger.warning("Insufficient text extracted from document")
            return {
                "success": False,
                "error": "Could not extract text from document",
                "raw_text": text,
            }

        # Get appropriate parser
        parser = get_parser_for_document(
            DocumentType.INSURANCE,
            text,
            provider_hint=provider_hint,
        )

        # Parse the document
        try:
            # parse_document, not parse: the standard coverage read lives on
            # the insurance base class and serves every provider.
            data = parser.parse_document(text, target_vin=target_vin)
            result = data.to_dict()
            result["success"] = True
            result["validation_warnings"] = data.get_validation_warnings()
            return result
        except Exception as e:
            logger.error("Error parsing insurance document: %s", e)
            return {
                "success": False,
                "error": str(e),
                "raw_text": text,
            }

    async def test_insurance_extraction(
        self,
        file_path: str | None = None,
        file_bytes: bytes | None = None,
        target_vin: str | None = None,
        provider_hint: str | None = None,
    ) -> dict[str, Any]:
        """
        Test extraction without saving - returns full debug info.

        Args:
            file_path: Path to the document file
            file_bytes: Raw bytes of the document
            target_vin: Optional VIN for vehicle-specific extraction
            provider_hint: Optional provider hint

        Returns:
            Dictionary with extraction results and debug info
        """
        result: dict[str, Any] = {
            "success": False,
            "parser_name": None,
            "provider_detected": None,
            "raw_text": None,
            "extracted_data": None,
            "validation_warnings": [],
            "error": None,
        }

        try:
            # Extract text
            if file_path:
                text = await self._extract_text_from_file(file_path)
            elif file_bytes:
                text = await self.extract_text_from_bytes(file_bytes)
            else:
                raise ValueError("Either file_path or file_bytes must be provided")

            result["raw_text"] = text

            if not text or len(text.strip()) < 30:
                result["error"] = "Insufficient text extracted from document"
                return result

            # Get parser
            parser = get_parser_for_document(
                DocumentType.INSURANCE,
                text,
                provider_hint=provider_hint,
            )

            result["parser_name"] = parser.PARSER_NAME
            result["provider_detected"] = getattr(parser, "PROVIDER_NAME", None)

            # Parse (parse_document so the debug view shows the same
            # coverages the real import would attach).
            data = parser.parse_document(text, target_vin=target_vin)
            result["extracted_data"] = data.to_dict()
            result["validation_warnings"] = data.get_validation_warnings()
            result["success"] = True

        except PdfBusyError:
            raise
        except Exception as e:
            logger.error("Test extraction failed: %s", e)
            result["error"] = str(e)

        return result

    async def _extract_text_from_file(self, file_path: str) -> str:
        """Extract text from a file based on its type."""
        path = Path(file_path)

        if not path.exists():
            raise FileNotFoundError(f"Document file not found: {file_path}")

        if path.suffix.lower() not in self.supported_formats:
            raise ValueError(f"Unsupported file format: {path.suffix}")

        if path.suffix.lower() == ".pdf":
            return await self._extract_text_from_pdf(file_path)
        else:
            return await self._extract_text_from_image(file_path)

    async def extract_text_from_bytes(
        self,
        file_bytes: bytes,
        is_pdf: bool = True,
        *,
        image_formats: tuple[str, ...] = PHOTO_FORMATS,
        ocr_seconds: float | None = None,
        single_column: bool = False,
    ) -> str:
        """Extract text from raw bytes. Public: the receipt parser needs it.
        `image_formats` are the Pillow formats a non-PDF may be. `ocr_seconds`
        bounds a scanned PDF's render and OCR, counted from the start of the
        read (``SCAN_OCR_SECONDS`` when not given); the text read keeps the
        full clock. `single_column` reads a photo as one block of lines (a
        receipt); a PDF keeps the page layout."""
        if is_pdf:
            return (await self.read_pdf(file_bytes, ocr_seconds=ocr_seconds)).text
        else:
            return await self._ocr_image_bytes(
                file_bytes, image_formats, single_column=single_column
            )

    async def _extract_text_from_pdf(self, file_path: str) -> str:
        """Extract text from a PDF file using PyMuPDF."""
        try:
            pdf_bytes = await asyncio.to_thread(Path(file_path).read_bytes)
        except OSError as e:
            logger.error("Error extracting text from PDF: %s", e)
            return ""
        return (await self.read_pdf(pdf_bytes)).text

    async def read_pdf(
        self, pdf_bytes: bytes, *, ocr_seconds: float | None = None, vision_next: bool = False
    ) -> ScanText:
        """A PDF's text layer, or its scan OCR'd, and whether the scan's clock
        cut that short. `ocr_seconds` is as for ``extract_text_from_bytes``;
        `vision_next` as for ``ocr_rendered_pdf``."""
        # One clock for the text read, the render and the OCR.
        started = time.monotonic()
        try:
            full_text = await pdf_text(pdf_bytes, wait=scan_time_left(started))

            # If PDF has minimal text, OCR it
            if len(full_text.strip()) < 100:
                logger.info("PDF appears to be scanned, attempting OCR")
                return await self._ocr_pdf_bytes(
                    pdf_bytes, started, ocr_seconds, vision_next=vision_next
                )

            return ScanText(full_text)

        except PdfBusyError:
            # Not "no text": the next step would only wait on the lock again.
            raise
        except PdfOutOfTimeError:
            logger.info("Gave up reading a PDF's text layer: out of time")
            return ScanText("", cut_short=True)
        except ImportError:
            logger.error("PyMuPDF not installed - cannot extract text from PDF")
            return ScanText("")
        except Exception as e:
            logger.error("Error extracting text from PDF bytes: %s", e)
            return ScanText("")

    async def _ocr_pdf_bytes(
        self,
        pdf_bytes: bytes,
        started: float | None = None,
        ocr_seconds: float | None = None,
        *,
        vision_next: bool = False,
    ) -> ScanText:
        """OCR a PDF from bytes, its first ``MAX_OCR_PDF_PAGES`` pages, inside the
        time left of ``ocr_seconds`` since ``started`` (now, if not given)."""
        try:
            return await ocr_rendered_pdf(
                pdf_bytes,
                lambda page, seconds: self._ocr_image_bytes(page, timeout=seconds, scan_page=True),
                time.monotonic() if started is None else started,
                ocr_seconds,
                vision_next=vision_next,
            )
        except PdfBusyError:
            raise
        except Exception as e:
            logger.error("Error OCR-ing PDF bytes: %s", e)
            return ScanText("")

    async def _extract_text_from_image(self, file_path: str) -> str:
        """Extract text from an image file using OCR."""
        # Same road as an upload: turned upright, inside the pixel budget, timed.
        try:
            img_bytes = await asyncio.to_thread(Path(file_path).read_bytes)
        except OSError as e:
            logger.error("Error extracting text from image: %s", e)
            return ""
        return await self._ocr_image_bytes(img_bytes)

    async def _ocr_image_bytes(
        self,
        img_bytes: bytes,
        formats: tuple[str, ...] = PHOTO_FORMATS,
        timeout: int = TESSERACT_TIMEOUT_SECONDS,
        *,
        scan_page: bool = False,
        single_column: bool = False,
    ) -> str:
        """OCR image from bytes in about ``timeout`` seconds. For a page of a
        scan (``scan_page``) running out of them is OcrTimeoutError, so the
        scan can tell a page it gave up on from a blank one. `single_column`
        has Tesseract read it as one block (``SINGLE_COLUMN_CONFIG``)."""
        began = time.monotonic()
        if PADDLEOCR_ENABLED:
            try:
                text = await self._paddleocr_extract_bytes(img_bytes, formats, timeout=timeout)
                if text:
                    return text
            except PhotoTooLargeError:
                raise
            except OcrTimeoutError:
                if scan_page:
                    # The page's time is gone; Tesseract would only run past it.
                    raise
                logger.warning("PaddleOCR gave up on an image after %d s", timeout)
            except Exception as e:
                logger.warning("PaddleOCR bytes failed: %s", e)
            # What Paddle spent comes out of Tesseract's share.
            timeout = max(1, int(timeout - (time.monotonic() - began)))

        # Fallback to Tesseract (offload CPU-intensive OCR to thread pool)
        try:
            # A phone photo is stored sideways with an EXIF turn; Tesseract reads it upright.
            image = await asyncio.to_thread(open_upright, img_bytes, formats)
            lang = await tesseract_languages()
            if single_column:
                # Word by word, so a logo's stray mark can come off its line.
                words = await asyncio.to_thread(
                    pytesseract.image_to_data,
                    image,
                    lang=lang,
                    config=SINGLE_COLUMN_CONFIG,
                    timeout=timeout,
                    output_type=pytesseract.Output.DICT,
                )
                # Output.DICT always gives a dict; the stub types every output kind.
                return receipt_text_from_words(cast(dict[str, list[Any]], words))
            return str(
                await asyncio.to_thread(
                    pytesseract.image_to_string, image, lang=lang, config="", timeout=timeout
                )
            )
        except PhotoTooLargeError:
            # Not "unreadable": the route says what's wrong with it.
            raise
        except pytesseract.TesseractNotFoundError:
            log_missing_tesseract()
            return ""
        except Exception as e:
            if tesseract_timed_out(e):
                if scan_page:
                    raise OcrTimeoutError(f"Tesseract took longer than {timeout} s") from e
                logger.warning("Tesseract gave up on an image after %d s", timeout)
                return ""
            logger.error("Error OCR-ing image bytes: %s", e)
            return ""

    async def _paddleocr_extract_bytes(
        self,
        img_bytes: bytes,
        formats: tuple[str, ...] = PHOTO_FORMATS,
        *,
        timeout: float = TESSERACT_TIMEOUT_SECONDS,
    ) -> str:
        """Extract text from image bytes using PaddleOCR, inside ``timeout``
        seconds (OcrTimeoutError past them)."""
        try:
            import numpy as np

            paddle = await shared_paddleocr()

            img_array = np.array(await asyncio.to_thread(open_upright, img_bytes, formats))

            # Seconds of CPU per page, so it runs off the event loop.
            result = await run_paddleocr(paddle, img_array, timeout)

            lines = []
            for line in result:
                if line:
                    for word_info in line:
                        if word_info and len(word_info) > 1:
                            text = word_info[1][0]
                            lines.append(text)

            return "\n".join(lines)

        except PhotoTooLargeError, OcrTimeoutError:
            raise
        except Exception as e:
            logger.error("PaddleOCR bytes extraction failed: %s", e)
            return ""

    @staticmethod
    def list_available_insurance_parsers() -> list[dict[str, Any]]:
        """List all available insurance parsers."""
        return DocumentParserRegistry.list_insurance_parsers()

    @staticmethod
    def get_ocr_status() -> dict[str, Any]:
        """Get OCR engine status."""
        status = {
            "pymupdf_available": False,
            "tesseract_available": False,
            "paddleocr_enabled": PADDLEOCR_ENABLED,
            "paddleocr_available": False,
        }

        try:
            import pymupdf  # noqa: F401  # pyright: ignore[reportUnusedImport]  # availability probe

            status["pymupdf_available"] = True
        except ImportError:
            pass  # PyMuPDF is optional - status remains False if not installed

        try:
            import pytesseract

            # The wrapper imports fine without the engine, so ask the binary.
            # cached=True reuses a good answer; a failed probe is not cached.
            pytesseract.get_tesseract_version(cached=True)  # pyright: ignore[reportCallIssue]  # the run_once wrapper takes cached
            status["tesseract_available"] = True
        except ImportError, OSError, subprocess.CalledProcessError:
            pass  # No pytesseract, or no working tesseract binary on PATH

        if PADDLEOCR_ENABLED:
            try:
                from paddleocr import PaddleOCR  # noqa: F401  # pyright: ignore[reportMissingImports, reportUnusedImport]  # optional dep, availability probe

                status["paddleocr_available"] = True
            except ImportError:
                pass  # PaddleOCR is optional - status remains False if not installed

        return status


# Singleton instance
document_ocr_service = DocumentOCRService()
