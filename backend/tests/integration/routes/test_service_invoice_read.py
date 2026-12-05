"""POST /api/vehicles/{vin}/service-visits/read-invoice: which path a file
takes, what the gate answers, and that nothing is written.

The models are mocked at ``llm_client``; the draft's arithmetic is covered in
tests/unit/services/test_service_invoice_service.py.
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import pymupdf
import pytest
import pytest_asyncio
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.service_visit import ServiceVisit
from app.models.settings import Setting
from app.models.vendor import Vendor
from app.services import llm_client
from app.services import service_invoice_service as svc
from app.services.document_images import PdfBusyError, PdfOutOfTimeError, PhotoTooLargeError
from app.services.document_ocr import DocumentOCRService
from app.services.read_budget import remaining

REPLY = {
    "invoice_number": "1597",
    "date": "05-10-2026",
    "vendor_name": "FOXIMOTO (PTY) LTD",
    "odometer": None,
    "odometer_unit": None,
    "currency": "ZAR",
    "subtotal": 621.5,
    "tax_amount": None,
    "total": 621.5,
    "line_items": [
        {
            "description": "air filter incl. oil",
            "quantity": 1,
            "unit_price": 440,
            "amount": 440,
            "kind": "part",
        },
        {
            "description": "brake fluid",
            "quantity": 0.33,
            "unit_price": 550,
            "amount": 181.5,
            "kind": "part",
        },
    ],
}


_TOUCHED = ("llm_document_reading_enabled", "llm_base_url")


async def _settings(db: AsyncSession, values: dict[str, str | None]) -> None:
    for key, value in values.items():
        row = (await db.execute(select(Setting).where(Setting.key == key))).scalar_one_or_none()
        if value is None:
            if row is not None:
                await db.delete(row)
        elif row is None:
            db.add(Setting(key=key, value=value))
        else:
            row.value = value
    await db.commit()


@pytest_asyncio.fixture(autouse=True)
async def _restore_settings(db_session: AsyncSession) -> AsyncIterator[None]:
    """The settings table outlives a test: put back what these tests change,
    or the document reader's own tests meet an external endpoint."""
    before: dict[str, str | None] = {}
    for key in _TOUCHED:
        row = (
            await db_session.execute(select(Setting).where(Setting.key == key))
        ).scalar_one_or_none()
        before[key] = row.value if row is not None else None
    yield
    await _settings(db_session, before)


def _text_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    lines = ["Invoice #: 1597", "Date: 05-10-2026", "From: FOXIMOTO (PTY) LTD"] + [
        f"{n}  air filter incl. oil  R440.00  R440.00" for n in range(6)
    ]
    page.insert_text((60, 72), "\n".join(lines), fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (800, 600), (255, 255, 255)).save(buffer, format="JPEG")
    return buffer.getvalue()


@pytest.fixture
def reply() -> dict[str, Any]:
    """The model's answer; a test may change it before posting."""
    return json.loads(json.dumps(REPLY))


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch, reply: dict[str, Any]) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _fake(_db: Any, *, system: str, user: str, **kw: Any) -> str:
        calls.append({"system": system, "user": user, "budget_left": remaining(), **kw})
        return json.dumps(reply)

    monkeypatch.setattr(llm_client, "chat_completion", _fake)
    return calls


async def _post(
    client: AsyncClient,
    headers: dict[str, str],
    vin: str,
    name: str,
    data: bytes,
    mime: str,
    params: dict[str, str] | None = None,
):
    return await client.post(
        f"/api/vehicles/{vin}/service-visits/read-invoice",
        files={"file": (name, data, mime)},
        headers=headers,
        params=params,
    )


async def _reading_on(db: AsyncSession) -> None:
    await _settings(
        db, {"llm_document_reading_enabled": "true", "llm_base_url": "http://127.0.0.1:11434/v1"}
    )


@pytest.mark.integration
@pytest.mark.asyncio
class TestReadInvoice:
    async def test_off_is_409_ai_reading_not_configured(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session: AsyncSession, chat
    ):
        await _settings(db_session, {"llm_document_reading_enabled": "false"})
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 409
        assert response.json()["detail"] == "ai_reading_not_configured"
        assert chat == []

    async def test_whether_the_file_could_be_attached(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # The attachment upload's own checks: a HEIC photo reads but can't attach.
        await _reading_on(db_session)

        async def _ocr(*_a: Any, **_k: Any) -> str:
            return "FOXIMOTO (PTY) LTD Invoice 1597\n" + "1 air filter incl. oil R440.00\n" * 10

        monkeypatch.setattr(svc, "_ocr", _ocr)
        pdf = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        heic = await _post(
            client, auth_headers, test_vehicle["vin"], "IMG_0412.HEIC", _jpeg(), "image/heic"
        )
        assert pdf.status_code == 200, pdf.text
        assert heic.status_code == 200, heic.text
        assert pdf.json()["attachable"] is True
        assert heic.json()["attachable"] is False

    async def test_text_pdf_goes_to_the_text_model_and_writes_nothing(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session: AsyncSession, chat
    ):
        await _settings(
            db_session,
            {"llm_document_reading_enabled": "true", "llm_base_url": "http://127.0.0.1:11434/v1"},
        )
        vendor = Vendor(name="Foximoto (Pty) Ltd")
        db_session.add(vendor)
        await db_session.commit()
        before = (
            await db_session.execute(select(func.count()).select_from(ServiceVisit))
        ).scalar_one()

        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source"] == "text"
        assert len(chat) == 1
        assert "Document text:\nInvoice #: 1597" in chat[0]["user"]
        draft = body["draft"]
        assert draft["invoice_number"] == "1597"
        assert draft["vendor_id"] is not None
        assert [line["description"] for line in draft["line_items"]] == [
            "air filter incl. oil",
            "brake fluid",
        ]
        assert [float(line["cost"]) for line in draft["line_items"]] == [440.0, 181.5]
        assert float(draft["total"]) == 621.5
        after = (
            await db_session.execute(select(func.count()).select_from(ServiceVisit))
        ).scalar_one()
        assert after == before
        await db_session.delete(vendor)
        await db_session.commit()

    async def test_a_photo_is_ocrd_for_the_text_model(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _settings(
            db_session,
            {"llm_document_reading_enabled": "true", "llm_base_url": "http://127.0.0.1:11434/v1"},
        )

        async def _ocr(*_a: Any, **_k: Any) -> str:
            return "FOXIMOTO (PTY) LTD Invoice 1597\n" + "1 air filter incl. oil R440.00\n" * 10

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.jpg", _jpeg(), "image/jpeg"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "ocr"
        assert "air filter" in chat[0]["user"]

    async def test_no_ocr_text_falls_back_to_the_vision_model(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _settings(
            db_session,
            {"llm_document_reading_enabled": "true", "llm_base_url": "http://127.0.0.1:11434/v1"},
        )

        async def _ocr(*_a: Any, **_k: Any) -> str:
            return ""

        seen: dict[str, Any] = {}

        async def _vision(_db: Any, *, system: str, user_text: str, images: list, **kw: Any) -> str:
            seen.update(kw, images=len(images))
            return json.dumps(REPLY)

        monkeypatch.setattr(svc, "_ocr", _ocr)
        monkeypatch.setattr(llm_client, "vision_completion", _vision)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.jpg", _jpeg(), "image/jpeg"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "llm"
        assert chat == []
        assert seen["images"] == 1
        assert seen["max_tokens"] == 6000

    async def test_the_images_go_where_consent_approved_and_it_asks_once(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _reading_on(db_session)
        asked: list[bool] = []

        async def _approved(_db: Any, *, allow_external: bool) -> str:
            asked.append(allow_external)
            return "http://approved.invalid/v1"

        async def _ocr(*_a: Any, **_k: Any) -> str:
            return ""

        seen: dict[str, Any] = {}

        async def _vision(_db: Any, **kw: Any) -> str:
            seen.update(kw)
            return json.dumps(REPLY)

        monkeypatch.setattr(llm_client, "require_vision_consent", _approved)
        monkeypatch.setattr(svc, "_ocr", _ocr)
        monkeypatch.setattr(llm_client, "vision_completion", _vision)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.jpg", _jpeg(), "image/jpeg"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "llm"
        assert seen["base_url"] == "http://approved.invalid/v1"
        assert asked == [False]

    async def test_an_external_endpoint_asks_first(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session: AsyncSession, chat
    ):
        await _settings(
            db_session,
            {
                "llm_document_reading_enabled": "true",
                "llm_base_url": "https://openrouter.ai/api/v1",
            },
        )
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "vision_consent_required"
        assert chat == []

    async def test_an_external_endpoint_asks_before_any_ocr(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # A photo's OCR text carries the customer's name too, and asking only
        # after a minute of OCR would cost it again once the person says yes.
        await _settings(
            db_session,
            {
                "llm_document_reading_enabled": "true",
                "llm_base_url": "https://openrouter.ai/api/v1",
            },
        )
        ocr_calls: list[Any] = []

        async def _ocr(*a: Any, **_k: Any) -> str:
            ocr_calls.append(a)
            return "FOXIMOTO (PTY) LTD Invoice 1597\n" + "1 air filter incl. oil R440.00\n" * 10

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.jpg", _jpeg(), "image/jpeg"
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "vision_consent_required"
        assert ocr_calls == []
        assert chat == []

    async def test_the_text_model_gets_the_prompts_answer_limit(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session: AsyncSession, chat
    ):
        await _reading_on(db_session)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert chat[0]["max_tokens"] == 6000

    async def test_too_little_ocr_text_goes_to_the_vision_model(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # A few words OCR caught off a dark photo are not the invoice.
        await _reading_on(db_session)

        async def _ocr(*_a: Any, **_k: Any) -> str:
            return "TAX INVOICE  Page 1 of 1  " + "x" * 120  # 146 characters

        seen: list[int] = []

        async def _vision(_db: Any, *, images: list, **_kw: Any) -> str:
            seen.append(len(images))
            return json.dumps(REPLY)

        monkeypatch.setattr(svc, "_ocr", _ocr)
        monkeypatch.setattr(llm_client, "vision_completion", _vision)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.jpg", _jpeg(), "image/jpeg"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "llm"
        assert chat == []
        assert seen == [1]

    async def test_a_long_text_is_cut_to_what_the_model_reads(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _reading_on(db_session)

        async def _ocr(*_a: Any, **_k: Any) -> str:
            return "a" * svc.MAX_TEXT_CHARS + "b" * 500

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.jpg", _jpeg(), "image/jpeg"
        )
        assert response.status_code == 200, response.text
        assert "a" * svc.MAX_TEXT_CHARS in chat[0]["user"]
        assert "b" not in chat[0]["user"].split("Document text:\n", 1)[1]

    async def test_the_text_goes_where_consent_approved(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # Consent hands back the URL it checked; the text must go there, not
        # to whatever the setting says by the time the model is called.
        await _reading_on(db_session)

        async def _approved(_db: Any, *, allow_external: bool) -> str:
            return "http://approved.invalid/v1"

        monkeypatch.setattr(llm_client, "require_vision_consent", _approved)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert chat[0]["base_url"] == "http://approved.invalid/v1"

    async def test_the_read_runs_under_the_read_budget(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session: AsyncSession, chat
    ):
        await _reading_on(db_session)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert chat[0]["budget_left"] is not None
        assert 0 < chat[0]["budget_left"] <= 90

    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            ({"date_format": "mdy", "currency_code": "USD"}, "2026-05-10"),
            ({"date_format": "dmy", "currency_code": "USD"}, "2026-10-05"),
            ({"date_format": "mdy", "currency_code": "ZAR"}, "2026-10-05"),
        ],
    )
    async def test_an_ambiguous_date_follows_the_page(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        params: dict[str, str],
        expected: str,
    ):
        await _reading_on(db_session)  # REPLY's date is 05-10-2026
        response = await _post(
            client,
            auth_headers,
            test_vehicle["vin"],
            "i.pdf",
            _text_pdf(),
            "application/pdf",
            params=params,
        )
        assert response.status_code == 200, response.text
        assert response.json()["draft"]["date"] == expected

    async def test_a_date_is_checked_against_the_household_day(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        reply: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _reading_on(db_session)
        monkeypatch.setattr(svc, "household_today", lambda: date(2030, 1, 10))
        reply["date"] = "2030-01-12"
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert response.json()["draft"]["date"] == "2030-01-12"

    async def test_a_photo_reaches_ocr_as_pages(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # The real _ocr: the photo goes through to_images and each page to OCR.
        await _reading_on(db_session)
        pages: list[bytes] = []

        async def _read(_self: Any, data: bytes, is_pdf: bool = True, **_k: Any) -> str:
            pages.append(data)
            return "FOXIMOTO (PTY) LTD Invoice 1597\n" + "1 air filter incl. oil R440.00\n" * 10

        monkeypatch.setattr(DocumentOCRService, "extract_text_from_bytes", _read)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.jpg", _jpeg(), "image/jpeg"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "ocr"
        assert len(pages) == 1
        assert pages[0][:3] == b"\xff\xd8\xff"

    async def test_a_photo_too_large_is_its_own_422(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _reading_on(db_session)

        async def _huge(*_a: Any, **_k: Any) -> list[tuple[bytes, str]]:
            raise PhotoTooLargeError("The photo is too large to read (99999x99999)")

        monkeypatch.setattr(svc, "to_images", _huge)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.jpg", _jpeg(), "image/jpeg"
        )
        assert response.status_code == 422
        assert response.json()["detail"] == "photo_too_large"
        assert chat == []

    async def test_a_layout_past_the_deadline_is_read_timed_out_not_ocr(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _reading_on(db_session)

        async def _late(*_a: Any, **_k: Any) -> str:
            raise PdfOutOfTimeError("The read's budget ran out waiting for the PDF reader")

        async def _no_ocr(*_a: Any, **_k: Any) -> str:
            raise AssertionError("a read out of time is not a scan")

        monkeypatch.setattr(svc, "pdf_layout_text", _late)
        monkeypatch.setattr(svc, "_ocr", _no_ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 422
        assert response.json() == {"detail": "read_timed_out"}
        assert chat == []

    async def test_a_busy_pdf_reader_is_a_503_not_ocr(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _reading_on(db_session)

        async def _busy(*_a: Any, **_k: Any) -> str:
            raise PdfBusyError("Another document is still being read. Try again in a moment.")

        async def _no_ocr(*_a: Any, **_k: Any) -> str:
            raise AssertionError("a busy reader is not a scan")

        monkeypatch.setattr(svc, "pdf_layout_text", _busy)
        monkeypatch.setattr(svc, "_ocr", _no_ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 503
        assert response.json()["code"] == "pdf_busy"
        assert chat == []
