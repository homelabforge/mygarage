"""Hold the PyMuPDF thread busy, so a test can see what a waiting upload gets."""

import threading
from collections.abc import Generator
from contextlib import contextmanager

import pytest

from app.services import document_images


def drain_pymupdf_thread() -> None:
    """Wait for everything queued on the PyMuPDF thread so far to finish."""
    document_images._PYMUPDF_POOL.submit(lambda: None).result(timeout=10)


@contextmanager
def pymupdf_busy(monkeypatch: pytest.MonkeyPatch, wait: float = 0.05) -> Generator[None]:
    """Another upload's job holds the thread for the whole block; anything
    else gives up after `wait` seconds."""
    monkeypatch.setattr(document_images, "PDF_WAIT_SECONDS", wait)
    release = threading.Event()
    started = threading.Event()

    def _hold() -> None:
        started.set()
        release.wait(30)

    pool = document_images._PYMUPDF_POOL
    holder = pool.submit(_hold)
    assert started.wait(10), "the PyMuPDF thread never picked up the holding job"
    try:
        yield
    finally:
        release.set()
        holder.result(timeout=30)
        drain_pymupdf_thread()
