"""PyMuPDF runs in a process of its own, the PDF reader, which the app kills.

PyMuPDF holds the GIL for a whole call, so on a thread a slow page froze
every request, MQTT ingest and the scheduler until it returned, and no wait
could cut it short. A couple of kilobytes of nested forms make a page that
takes minutes (``tests/_pdf_bombs.py``). These tests use real PDFs on the real
reader: the old tests faked a slow job with ``time.sleep``, which lets go of
the GIL and hid all of it.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import os
import pickle
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pymupdf
import pytest
from starlette.testclient import TestClient

from app import main as app_main
from app import pdf_worker
from app.config import settings
from app.services import (
    auth,
    document_images,
    post_commit,
    session_repair,
    settings_init,
    settings_secrets,
)
from app.services.document_images import PdfBusyError, PdfOutOfTimeError, PdfUnreadableError
from app.services.telegram_poller import telegram_poller
from app.tasks import livelink_tasks, scheduled
from tests._logged import CaplogOnly
from tests._pdf_bombs import nested_forms_pdf, type3_glyph_pdf
from tests._pymupdf import drain_pymupdf_thread, pymupdf_patches

#: About 10^7 draws: seconds to minutes a pass, far past any wait below.
BOMB_DEPTH = 7

BOMBS = [
    pytest.param(nested_forms_pdf, id="nested_forms"),
    pytest.param(type3_glyph_pdf, id="type3_glyph"),
]

BACKEND = Path(__file__).resolve().parents[3]


def _plain_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "An ordinary page with a line of text on it.")
    data = doc.tobytes()
    doc.close()
    return data


def _bomb() -> bytes:
    return nested_forms_pdf(BOMB_DEPTH)


async def _max_loop_lag(work: asyncio.Future[object] | asyncio.Task[object]) -> float:
    """The longest the event loop went without running a 10 ms heartbeat
    while ``work`` ran."""
    lags: list[float] = []
    while not work.done():
        began = time.perf_counter()
        await asyncio.sleep(0.01)
        lags.append(time.perf_counter() - began - 0.01)
    return max(lags, default=0.0)


def _reader_pid() -> int | None:
    reader = document_images._reader
    return None if reader is None else reader.proc.pid


async def _until_reading() -> int:
    """The reader's pid, once it's deep in the job just sent."""
    began = time.monotonic()
    while (pid := _reader_pid()) is None:
        assert time.monotonic() - began < 5, "the reader never started"
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.3)
    return pid


def _dead(pid: int) -> bool:
    """Gone, or a zombie nobody has collected yet."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return True
    return stat.rsplit(")", 1)[1].split()[0] == "Z"


def _reaped(pid: int) -> bool:
    """Gone and collected: no zombie left for this process to wait on."""
    return not Path(f"/proc/{pid}").exists()


async def _until(check: Any, seconds: float) -> bool:
    began = time.monotonic()
    while not check():
        if time.monotonic() - began > seconds:
            return False
        await asyncio.sleep(0.02)
    return True


@pytest.mark.parametrize("bomb", BOMBS)
async def test_a_slow_pdf_never_stalls_the_event_loop(bomb):
    work = asyncio.ensure_future(document_images.pdf_text(bomb(BOMB_DEPTH), wait=1.0))
    lag = await _max_loop_lag(work)
    with pytest.raises(PdfOutOfTimeError):
        await work
    assert lag < 0.5, f"the event loop stalled {lag:.2f} s"


@pytest.mark.parametrize("bomb", BOMBS)
async def test_a_slow_pdf_stops_at_its_wait_and_the_next_one_reads(bomb):
    began = time.monotonic()
    work = asyncio.ensure_future(document_images.pdf_text(bomb(BOMB_DEPTH), wait=1.0))
    pid = await _until_reading()
    with pytest.raises(PdfOutOfTimeError):
        await work
    assert time.monotonic() - began < 1.5
    # Killed and collected, not left chewing on it.
    assert _reaped(pid)

    began = time.monotonic()
    assert "ordinary page" in await document_images.pdf_text(_plain_pdf(), wait=5.0)
    assert time.monotonic() - began < 1.5


async def test_a_read_queued_behind_a_slow_pdf_is_busy_at_its_own_wait():
    slow = asyncio.ensure_future(document_images.pdf_text(_bomb(), wait=3.0))
    await _until_reading()
    began = time.monotonic()
    with pytest.raises(PdfBusyError):
        await document_images.pdf_text(_plain_pdf(), wait=0.5)
    assert time.monotonic() - began < 1.0
    with pytest.raises(PdfOutOfTimeError):
        await slow


async def test_a_read_whose_caller_left_is_killed():
    """The request went away (the client hung up): its job stops then, not at
    its wait. How it ended is nobody's business, so asyncio has nothing to
    log as an exception never retrieved."""
    loop = asyncio.get_running_loop()
    logged: list[str] = []
    handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: logged.append(context["message"]))
    try:
        work = asyncio.ensure_future(document_images.pdf_text(_bomb(), wait=30.0))
        pid = await _until_reading()
        work.cancel()
        with suppress(asyncio.CancelledError):
            await work
        assert await _until(lambda: _reaped(pid), 0.5)
        del work
        await asyncio.to_thread(drain_pymupdf_thread)
        for _ in range(3):
            await asyncio.sleep(0)
        gc.collect()
    finally:
        loop.set_exception_handler(handler)
    assert logged == []


async def test_a_reader_that_dies_mid_job_is_unreadable_and_replaced(
    caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    """A crash or the memory cap: that file is unreadable, and the next one
    gets a new reader."""
    work = asyncio.ensure_future(document_images.pdf_text(_bomb(), wait=30.0))
    pid = await _until_reading()
    with caplog_only(document_images.__name__):
        os.kill(pid, signal.SIGKILL)
        with pytest.raises(PdfUnreadableError):
            await work
    assert _reaped(pid)
    assert any("exit -9" in r.getMessage() for r in caplog.records)

    assert "ordinary page" in await document_images.pdf_text(_plain_pdf(), wait=5.0)
    assert _reader_pid() not in (None, pid)


async def test_a_reader_that_died_idle_is_replaced_before_the_next_file(
    caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    """Killed between files (the OOM killer, say): the next file gets a new
    reader, not the dead one's broken pipe."""
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1
    pid = _reader_pid()
    assert pid is not None
    os.kill(pid, signal.SIGKILL)
    assert await _until(lambda: _dead(pid), 1.0)
    with caplog_only(document_images.__name__):
        assert "ordinary page" in await document_images.pdf_text(_plain_pdf(), wait=5.0)
    assert _reader_pid() not in (None, pid)
    assert _reaped(pid)
    assert any("had stopped (exit -9)" in r.getMessage() for r in caplog.records)


async def test_a_reply_cut_off_on_our_side_never_reaches_the_next_job(
    monkeypatch: pytest.MonkeyPatch,
):
    """No memory for a reply, say: the rest of it on the socket would be the
    next file's answer, so that reader goes."""
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1
    pid = _reader_pid()
    real = document_images._Channel.recv
    failed: list[bool] = []

    def _fails_once(self: document_images._Channel, *args: Any) -> bytearray:
        if not failed:
            failed.append(True)
            raise MemoryError
        return real(self, *args)

    monkeypatch.setattr(document_images._Channel, "recv", _fails_once)
    with pytest.raises(MemoryError):
        await document_images.pdf_page_count(_plain_pdf(), wait=5.0)
    monkeypatch.undo()
    with pytest.raises(PdfUnreadableError):
        await document_images.pdf_text(b"%PDF-1.7 and then nothing", wait=5.0)
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1
    assert _reader_pid() not in (None, pid)


async def test_a_broken_file_is_unreadable_and_the_reader_carries_on():
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1
    pid = _reader_pid()
    with pytest.raises(PdfUnreadableError):
        await document_images.pdf_text(b"%PDF-1.7 and then nothing", wait=5.0)
    assert "ordinary page" in await document_images.pdf_text(_plain_pdf(), wait=5.0)
    assert _reader_pid() == pid


@pytest.mark.parametrize("name", ["main", "run", "_serve", "os", "pickle"])
async def test_the_reader_runs_only_its_own_jobs(name: str):
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1
    pid = _reader_pid()
    with pytest.raises(PdfUnreadableError, match="No such PDF job"):
        await document_images._on_pymupdf_thread(5.0, name)
    assert _reader_pid() == pid


async def test_the_reader_has_a_memory_cap():
    _, info = await document_images._on_pymupdf_thread(5.0, "ping")
    limits = Path(f"/proc/{info['pid']}/limits").read_text().splitlines()
    (line,) = [line for line in limits if line.startswith("Max address space")]
    assert line.split()[3] == str(document_images.PDF_READER_MEMORY)


async def test_the_reader_loads_nothing_of_the_app_but_itself():
    """Importing the app would read or write its secret key and load SQLAlchemy
    and hundreds of modules, for nothing."""
    _, info = await document_images._on_pymupdf_thread(5.0, "ping")
    assert Path(info["file"]).resolve() == Path(pdf_worker.__file__).resolve()
    assert info["pid"] == _reader_pid() != os.getpid()
    assert (info["app_config"], info["sqlalchemy"]) == (False, False)
    assert info["dies_with_app"] is (sys.platform == "linux")


async def test_shutdown_kills_the_running_job_and_the_queued_one():
    """A shutting-down app answers 503 to both, and leaves no reader behind."""
    running = asyncio.ensure_future(document_images.pdf_text(_bomb(), wait=30.0))
    pid = await _until_reading()
    queued = asyncio.ensure_future(document_images.pdf_text(_plain_pdf(), wait=30.0))
    await asyncio.sleep(0.05)
    began = time.monotonic()
    await document_images.shutdown_pdf_worker()
    assert time.monotonic() - began < 1.0
    for job in (running, queued):
        with pytest.raises(PdfBusyError):
            await job
    assert _reaped(pid)
    assert document_images._reader is None

    assert "ordinary page" in await document_images.pdf_text(_plain_pdf(), wait=5.0)
    assert _reader_pid() not in (None, pid)


async def test_a_shutdown_that_outwaits_its_queue_still_cleans_up(
    caplog: pytest.LogCaptureFixture, caplog_only: CaplogOnly
):
    """Its wait runs out with the queue still busy: the clean-up stays queued,
    and once it has run, files read again."""
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1
    pid = _reader_pid()
    assert pid is not None
    release = threading.Event()
    holder = document_images._PYMUPDF_POOL.submit(release.wait, 10)
    with caplog_only(document_images.__name__):
        await document_images.shutdown_pdf_worker(timeout=0.2)
    assert any("didn't empty" in r.getMessage() for r in caplog.records)
    release.set()
    await asyncio.wrap_future(holder)
    await asyncio.to_thread(drain_pymupdf_thread)
    assert _reaped(pid)
    assert document_images._closing is False
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1


def _no_reader() -> None:
    """Drop the reader an earlier test left, so a test sees its own start."""
    document_images._PYMUPDF_POOL.submit(document_images._drop_reader).result(timeout=10)
    assert _reader_pid() is None


async def test_a_job_during_shutdown_starts_no_reader(monkeypatch: pytest.MonkeyPatch):
    """Busy at once: no reader started only to be killed, which would hold up
    the shutdown by a start per queued job."""
    await asyncio.to_thread(_no_reader)
    spawned: list[bool] = []
    real = document_images._spawn

    def _counted() -> document_images._Reader:
        spawned.append(True)
        return real()

    monkeypatch.setattr(document_images, "_spawn", _counted)
    monkeypatch.setattr(document_images, "_closing", True)
    with pytest.raises(PdfBusyError):
        await document_images.pdf_page_count(_plain_pdf(), wait=5.0)
    assert spawned == []


async def test_a_shutdown_that_begins_while_a_reader_starts_gets_it_too(
    monkeypatch: pytest.MonkeyPatch,
):
    """Too late for the shutdown to see, too soon to have a job: it's killed
    there, and the job is busy like the rest."""
    await asyncio.to_thread(_no_reader)
    started: list[int] = []
    real = document_images._spawn

    def _shutdown_meanwhile() -> document_images._Reader:
        reader = real()
        started.append(reader.proc.pid)
        monkeypatch.setattr(document_images, "_closing", True)
        return reader

    monkeypatch.setattr(document_images, "_spawn", _shutdown_meanwhile)
    with pytest.raises(PdfBusyError):
        await document_images.pdf_page_count(_plain_pdf(), wait=5.0)
    (pid,) = started
    assert _reaped(pid)
    assert document_images._reader is None


def _stub_startup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The app starts against nothing; only the PDF reader is real."""
    for name in ("data_dir", "attachments_dir", "photos_dir", "documents_dir"):
        monkeypatch.setattr(settings, name, tmp_path / name)

    async def _nothing(*_args: object, **_kwargs: object) -> None:
        return None

    async def _local(_db: object) -> str:
        return "local"

    async def _no_sweep(_db: object) -> settings_secrets.SweepReport:
        return settings_secrets.SweepReport()

    async def _no_repair(_db: object) -> int:
        return 0

    monkeypatch.setattr(app_main, "init_db", _nothing)
    monkeypatch.setattr(settings_init, "initialize_default_settings", _nothing)
    monkeypatch.setattr(auth, "get_auth_mode", _local)
    monkeypatch.setattr(settings_secrets, "sweep_secret_settings", _no_sweep)
    monkeypatch.setattr(session_repair, "recompute_pending_sessions", _no_repair)
    monkeypatch.setattr(scheduled, "start_scheduler", lambda: None)
    monkeypatch.setattr(scheduled, "stop_scheduler", lambda: None)
    monkeypatch.setattr(livelink_tasks, "start_mqtt_subscriber", _nothing)
    monkeypatch.setattr(livelink_tasks, "stop_mqtt_subscriber", _nothing)
    monkeypatch.setattr(telegram_poller, "start", _nothing)
    monkeypatch.setattr(telegram_poller, "stop", _nothing)
    monkeypatch.setattr(post_commit, "shutdown", _nothing)


@pytest.mark.parametrize("maintenance", [False, True], ids=["normal", "maintenance_mode"])
def test_the_app_starts_the_reader_and_takes_it_down_with_it(
    maintenance: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """Started with the app, so the first upload doesn't wait for it; gone
    when the app stops, maintenance mode's early exit included. A file after
    that still reads: the next job starts another."""
    _stub_startup(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "maintenance_mode", maintenance)
    _no_reader()
    with TestClient(app_main.app):
        drain_pymupdf_thread()
        pid = _reader_pid()
        assert pid is not None
    assert _reaped(pid)
    assert document_images._reader is None

    job = document_images._PYMUPDF_POOL.submit(
        document_images._run_job,
        time.monotonic() + 5,
        threading.Event(),
        "page_count",
        (_plain_pdf(),),
    )
    assert job.result(timeout=10) == ([], 1)


def test_a_start_that_fails_after_the_reader_takes_it_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The app never comes up, and the reader it started goes with it."""
    _stub_startup(monkeypatch, tmp_path)
    _no_reader()
    started: list[int | None] = []

    def _broken_scheduler() -> None:
        drain_pymupdf_thread()
        started.append(_reader_pid())
        raise RuntimeError("the scheduler didn't start")

    monkeypatch.setattr(scheduled, "start_scheduler", _broken_scheduler)
    with pytest.raises(RuntimeError, match="scheduler"), TestClient(app_main.app):
        pass
    (pid,) = started
    assert pid is not None
    assert _reaped(pid)
    assert document_images._reader is None


async def test_an_app_that_stops_on_an_error_takes_the_reader_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """The server stops the app with an error (or cancels it), not by its
    shutdown: the reader still goes."""
    _stub_startup(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "maintenance_mode", True)
    await asyncio.to_thread(_no_reader)
    pid: int | None = None
    with pytest.raises(RuntimeError, match="server"):
        async with app_main.lifespan(app_main.app):
            await asyncio.to_thread(drain_pymupdf_thread)
            pid = _reader_pid()
            raise RuntimeError("the server stopped")
    assert pid is not None
    assert _reaped(pid)
    assert document_images._reader is None


def _pair() -> tuple[document_images._Channel, socket.socket]:
    ours, theirs = socket.socketpair()
    return document_images._Channel(ours), theirs


async def test_a_reply_that_stalls_halfway_ends_at_the_deadline():
    channel, peer = _pair()
    with peer:
        peer.sendall(pdf_worker.HEADER.pack(100) + b"x" * 10)
        began = time.monotonic()
        with pytest.raises(document_images._StopError):
            channel.recv(began + 0.3, threading.Event(), 1000)
        assert 0.3 <= time.monotonic() - began < 0.5
    channel.close()


async def test_a_peer_that_stops_reading_ends_the_send_at_the_deadline():
    channel, peer = _pair()
    with peer:
        began = time.monotonic()
        with pytest.raises(document_images._StopError):
            channel.send(b"x" * 8_000_000, began + 0.3, threading.Event())
        assert 0.3 <= time.monotonic() - began < 0.5
    channel.close()


async def test_a_large_request_reaches_a_reader_still_starting_up():
    """A big upload sent to a reader still importing PyMuPDF waits for it to
    start reading instead of failing on the first slice that times out."""
    channel, peer = _pair()
    payload = os.urandom(8_000_000)
    got = bytearray()

    def _late_reader() -> None:
        time.sleep(0.4)
        peer.settimeout(5)
        while len(got) < len(payload) + pdf_worker.HEADER.size:
            got.extend(peer.recv(1 << 20))

    reader = threading.Thread(target=_late_reader, daemon=True)
    reader.start()
    channel.send(payload, time.monotonic() + 5, threading.Event())
    reader.join(5)
    assert bytes(got) == pdf_worker.HEADER.pack(len(payload)) + payload
    channel.close()
    peer.close()


async def test_a_reader_that_closes_mid_frame_is_broken():
    channel, peer = _pair()
    peer.sendall(pdf_worker.HEADER.pack(100) + b"x" * 10)
    peer.close()
    with pytest.raises(document_images._BrokenError):
        channel.recv(time.monotonic() + 5, threading.Event(), 1000)
    channel.close()


async def test_a_frame_over_the_cap_is_refused_off_its_length():
    """Before anything is allocated: 2^62 bytes would be a MemoryError."""
    channel, peer = _pair()
    with peer:
        peer.sendall(pdf_worker.HEADER.pack(2**62))
        with pytest.raises(document_images._BrokenError, match="over the 1000 byte cap"):
            channel.recv(time.monotonic() + 5, threading.Event(), 1000)
    channel.close()


async def test_a_caller_that_left_ends_the_wait():
    channel, peer = _pair()
    abandon = threading.Event()
    threading.Timer(0.2, abandon.set).start()
    with peer:
        began = time.monotonic()
        with pytest.raises(document_images._StopError):
            channel.recv(began + 30, abandon, 1000)
        assert time.monotonic() - began < 0.5
    channel.close()


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(("ok", os.system), id="a_function"),
        pytest.param(("ok", subprocess.Popen), id="a_class"),
        pytest.param(("weird", 1), id="no_such_reply"),
        pytest.param(("page", "not bytes"), id="a_page_of_text"),
        pytest.param(["ok"], id="a_list"),
    ],
)
def test_a_reply_the_reader_never_sends_is_refused(reply: Any):
    """The reader parses uploads, so a reply naming any other class (pickle
    would import and call it) or of the wrong shape is a broken reader."""
    with pytest.raises(document_images._BrokenError):
        document_images._decode(bytearray(pickle.dumps(reply)))


def test_a_layout_reply_comes_through():
    page = pdf_worker.LayoutPage("text", (pdf_worker.PageImage((1, 2, 3), (0, 0, 1, 1)),), 2.0)
    layout = pdf_worker.PdfLayout([page], 3)
    assert document_images._decode(bytearray(pickle.dumps(("ok", layout)))) == ("ok", layout)


async def test_a_layout_comes_back_as_its_own_types():
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Water Pump  795.50")
    page.insert_image(pymupdf.Rect(100, 100, 200, 200), stream=_png())
    pdf = doc.tobytes()
    doc.close()
    layout = await document_images.pdf_layout_pages(pdf, max_pages=1, wait=5.0)
    assert type(layout) is pdf_worker.PdfLayout
    assert type(layout.pages[0]) is pdf_worker.LayoutPage
    assert [type(image) for image in layout.pages[0].images] == [pdf_worker.PageImage]
    assert layout.page_count == 1


def _png() -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), False)
    pix.clear_with(200)
    return pix.tobytes("png")


async def test_a_page_over_the_reply_cap_is_unreadable_and_the_reader_carries_on(
    monkeypatch: pytest.MonkeyPatch,
):
    """The reader refuses to send it, ends the job there, and is ready for
    the next one: no stray page arrives with it."""
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1
    pid = _reader_pid()
    monkeypatch.setattr(document_images, "MAX_REPLY_BYTES", 1000)
    with pytest.raises(PdfUnreadableError, match="byte cap"):
        await document_images.render_pdf_pages(_plain_pdf(), max_pages=1, wait=5.0)
    monkeypatch.undo()
    assert await document_images.pdf_page_count(_plain_pdf(), wait=5.0) == 1
    assert _reader_pid() == pid


async def test_the_reader_dies_with_the_app():
    """Killed outright, the app never gets to its shutdown. The reader goes
    too, even mid-job, where it would never see the socket close."""
    helper = textwrap.dedent(
        f"""
        import asyncio
        from app.services import document_images
        from tests._pdf_bombs import nested_forms_pdf

        async def main():
            work = asyncio.ensure_future(
                document_images.pdf_text(nested_forms_pdf({BOMB_DEPTH}), wait=60)
            )
            while document_images._reader is None:
                await asyncio.sleep(0.01)
            print(document_images._reader.proc.pid, flush=True)
            await work

        asyncio.run(main())
        """
    )
    app = subprocess.Popen(
        [sys.executable, "-c", helper], cwd=BACKEND, stdout=subprocess.PIPE, text=True
    )
    try:
        assert app.stdout is not None
        line = await asyncio.wait_for(asyncio.to_thread(app.stdout.readline), 30)
        pid = int(line)
        await asyncio.sleep(0.3)
        assert not _dead(pid)
    finally:
        app.kill()
        app.wait()
        if app.stdout is not None:
            app.stdout.close()
    assert await _until(lambda: _dead(pid), 1.0)


def test_a_reader_whose_app_is_already_gone_never_serves():
    """Its app died before the kernel was told to kill the reader with it: it
    exits there instead of waiting for jobs forever."""
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    ours, theirs = socket.socketpair()
    code = (
        f"import sys; sys.path.insert(0, {str(BACKEND)!r}); from app.pdf_worker import main; "
        f"main({theirs.fileno()}, {gone.pid}, {document_images.PDF_READER_MEMORY})"
    )
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            pass_fds=(theirs.fileno(),),
            cwd=BACKEND,
            stdin=subprocess.DEVNULL,
        )
    finally:
        theirs.close()
    try:
        assert proc.wait(timeout=5) == 0
    finally:
        ours.close()
        proc.kill()
        proc.wait()


def test_an_idle_reader_whose_app_closes_the_socket_exits():
    reader = document_images._spawn()
    try:
        reader.channel.send(
            pickle.dumps(("ping", (), 1 << 20)), time.monotonic() + 10, threading.Event()
        )
        frame = reader.channel.recv(time.monotonic() + 10, threading.Event(), 1 << 20)
        assert document_images._decode(frame)[0] == "ok"
        reader.channel.close()
        assert reader.proc.wait(timeout=5) == 0
    finally:
        reader.proc.kill()
        reader.proc.wait()


async def test_a_file_the_text_layer_check_cannot_read_has_none(
    caplog: pytest.LogCaptureFixture,
):
    with caplog.at_level(logging.INFO, logger=document_images.__name__):
        assert await document_images.has_text_layer(b"%PDF-1.7 and then nothing") is False
    assert any("PDF text layer check failed" in r.getMessage() for r in caplog.records)


async def test_a_text_layer_check_out_of_time_says_so(monkeypatch: pytest.MonkeyPatch):
    """Not "no text layer": the read ran out of time, and the caller hears it."""
    monkeypatch.setattr(document_images, "PDF_WAIT_SECONDS", 1.0)
    with pytest.raises(PdfOutOfTimeError):
        await document_images.has_text_layer(_bomb())


def test_a_patch_the_reader_would_never_see_is_spotted():
    """What the ``_pymupdf_patches_need_the_thread`` fixture checks a test by."""
    assert pymupdf_patches() == []
    with patch.object(pymupdf.Page, "get_text", lambda *_a, **_k: ""):
        assert pymupdf_patches() == ["pymupdf.Page.get_text"]
    with patch.object(pdf_worker, "render_pages", lambda *_a: None):
        assert pymupdf_patches() == ["app.pdf_worker.render_pages"]
    with patch.object(pymupdf.Font, "char_lengths", lambda *_a, **_k: []):
        assert pymupdf_patches() == ["pymupdf.Font.char_lengths"]
    with patch.object(pdf_worker, "JOB_NAMES", frozenset({"ping"})):
        assert pymupdf_patches() == ["app.pdf_worker.JOB_NAMES"]
    assert pymupdf_patches() == []
