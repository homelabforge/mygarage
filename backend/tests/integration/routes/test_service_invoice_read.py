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
from typing import Any, NoReturn

import pymupdf
import pytest
import pytest_asyncio
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.service_visit import ServiceVisit
from app.models.settings import Setting
from app.models.user import User
from app.models.vendor import Vendor
from app.services import document_images, llm_client
from app.services import service_invoice_service as svc
from app.services.document_images import PdfBusyError, PdfOutOfTimeError, PhotoTooLargeError
from app.services.document_ocr import DocumentOCRService
from app.services.llm_client import CheckedEndpoint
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
#: What a faked consent check hands back: the endpoint the read must carry through.
APPROVED = CheckedEndpoint("http://approved.invalid/v1", local_only=True)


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


def _png(size: tuple[int, int] = (40, 30)) -> bytes:
    """A small image to put on a page: OCR is faked, so what it shows doesn't
    matter; one of another ``size`` is another picture."""
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 200, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def _mixed_pdf(lines: list[str] | None = None, *, stamp: str | None = None) -> bytes:
    """A searchable cover page and a scanned page (an image; no text layer,
    or just the ``stamp`` a PDF tool put on it, a page number say)."""
    doc = pymupdf.open()
    cover = doc.new_page()
    lines = lines or ["FOXIMOTO (PTY) LTD", "Tax invoice 1597, page 1 of 2"] + [
        f"Terms and conditions, clause {n}: payment is due on collection." for n in range(4)
    ]
    cover.insert_text((60, 72), "\n".join(lines), fontsize=10)
    scan = doc.new_page()
    scan.insert_image(scan.rect, stream=_png(), keep_proportion=False)
    if stamp:
        scan.insert_text((60, 800), stamp, fontsize=8)
    data = doc.tobytes()
    doc.close()
    return data


def _short_last_page_pdf() -> bytes:
    """A text PDF whose last page is just the total: short, but all text."""
    doc = pymupdf.open()
    doc.new_page().insert_text((60, 72), "\n".join(f"{n}  air filter  R440.00" for n in range(8)))
    doc.new_page().insert_text((60, 72), "TOTAL DUE R 1 913,00", fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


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
        asked: list[str | None] = []

        async def _approved(_db: Any, *, approved_endpoint: str | None) -> CheckedEndpoint:
            asked.append(approved_endpoint)
            return APPROVED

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
        assert seen["endpoint"] == APPROVED
        assert asked == [None]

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

    async def test_the_answer_names_the_endpoint_it_said_yes_to(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session: AsyncSession, chat
    ):
        # C-H1: the retry carries the 409's endpoint; the text goes to that URL.
        external = "https://openrouter.ai/api/v1"
        await _settings(
            db_session, {"llm_document_reading_enabled": "true", "llm_base_url": external}
        )
        asked = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert asked.status_code == 409
        endpoint = asked.json()["detail"]["endpoint"]
        assert endpoint == llm_client.endpoint_id(external)

        response = await _post(
            client,
            auth_headers,
            test_vehicle["vin"],
            "i.pdf",
            _text_pdf(),
            "application/pdf",
            params={"approved_endpoint": endpoint},
        )
        assert response.status_code == 200, response.text
        assert [call["endpoint"] for call in chat] == [CheckedEndpoint(external, local_only=False)]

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
        assert any("too long to read in full" in w for w in response.json()["warnings"])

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

        async def _approved(_db: Any, *, approved_endpoint: str | None) -> CheckedEndpoint:
            return APPROVED

        monkeypatch.setattr(llm_client, "require_vision_consent", _approved)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert chat[0]["endpoint"] == APPROVED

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

    async def test_the_scanned_pages_of_a_searchable_pdf_are_ocrd(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # C-M2: the cover has a text layer, the charges are a scan behind it.
        await _reading_on(db_session)
        pages: list[bytes] = []

        async def _read(_self: Any, data: bytes, is_pdf: bool = True, **_k: Any) -> str:
            pages.append(data)
            return "1 air filter incl. oil R440.00\n" * 6

        monkeypatch.setattr(DocumentOCRService, "extract_text_from_bytes", _read)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _mixed_pdf(), "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "ocr"
        assert len(pages) == 1  # the scanned page only; the cover's text is read as text
        sent = chat[0]["user"].split("Document text:\n", 1)[1]
        assert sent.index("Tax invoice 1597") < sent.index("air filter incl. oil")

    async def test_a_scanned_page_ocr_cant_read_goes_to_the_vision_model(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # A short cover and a scan OCR found nothing on: the charges are on
        # the scan, which the vision model can read and the cover text can't.
        await _reading_on(db_session)
        pdf = _mixed_pdf(
            [
                "FOXIMOTO (PTY) LTD",
                "Tax invoice 1597, page 1 of 2",
                "VAT no. 4010101010",
                "Payment is due on collection, thank you.",
            ]
        )
        cover = (await document_images.pdf_layout_pages(pdf, max_pages=1)).pages[0].text
        assert svc.MIN_TEXT_CHARS <= len(cover) < svc.MIN_OCR_CHARS
        images: list[Any] = []

        async def _nothing(_self: Any, _data: bytes, is_pdf: bool = True, **_k: Any) -> str:
            return ""

        async def _vision(_db: Any, **kw: Any) -> str:
            images.append(kw)
            return json.dumps(REPLY)

        monkeypatch.setattr(DocumentOCRService, "extract_text_from_bytes", _nothing)
        monkeypatch.setattr(llm_client, "vision_completion", _vision)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "llm"
        assert chat == []
        assert len(images) == 1

    async def test_a_text_layer_that_wont_read_is_ocrd(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _reading_on(db_session)
        ocr_calls: list[Any] = []

        async def _broken(*_a: Any, **_k: Any) -> NoReturn:
            raise RuntimeError("cannot open broken document")

        async def _ocr(*_a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return "1 air filter incl. oil R440.00\n" * 6

        monkeypatch.setattr(svc, "pdf_layout_pages", _broken)
        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "ocr"
        assert ocr_calls == [None]
        assert "air filter" in chat[0]["user"]
        assert not any("pages were read" in w for w in response.json()["warnings"])

    async def test_a_text_layer_that_wont_read_still_names_the_pages_past_the_read(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # Fable W5 F-4: OCR'd whole, and pages 5 and 6 still unread.
        await _reading_on(db_session)
        doc = pymupdf.open()
        for _ in range(svc.MAX_PAGES + 2):
            doc.new_page()
        pdf = doc.tobytes()
        doc.close()

        async def _broken(*_a: Any, **_k: Any) -> NoReturn:
            raise RuntimeError("cannot open broken document")

        async def _ocr(*_a: Any, **_k: Any) -> str:
            return "1 air filter incl. oil R440.00\n" * 6

        monkeypatch.setattr(svc, "pdf_layout_pages", _broken)
        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert any(
            f"first {svc.MAX_PAGES} of its {svc.MAX_PAGES + 2} pages" in w
            for w in response.json()["warnings"]
        )

    async def test_a_short_page_of_text_is_read_as_text(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # F-2: no image on it, so nothing to OCR; its text stays as printed.
        await _reading_on(db_session)
        ocr_calls: list[Any] = []

        async def _ocr(*_a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return ""

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client,
            auth_headers,
            test_vehicle["vin"],
            "i.pdf",
            _short_last_page_pdf(),
            "application/pdf",
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "text"
        assert ocr_calls == []
        assert "TOTAL DUE R 1 913,00" in chat[0]["user"]

    @pytest.mark.parametrize("whole_page", [False, True])
    async def test_a_page_of_text_under_an_image_is_not_ocrd(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
        whole_page: bool,
    ):
        # A logo on a page of text, or a scan a scanner OCR'd itself (an image
        # over the whole page, its text layer the invoice): the text layer is
        # the page, nothing to OCR again.
        await _reading_on(db_session)
        ocr_calls: list[Any] = []

        async def _ocr(*_a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return "OCR " * 100

        doc = pymupdf.open(stream=_text_pdf(), filetype="pdf")
        where = doc[0].rect if whole_page else pymupdf.Rect(400, 20, 440, 50)
        doc[0].insert_image(where, stream=_png(), keep_proportion=False)
        pdf = doc.tobytes()
        doc.close()
        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "text"
        assert ocr_calls == []
        assert "air filter incl. oil" in chat[0]["user"]

    @pytest.mark.parametrize("page_two", ["plain", "letterhead", "nudged", "own logo"])
    async def test_a_short_text_pdf_is_read_as_text(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
        page_two: str,
    ):
        # Wave 5 F-5 / wave 7: a short invoice stays on its text, not sent to
        # the vision model. The letterhead on every page is no scan: not OCR'd,
        # not warned of, in the same place to the point. A logo of page 2's
        # own is OCR'd for what it may say, but a picture that size is no slip
        # to warn of, nor a reason for vision.
        await _reading_on(db_session)
        doc = pymupdf.open()
        first = doc.new_page()
        width, height = first.rect.width, first.rect.height
        banner = pymupdf.Rect(0, height * 0.85, width, height)
        first.insert_text(
            (60, 72),
            "FOXIMOTO (PTY) LTD  Tax invoice 1597  19/11/2025\n"
            "1  Oil filter  R100.00  R100.00\nVAT incl. R13.04",
            fontsize=10,
        )
        if page_two in ("letterhead", "nudged"):
            first.insert_image(banner, stream=_png(), keep_proportion=False)
        last = doc.new_page()
        last.insert_text((60, 72), "TOTAL DUE R 100,00", fontsize=10)
        if page_two == "letterhead":
            last.insert_image(banner, stream=_png(), keep_proportion=False)
        elif page_two == "nudged":
            nudged = banner + (0, 0.3, 0, 0)
            last.insert_image(nudged, stream=_png(), keep_proportion=False)
        elif page_two == "own logo":
            logo = pymupdf.Rect(400, 20, 480, 80)
            last.insert_image(logo, stream=_png(), keep_proportion=False)
        pdf = doc.tobytes()
        doc.close()
        layout = await document_images.pdf_layout_pages(pdf, max_pages=2)
        assert svc.MIN_TEXT_CHARS <= sum(len(p.text) for p in layout.pages) < svc.MIN_OCR_CHARS
        ocr_calls: list[Any] = []

        async def _ocr(*_a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return ""

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "text"
        assert ocr_calls == ([1] if page_two == "own logo" else [])
        assert "TOTAL DUE R 100,00" in chat[0]["user"]
        assert not any("page 2" in w for w in response.json()["warnings"])

    @pytest.mark.parametrize(
        ("pages", "to_vision"),
        [
            # A picture of the charges an eighth of the page: OCR's no worse.
            ([0.12], False),
            # A scan over a quarter of it, or a whole one: the vision model.
            ([0.27], True),
            ([1.0, 0.01], True),  # and a logo after it doesn't undo that
        ],
    )
    async def test_a_short_read_goes_to_vision_only_behind_a_scan(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
        pages: list[float],
        to_vision: bool,
    ):
        # A short typed cover and pages OCR reads nothing off.
        await _reading_on(db_session)
        doc = pymupdf.open()
        doc.new_page().insert_text(
            (60, 72),
            "FOXIMOTO (PTY) LTD  Tax invoice 1597  19/11/2025\n"
            "Payment is due on collection, thank you.\nVAT no. 4010101010",
            fontsize=10,
        )
        for cover in pages:
            page = doc.new_page()
            side = cover**0.5
            width, height = page.rect.width * side, page.rect.height * side
            page.insert_image(
                pymupdf.Rect(0, 0, width, height), stream=_png(), keep_proportion=False
            )
        pdf = doc.tobytes()
        doc.close()
        layout = await document_images.pdf_layout_pages(pdf, max_pages=4)
        assert svc.MIN_TEXT_CHARS <= len(layout.pages[0].text) < svc.MIN_OCR_CHARS
        seen: list[Any] = []

        async def _nothing(*_a: Any, **_k: Any) -> str:
            return ""

        async def _vision(_db: Any, **kw: Any) -> str:
            seen.append(kw)
            return json.dumps(REPLY)

        monkeypatch.setattr(svc, "_ocr", _nothing)
        monkeypatch.setattr(llm_client, "vision_completion", _vision)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == ("llm" if to_vision else "text")
        assert bool(seen) is to_vision

    async def test_a_pages_own_text_stays_beside_its_ocr(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # Fable W6 F-1: OCR that reads more than the text layer (a logo's
        # words) is added to it; the printed total is never dropped for it.
        await _reading_on(db_session)
        doc = pymupdf.open(stream=_mixed_pdf(), filetype="pdf")
        doc.delete_page(1)
        last = doc.new_page()
        last.insert_text((60, 72), "Total due  R 18 913,60", fontsize=10)
        last.insert_image(pymupdf.Rect(60, 20, 300, 60), stream=_png())
        pdf = doc.tobytes()
        doc.close()

        async def _ocr(*_a: Any, **_k: Any) -> str:
            return "ACME MOTORS (PTY) LTD  Reg 2001/123456/07  VAT 4123456789"

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        sent = chat[0]["user"].split("Document text:\n", 1)[1]
        assert "R 18 913,60" in sent
        assert "ACME MOTORS" in sent

    @pytest.mark.parametrize("scanned", [False, True])
    async def test_pages_past_the_ones_read_are_named(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
        scanned: bool,
    ):
        # Pages past the ones read were dropped without a word.
        await _reading_on(db_session)
        doc = pymupdf.open()
        for n in range(svc.MAX_PAGES + 2):
            page = doc.new_page()
            if not scanned:
                page.insert_text((60, 72), f"{n}  air filter incl. oil  R440.00\n" * 3)
        pdf = doc.tobytes()
        doc.close()

        async def _nothing(*_a: Any, **_k: Any) -> str:
            return ""

        async def _vision(_db: Any, **_kw: Any) -> str:
            return json.dumps(REPLY)

        monkeypatch.setattr(svc, "_ocr", _nothing)
        monkeypatch.setattr(llm_client, "vision_completion", _vision)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == ("llm" if scanned else "text")
        assert any(
            f"first {svc.MAX_PAGES} of its {svc.MAX_PAGES + 2} pages" in w
            for w in response.json()["warnings"]
        )

    @pytest.mark.parametrize(
        ("width", "height", "readable", "stamp"),
        [
            (0.3, 0.9, True, None),
            (0.16, 0.7, True, None),
            (0.16, 0.7, False, None),
            # A page number on it doesn't hide a scan OCR can't read.
            (0.3, 0.9, False, "Page 2 of 2"),
            (0.16, 0.7, False, "Page 2 of 2"),
            # A card slip a fifth of the page across and down: 4 %.
            (0.2, 0.2, False, None),
        ],
    )
    async def test_a_receipt_scanned_onto_a_page_is_ocrd(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
        width: float,
        height: float,
        readable: bool,
        stamp: str | None,
    ):
        # A till slip on an A4 page with margins round it and no text layer, a
        # quarter of the page or a tenth (58 x 205 mm): a scan, not a logo. One
        # OCR can't read is named.
        await _reading_on(db_session)
        doc = pymupdf.open(stream=_mixed_pdf(), filetype="pdf")
        doc.delete_page(1)
        slip = doc.new_page()
        page_w, page_h = slip.rect.width, slip.rect.height
        left, top = page_w * (1 - width) / 2, page_h * (1 - height) / 2
        where = pymupdf.Rect(left, top, left + page_w * width, top + page_h * height)
        slip.insert_image(where, stream=_png(), keep_proportion=False)
        if stamp:
            slip.insert_text((60, 800), stamp, fontsize=8)
        pdf = doc.tobytes()
        doc.close()
        layout = await document_images.pdf_layout_pages(pdf, max_pages=2)
        cover = document_images.image_cover(layout.pages[1].images, layout.pages[1].area)
        assert cover == pytest.approx(width * height)
        ocr_calls: list[Any] = []

        async def _ocr(*_a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return "1 air filter incl. oil R440.00\n" * 6 if readable else ""

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert ocr_calls == [1]
        assert ("air filter incl. oil" in chat[0]["user"]) is readable
        assert any("page 2" in w for w in response.json()["warnings"]) is not readable

    async def test_a_receipt_shown_small_on_the_cover_is_ocrd_on_its_page(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # Codex W7 R3-H1: the cover shows the receipt as a thumbnail, page 2
        # is the receipt. The same picture somewhere else is no letterhead.
        await _reading_on(db_session)
        doc = pymupdf.open(stream=_mixed_pdf(), filetype="pdf")
        thumbnail = pymupdf.Rect(420, 600, 480, 645)
        doc[0].insert_image(thumbnail, stream=_png(), keep_proportion=False)
        pdf = doc.tobytes()
        doc.close()
        ocr_calls: list[Any] = []

        async def _ocr(*_a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return "1 air filter incl. oil R440.00\n" * 6

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert ocr_calls == [1]
        assert "air filter incl. oil" in chat[0]["user"]

    async def test_another_scan_in_the_same_place_is_no_letterhead(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # Page 1 a scan a scanner OCR'd, page 2 another scan it read nothing
        # off: over the same page, but another picture. Page 2 is OCR'd.
        await _reading_on(db_session)
        doc = pymupdf.open(stream=_text_pdf(), filetype="pdf")
        doc[0].insert_image(doc[0].rect, stream=_png(), keep_proportion=False)
        scan = doc.new_page()
        scan.insert_image(scan.rect, stream=_png((30, 50)), keep_proportion=False)
        pdf = doc.tobytes()
        doc.close()
        ocr_calls: list[Any] = []

        async def _ocr(*_a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return "1 brake pad set R880.00\n" * 6

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", pdf, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert ocr_calls == [1]
        assert "brake pad set" in chat[0]["user"]

    async def test_a_scan_with_a_page_number_stamped_on_it_is_ocrd(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # F-3: a few characters of text layer don't make a scan a text page,
        # up to one short of a page's worth.
        await _reading_on(db_session)
        stamp = "Scanned by the front desk: page 2 of 2."
        pdf = _mixed_pdf(stamp=stamp)
        layout = await document_images.pdf_layout_pages(pdf, max_pages=2)
        assert len(layout.pages[1].text) == svc.MIN_PAGE_CHARS - 1
        ocr_calls: list[Any] = []

        async def _ocr(*_a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return "1 air filter incl. oil R440.00\n" * 6

        monkeypatch.setattr(svc, "_ocr", _ocr)
        response = await _post(
            client,
            auth_headers,
            test_vehicle["vin"],
            "i.pdf",
            pdf,
            "application/pdf",
        )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "ocr"
        assert ocr_calls == [1]
        assert "air filter incl. oil" in chat[0]["user"]
        assert not any("page 2" in w for w in response.json()["warnings"])

    async def test_a_scan_ocr_reads_nothing_on_says_which_page(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # R1-M2: the cover reads, the charges' scan doesn't: the person is told,
        # and the page's own scrap of text isn't thrown away for nothing.
        await _reading_on(db_session)

        async def _nothing(*_a: Any, **_k: Any) -> str:
            return ""

        monkeypatch.setattr(svc, "_ocr", _nothing)
        response = await _post(
            client,
            auth_headers,
            test_vehicle["vin"],
            "i.pdf",
            _mixed_pdf(stamp="Page 2 of 2"),
            "application/pdf",
        )
        assert response.status_code == 200, response.text
        assert "Page 2 of 2" in chat[0]["user"]
        assert any("page 2" in w for w in response.json()["warnings"])

    async def test_the_vision_model_sees_every_page_ocr_did(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # R1-M2: a scan OCR couldn't read goes to the vision model whole, not
        # its first two pages.
        await _reading_on(db_session)
        doc = pymupdf.open()
        for _ in range(svc.MAX_PAGES):
            doc.new_page()
        scan = doc.tobytes()
        doc.close()
        seen: list[int] = []

        async def _nothing(*_a: Any, **_k: Any) -> str:
            return ""

        async def _vision(_db: Any, *, images: list, **_kw: Any) -> str:
            seen.append(len(images))
            return json.dumps(REPLY)

        monkeypatch.setattr(svc, "_ocr", _nothing)
        monkeypatch.setattr(llm_client, "vision_completion", _vision)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", scan, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert seen == [svc.MAX_PAGES]
        assert not any("pages were read" in w for w in response.json()["warnings"])

    async def test_an_invoice_in_another_currency_says_so(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session: AsyncSession, chat
    ):
        # C-H4: REPLY is in rand; a dollar page fills the amounts unconverted.
        await _reading_on(db_session)
        response = await _post(
            client,
            auth_headers,
            test_vehicle["vin"],
            "i.pdf",
            _text_pdf(),
            "application/pdf",
            params={"currency_code": "USD"},
        )
        assert response.status_code == 200, response.text
        assert any("ZAR" in w and "USD" in w for w in response.json()["warnings"])

    async def test_a_page_that_wont_render_leaves_the_rest_to_read(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        await _reading_on(db_session)

        async def _unrenderable(*_a: Any, **_k: Any) -> list[tuple[bytes, str]]:
            raise ValueError("The document has no pages")

        monkeypatch.setattr(svc, "to_images", _unrenderable)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _mixed_pdf(), "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert "Tax invoice 1597" in chat[0]["user"]

    async def test_a_pdf_whose_pages_read_are_scans_is_ocrd_once_whole(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session: AsyncSession,
        chat,
        monkeypatch: pytest.MonkeyPatch,
    ):
        # The text layer is past the pages read: those are scans, OCR'd once
        # as a whole, not page by page and then again.
        await _reading_on(db_session)
        doc = pymupdf.open()
        for _ in range(svc.MAX_PAGES):
            doc.new_page()
        doc.new_page().insert_text((60, 72), "Terms and conditions apply. " * 6, fontsize=10)
        late_text = doc.tobytes()
        doc.close()
        ocr_calls: list[Any] = []

        async def _ocr(*a: Any, **k: Any) -> str:
            ocr_calls.append(k.get("page"))
            return ""

        async def _vision(_db: Any, **_kw: Any) -> str:
            return json.dumps(REPLY)

        monkeypatch.setattr(svc, "_ocr", _ocr)
        monkeypatch.setattr(llm_client, "vision_completion", _vision)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", late_text, "application/pdf"
        )
        assert response.status_code == 200, response.text
        assert ocr_calls == [None]
        assert response.json()["source"] == "llm"

    async def test_the_accounts_currency_stands_in_for_a_page_that_sent_none(
        self,
        client: AsyncClient,
        auth_headers,
        test_user,
        test_vehicle,
        db_session: AsyncSession,
        chat,
    ):
        await _reading_on(db_session)
        user = (
            await db_session.execute(select(User).where(User.username == "testuser"))
        ).scalar_one()
        before, user.currency_code = user.currency_code, "USD"
        await db_session.commit()
        try:
            response = await _post(
                client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
            )
        finally:
            user.currency_code = before
            await db_session.commit()
        assert response.status_code == 200, response.text
        assert any("ZAR" in w and "USD" in w for w in response.json()["warnings"])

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

        async def _late(*_a: Any, **_k: Any) -> NoReturn:
            raise PdfOutOfTimeError("The read's budget ran out waiting for the PDF reader")

        async def _no_ocr(*_a: Any, **_k: Any) -> str:
            raise AssertionError("a read out of time is not a scan")

        monkeypatch.setattr(svc, "pdf_layout_pages", _late)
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

        async def _busy(*_a: Any, **_k: Any) -> NoReturn:
            raise PdfBusyError("Another document is still being read. Try again in a moment.")

        async def _no_ocr(*_a: Any, **_k: Any) -> str:
            raise AssertionError("a busy reader is not a scan")

        monkeypatch.setattr(svc, "pdf_layout_pages", _busy)
        monkeypatch.setattr(svc, "_ocr", _no_ocr)
        response = await _post(
            client, auth_headers, test_vehicle["vin"], "i.pdf", _text_pdf(), "application/pdf"
        )
        assert response.status_code == 503
        assert response.json()["code"] == "pdf_busy"
        assert chat == []
