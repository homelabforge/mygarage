"""Helpers for tests of the PDF reader (``app.pdf_worker``, run through
``app.services.document_images``): hold its queue busy, fake a render, and
spot a patch of PyMuPDF the reader's process would never see."""

import threading
from collections.abc import Generator
from contextlib import contextmanager

import pymupdf
import pytest

from app import pdf_worker
from app.pdf_worker import RenderStats
from app.services import document_images


def drain_pymupdf_thread() -> None:
    """Wait for everything queued on the PDF reader's queue so far to finish."""
    document_images._PYMUPDF_POOL.submit(lambda: None).result(timeout=10)


@contextmanager
def pymupdf_busy(monkeypatch: pytest.MonkeyPatch, wait: float = 0.05) -> Generator[None]:
    """Another upload's job holds the reader's queue for the whole block;
    anything else gives up after `wait` seconds."""
    monkeypatch.setattr(document_images, "PDF_WAIT_SECONDS", wait)
    release = threading.Event()
    started = threading.Event()

    def _hold() -> None:
        started.set()
        release.wait(30)

    pool = document_images._PYMUPDF_POOL
    holder = pool.submit(_hold)
    assert started.wait(10), "the PDF reader's queue never picked up the holding job"
    try:
        yield
    finally:
        release.set()
        holder.result(timeout=30)
        drain_pymupdf_thread()


def rendered(pages: list[bytes], total: int = 1) -> Generator[bytes, None, RenderStats]:
    """What a fake ``app.pdf_worker.render_pages`` returns: ``pages``, sent one
    at a time, then the stats of a ``total``-page PDF."""
    yield from pages
    return RenderStats(total=total, too_big=[])


def _patchable() -> dict[str, object]:
    """What a test could patch on PyMuPDF's side of the reader, by name: every
    attribute of ``app.pdf_worker``, and every function, method and property
    of ``pymupdf`` and of each class it defines. Not its low-level
    ``pymupdf.mupdf`` bindings, nor a name first set after this import."""
    found: dict[str, object] = {
        f"app.pdf_worker.{name}": value
        for name, value in vars(pdf_worker).items()
        if not name.startswith("__")
    }
    owners: dict[str, object] = {"pymupdf": pymupdf}
    for name, value in vars(pymupdf).items():
        if isinstance(value, type) and value.__module__.startswith("pymupdf"):
            owners[f"pymupdf.{name}"] = value
    found |= {
        f"{owner}.{name}": value
        for owner, obj in owners.items()
        for name, value in vars(obj).items()
        if callable(value) or isinstance(value, staticmethod | classmethod | property)
    }
    return found


_ORIGINALS = _patchable()


def pymupdf_patches() -> list[str]:
    """What's patched on PyMuPDF's side of the reader right now: only a job run
    in the test's own process (``pdf_jobs_in_thread``) would see it."""
    now = _patchable()
    return sorted(name for name, value in _ORIGINALS.items() if now.get(name) is not value)
