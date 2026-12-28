"""The registration certificate routes (#211).

The document reader is patched at `registration_certificate_service.
document_reader_service.read_document`: what matters here is what the
routes do with a read (text or model), not how the file is read.
"""

from __future__ import annotations

import asyncio
import io
import uuid
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pymupdf
import pytest
import pytest_asyncio
from dateutil.relativedelta import relativedelta
from fastapi import HTTPException
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import settings
from app.models.document import Document
from app.models.maintenance_rule import MaintenanceRule
from app.models.reminder import Reminder
from app.models.service_line_item import ServiceLineItem
from app.models.service_visit import ServiceVisit
from app.models.tax import TaxRecord
from app.models.vehicle import Vehicle
from app.services import llm_client, read_budget
from app.services.brake_service import BrakeService
from app.services.document_reader_service import AI_READING_NOT_CONFIGURED, DocumentReadResult
from tests._logged import CaplogOnly, problems

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

READ_DOCUMENT = (
    "app.services.registration_certificate_service.document_reader_service.read_document"
)
PREFIX = "MRCT"


@pytest_asyncio.fixture(autouse=True)
async def _drop_vehicles(db_session):
    yield
    await db_session.rollback()
    vins = [
        row[0]
        for row in (
            await db_session.execute(select(Vehicle.vin).where(Vehicle.vin.like(f"{PREFIX}%")))
        ).all()
    ]
    if vins:
        visit_ids = [
            row[0]
            for row in (
                await db_session.execute(select(ServiceVisit.id).where(ServiceVisit.vin.in_(vins)))
            ).all()
        ]
        if visit_ids:
            await db_session.execute(
                delete(ServiceLineItem).where(ServiceLineItem.visit_id.in_(visit_ids))
            )
            await db_session.execute(delete(ServiceVisit).where(ServiceVisit.id.in_(visit_ids)))
        await db_session.execute(delete(Reminder).where(Reminder.vin.in_(vins)))
        await db_session.execute(delete(MaintenanceRule).where(MaintenanceRule.vin.in_(vins)))
        await db_session.execute(delete(Document).where(Document.vin.in_(vins)))
        await db_session.execute(delete(TaxRecord).where(TaxRecord.vin.in_(vins)))
        await db_session.execute(delete(Vehicle).where(Vehicle.vin.in_(vins)))
    await db_session.commit()


def _vin() -> str:
    return (
        PREFIX + uuid.uuid4().hex.upper().replace("O", "P").replace("I", "J").replace("Q", "R")
    )[:17]


def _text_pdf(text: str) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((40, 60), text, fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (400, 300), (240, 240, 240)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _certificate_text(vin: str, *, first_registration: str, inspection_due: str | None) -> str:
    lines = [
        "RÉPUBLIQUE FRANÇAISE",
        "CERTIFICAT D'IMMATRICULATION",
        f"A AB-123-CD   B {first_registration}",
        "C.1 DUPONT JEAN",
        "D.1 RENAULT",
        "D.3 CLIO",
        f"E {vin}",
        "J M1   J.1 VP",
        "P.1 1498   P.2 74   P.3 ES   P.6 5",
        "V.7 118   V.9 Euro 6d-TEMP",
    ]
    if inspection_due:
        lines.append(f"X.1 {inspection_due}")
    lines.append("Y.1 162,50   Y.3 0   Y.6 176,26")
    return "\n".join(lines)


def _text_read(text: str) -> DocumentReadResult:
    return DocumentReadResult(kind="registration_certificate", source="text", raw_text=text)


def _llm_read(fields: dict[str, Any]) -> DocumentReadResult:
    return DocumentReadResult(
        kind="registration_certificate", source="llm", fields=fields, model="llava", pages=1
    )


async def _create_vehicle(client: AsyncClient, headers: dict, **fields: Any) -> str:
    vin = _vin()
    payload = {"vin": vin, "nickname": f"rct-{vin[-4:]}", "vehicle_type": "Car", **fields}
    r = await client.post("/api/vehicles", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return vin


async def _pending_inspection_due(client: AsyncClient, headers: dict, vin: str) -> str | None:
    """The due date of the inspection engine's pending reminder, if any."""
    r = await client.get(f"/api/vehicles/{vin}/reminders", headers=headers)
    assert r.status_code == 200, r.text
    pending = [
        rem for rem in r.json() if rem["status"] == "pending" and rem.get("source") == "inspection"
    ]
    assert len(pending) <= 1, pending
    return pending[0]["due_date"] if pending else None


def _upload(content: bytes, name: str = "cg.pdf", mime: str = "application/pdf"):
    return {"file": (name, content, mime)}


class TestParse:
    async def test_requires_auth(self, client: AsyncClient):
        r = await client.post("/api/registration-certificate/parse", files=_upload(_text_pdf("x")))
        assert r.status_code == 401

    async def test_text_pdf_is_parsed_without_a_model(self, client: AsyncClient, auth_headers):
        vin = _vin()
        text = _certificate_text(vin, first_registration="12/03/2023", inspection_due="10/02/2026")
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))) as read:
            r = await client.post(
                "/api/registration-certificate/parse",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
            )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["source"] == "text"
        assert body["country"] == "FR"
        assert body["confidence"] == 100.0
        assert body["fields"]["vin"] == vin
        assert "raw_text" not in body["fields"]
        assert body["vehicle_patch"]["vin"] == vin
        assert body["vehicle_patch"]["first_registration_date"] == "2023-03-12"
        assert body["vehicle_patch"]["fuel_type"] == "gasoline"
        assert body["vehicle_patch"]["vehicle_type"] == "Car"
        assert body["inspection_due_date"] == "2026-02-10"
        assert body["suggested_tax_records"] == [
            {
                "code": "Y.1",
                "tax_type": "registration_tax",
                "amount": "162.50",
                "date": "2023-03-12",
            }
        ]
        assert body["warnings"] == []
        assert body["model"] is None
        read.assert_awaited_once()
        assert read.await_args is not None
        assert read.await_args.kwargs["kind"] == "registration_certificate"

    async def test_photo_read_by_the_model(self, client: AsyncClient, auth_headers):
        fields = {
            "country": "FR",
            "A": "AB-123-CD",
            "B": "2023-03-12",
            "D1": "Renault",
            "D3": "Clio",
            "E": "VF1RFB00X5612345O",
            "P3": "ES",
        }
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_llm_read(fields))):
            r = await client.post(
                "/api/registration-certificate/parse?country=fr",
                headers=auth_headers,
                files=_upload(_jpeg(), "cg.jpg", "image/jpeg"),
            )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["source"] == "llm"
        assert body["model"] == "llava"
        assert body["pages"] == 1
        assert body["vehicle_patch"]["make"] == "Renault"
        assert "vin" not in body["vehicle_patch"]
        assert any(w.startswith("E:") for w in body["warnings"])
        assert "VIN (E) not found" in body["warnings"]

    async def test_the_holder_is_never_in_the_response(self, client: AsyncClient, auth_headers):
        vin = _vin()
        text = _certificate_text(vin, first_registration="12/03/2023", inspection_due=None)
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
            r = await client.post(
                "/api/registration-certificate/parse",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
            )
        assert r.status_code == 200, r.text
        assert "holder" not in r.text
        assert "DUPONT" not in r.text

        fields = {"country": "FR", "A": "AB-123-CD", "C1": "DUPONT JEAN", "D1": "Renault"}
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_llm_read(fields))):
            r = await client.post(
                "/api/registration-certificate/parse",
                headers=auth_headers,
                files=_upload(_jpeg(), "cg.jpg", "image/jpeg"),
            )
        assert r.status_code == 200, r.text
        assert "holder" not in r.text
        assert "DUPONT" not in r.text

    async def test_an_oversized_upload_is_refused_without_reading_it_all(
        self, client: AsyncClient, auth_headers, monkeypatch: pytest.MonkeyPatch
    ):
        """B9: the size limit holds while reading, so a huge upload is never
        held whole in memory before it is refused."""
        from starlette.datastructures import UploadFile

        from app.routes import registration_certificate as route

        monkeypatch.setattr(route, "MAX_FILE_SIZE", 1024)
        asked: list[int] = []
        real_read = UploadFile.read

        async def _read(self, size: int = -1) -> bytes:  # noqa: ANN001
            asked.append(size)
            return await real_read(self, size)

        monkeypatch.setattr(UploadFile, "read", _read)
        r = await client.post(
            "/api/registration-certificate/parse",
            headers=auth_headers,
            files=_upload(b"%PDF-1.4" + b"0" * 10_000),
        )
        assert r.status_code == 400, r.text
        assert "too large" in r.text
        assert asked and all(0 < size <= 1025 for size in asked)

    async def test_reader_409_is_relayed(self, client: AsyncClient, auth_headers):
        with patch(
            READ_DOCUMENT,
            new=AsyncMock(
                side_effect=HTTPException(status_code=409, detail=AI_READING_NOT_CONFIGURED)
            ),
        ):
            r = await client.post(
                "/api/registration-certificate/parse",
                headers=auth_headers,
                files=_upload(_jpeg(), "cg.jpg", "image/jpeg"),
            )
        assert r.status_code == 409
        assert r.json()["detail"] == AI_READING_NOT_CONFIGURED

    @pytest.mark.parametrize(
        ("name", "mime", "content"),
        [
            ("cg.txt", "text/plain", b"hello"),
            ("cg.pdf", "image/gif", b"GIF89a"),
            ("cg.pdf", "application/pdf", b"not a pdf at all"),
            ("cg.jpg", "image/jpeg", b""),
        ],
    )
    async def test_bad_uploads_are_400(
        self, client: AsyncClient, auth_headers, name, mime, content
    ):
        r = await client.post(
            "/api/registration-certificate/parse",
            headers=auth_headers,
            files=_upload(content, name, mime),
        )
        assert r.status_code == 400, r.text

    async def test_heic_is_accepted_by_its_header(self, client: AsyncClient, auth_headers):
        heic = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_llm_read({"D1": "Renault"}))):
            r = await client.post(
                "/api/registration-certificate/parse",
                headers=auth_headers,
                files=_upload(heic, "IMG_0001.HEIC", "image/heic"),
            )
        assert r.status_code == 200, r.text


class TestImport:
    async def test_owner_only(self, client: AsyncClient, auth_headers, non_admin_headers):
        vin = await _create_vehicle(client, auth_headers)
        r = await client.post(
            f"/api/vehicles/{vin}/registration-certificate",
            headers=non_admin_headers,
            files=_upload(_text_pdf("x")),
        )
        assert r.status_code in (403, 404)

    async def test_fills_empty_fields_stores_the_document_and_holds_the_reminder_to_x1(
        self, client: AsyncClient, auth_headers, db_session
    ):
        vin = await _create_vehicle(client, auth_headers, make="Renault")
        today = date.today()
        # Five years and ten days old: France's theoretical cycle says the
        # second test is due in about a year and eleven months.
        first = today - relativedelta(years=5, days=10)
        # X.1 is the deadline for the NEXT test, and this one passed a month
        # ago: the vehicle is overdue, whatever the cadence would assume.
        deadline = today - timedelta(days=30)
        text = _certificate_text(
            vin,
            first_registration=first.strftime("%d/%m/%Y"),
            inspection_due=deadline.strftime("%d/%m/%Y"),
        )
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
            )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["document"]["document_type"] == "registration"
        assert body["document"]["title"] == "Registration certificate (AB-123-CD)"
        assert body["document"]["vin"] == vin
        assert "make" in body["skipped"]  # already "Renault"
        assert "vehicle_type" in body["skipped"]  # never changed without overwrite
        assert "vin" not in body["applied"]
        for name in (
            "license_plate",
            "first_registration_date",
            "model",
            "fuel_type",
            "fiscal_power",
        ):
            assert name in body["applied"], name
        assert body["inspection_due_recorded"] is True
        assert body["parse"]["source"] == "text"
        assert body["parse"]["inspection_due_date"] == deadline.isoformat()

        vehicle = await client.get(f"/api/vehicles/{vin}", headers=auth_headers)
        data = vehicle.json()
        assert data["make"] == "Renault"
        assert data["model"] == "Clio"
        assert data["license_plate"] == "AB-123-CD"
        assert data["first_registration_date"] == first.isoformat()
        assert data["registration_country"] == "FR"
        assert data["fuel_type"] == "gasoline"
        assert data["fiscal_power"] == 5
        assert data["co2_g_km"] == 118
        assert data["euro_emission_class"] == "Euro 6d-TEMP"
        assert data["power_kw"] == 74
        assert data["displacement_l"] == "1.5"

        documents = await client.get(f"/api/vehicles/{vin}/documents", headers=auth_headers)
        assert [d["document_type"] for d in documents.json()["documents"]] == ["registration"]

        # No service history is made up from X.1: the deadline is the
        # vehicle's, and the inspection reminder is due on it.
        visits = (
            (await db_session.execute(select(ServiceVisit).where(ServiceVisit.vin == vin)))
            .scalars()
            .all()
        )
        assert visits == []
        stored = await db_session.get(Vehicle, vin)
        await db_session.refresh(stored)
        assert stored.inspection_due_date == deadline
        assert await _pending_inspection_due(client, auth_headers, vin) == deadline.isoformat()

        # A second import of the same certificate changes nothing more.
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
            again = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
            )
        assert again.status_code == 201
        assert again.json()["applied"] == []
        assert again.json()["inspection_due_recorded"] is False
        assert await _pending_inspection_due(client, auth_headers, vin) == deadline.isoformat()

    async def test_auth_off_still_fills_the_vehicle(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        set_auth_mode: Callable[[str], Awaitable[None]],
    ) -> None:
        """auth_mode 'none' has no user at all, and the import still writes the vehicle."""
        vin = await _create_vehicle(client, auth_headers)
        text = _certificate_text(vin, first_registration="12/03/2023", inspection_due=None)
        url = f"/api/vehicles/{vin}/registration-certificate"
        assert (await client.post(url, files=_upload(_text_pdf(text)))).status_code == 401
        await set_auth_mode("none")
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
            r = await client.post(url, files=_upload(_text_pdf(text)))
        assert r.status_code == 201, r.text
        assert "license_plate" in r.json()["applied"]
        vehicle = await client.get(f"/api/vehicles/{vin}")
        assert vehicle.json()["license_plate"] == "AB-123-CD"

    async def test_a_deadline_later_than_the_cadence_changes_nothing(
        self, client: AsyncClient, auth_headers
    ):
        """Only an EARLIER deadline moves the reminder: a later one is a
        sticker the engine's own date already beats."""
        today = date.today()
        first = today - relativedelta(years=5, days=10)
        vin = await _create_vehicle(
            client,
            auth_headers,
            make="Renault",
            registration_country="FR",
            first_registration_date=first.isoformat(),
        )
        theoretical = await _pending_inspection_due(client, auth_headers, vin)
        assert theoretical is not None
        later = date.fromisoformat(theoretical) + relativedelta(months=6)
        text = _certificate_text(
            vin,
            first_registration=first.strftime("%d/%m/%Y"),
            inspection_due=later.strftime("%d/%m/%Y"),
        )
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
            )
        assert r.status_code == 201, r.text
        assert r.json()["inspection_due_recorded"] is True
        assert await _pending_inspection_due(client, auth_headers, vin) == theoretical

    async def test_an_older_deadline_never_replaces_a_newer_one(
        self, client: AsyncClient, auth_headers, db_session
    ):
        """Deadlines only move forward: the later one is the newer sticker, so
        an older photo of the certificate keeps it, unless ``overwrite``."""
        today = date.today()
        first = today - relativedelta(years=5, days=10)
        newer = today + timedelta(days=60)
        # Still after the cycle's theoretical start, four years after first:
        # an older deadline than that is a test assumed passed, never a hold.
        older = today - timedelta(days=300)
        vin = await _create_vehicle(client, auth_headers, make="Renault")

        async def _import(deadline: date, overwrite: bool = False) -> dict:
            text = _certificate_text(
                vin,
                first_registration=first.strftime("%d/%m/%Y"),
                inspection_due=deadline.strftime("%d/%m/%Y"),
            )
            with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
                r = await client.post(
                    f"/api/vehicles/{vin}/registration-certificate"
                    + ("?overwrite=true" if overwrite else ""),
                    headers=auth_headers,
                    files=_upload(_text_pdf(text)),
                )
            assert r.status_code == 201, r.text
            return r.json()

        assert (await _import(newer))["inspection_due_recorded"] is True
        assert (await _import(older))["inspection_due_recorded"] is False
        assert await _pending_inspection_due(client, auth_headers, vin) == newer.isoformat()
        assert (await _import(older, overwrite=True))["inspection_due_recorded"] is True
        assert await _pending_inspection_due(client, auth_headers, vin) == older.isoformat()

    async def test_a_recorded_inspection_supersedes_the_deadline(
        self, client: AsyncClient, auth_headers
    ):
        """The deadline holds only while nothing is on record: the test the
        owner logs before it starts the next cycle from the test date."""
        today = date.today()
        first = today - relativedelta(years=5, days=10)
        deadline = today + timedelta(days=60)
        vin = await _create_vehicle(client, auth_headers, make="Renault")
        text = _certificate_text(
            vin,
            first_registration=first.strftime("%d/%m/%Y"),
            inspection_due=deadline.strftime("%d/%m/%Y"),
        )
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
            )
        assert r.status_code == 201, r.text
        assert await _pending_inspection_due(client, auth_headers, vin) == deadline.isoformat()

        tested = today - timedelta(days=3)
        visit = await client.post(
            f"/api/vehicles/{vin}/service-visits",
            headers=auth_headers,
            json={
                "date": tested.isoformat(),
                "service_category": "Inspection",
                "line_items": [
                    {
                        "description": "Contrôle technique",
                        "category": "Inspection",
                        "maintenance_type": "state_inspection",
                        "is_inspection": True,
                        "inspection_result": "passed",
                    }
                ],
            },
        )
        assert visit.status_code == 201, visit.text
        assert (
            await _pending_inspection_due(client, auth_headers, vin)
            == (tested + relativedelta(years=2)).isoformat()
        )

    async def test_overwrite_replaces_values_but_never_the_vin(
        self, client: AsyncClient, auth_headers
    ):
        vin = await _create_vehicle(client, auth_headers, make="Peugeot", model="208")
        other_vin = _vin()
        text = _certificate_text(other_vin, first_registration="12/03/2023", inspection_due=None)
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate?overwrite=true",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
            )
        assert r.status_code == 201, r.text
        body = r.json()
        assert "make" in body["applied"] and "model" in body["applied"]
        assert "vin" in body["skipped"]
        assert any("is not this vehicle's" in w for w in body["parse"]["warnings"])
        assert body["inspection_due_recorded"] is False
        vehicle = (await client.get(f"/api/vehicles/{vin}", headers=auth_headers)).json()
        assert vehicle["vin"] == vin
        assert vehicle["make"] == "Renault"
        assert vehicle["model"] == "Clio"

    @pytest.mark.parametrize(
        ("e_value", "warning"),
        [
            pytest.param(
                "VF1RFB00X56123456",
                "The certificate's VIN VF1RFB00X56123456 is not this vehicle's (Serial KBT-9)",
                id="a-vin",
            ),
            pytest.param(
                "1121234567",
                "The certificate's chassis number 1121234567 is not this vehicle's (Serial KBT-9)",
                id="a-chassis-number",
            ),
        ],
    )
    async def test_a_vehicle_without_a_vin_keeps_its_key_and_identifier(
        self, client: AsyncClient, auth_headers, e_value: str, warning: str
    ):
        """#226 / F-6(a): the import never writes the certificate's E into the
        key or the identifier, and the mismatch note names the serial, never
        the generated key."""
        created = await client.post(
            "/api/vehicles",
            headers=auth_headers,
            json={
                "nickname": "rct-tractor",
                "vehicle_type": "Tractor",
                "identifier_type": "serial",
                "identifier": "KBT-9",
            },
        )
        assert created.status_code == 201, created.text
        key = created.json()["vin"]
        text = _certificate_text(e_value, first_registration="12/03/2023", inspection_due=None)
        try:
            with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
                r = await client.post(
                    f"/api/vehicles/{key}/registration-certificate?overwrite=true",
                    headers=auth_headers,
                    files=_upload(_text_pdf(text)),
                )
            assert r.status_code == 201, r.text
            warnings = r.json()["parse"]["warnings"]
            assert warning in warnings
            assert not any(key in w for w in warnings)
            vehicle = (await client.get(f"/api/vehicles/{key}", headers=auth_headers)).json()
            assert vehicle["vin"] == key
            assert vehicle["identifier_type"] == "serial"
            assert vehicle["identifier"] == "KBT-9"
            assert vehicle["make"] == "Renault"
        finally:
            await client.delete(f"/api/vehicles/{key}", headers=auth_headers)

    async def test_the_matching_chassis_number_says_nothing(
        self, client: AsyncClient, auth_headers
    ):
        created = await client.post(
            "/api/vehicles",
            headers=auth_headers,
            json={
                "nickname": "rct-4l",
                "vehicle_type": "Car",
                "identifier_type": "chassis",
                "identifier": "1121234567",
            },
        )
        assert created.status_code == 201, created.text
        key = created.json()["vin"]
        text = _certificate_text("1121234567", first_registration="12/03/2023", inspection_due=None)
        try:
            with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))):
                r = await client.post(
                    f"/api/vehicles/{key}/registration-certificate",
                    headers=auth_headers,
                    files=_upload(_text_pdf(text)),
                )
            assert r.status_code == 201, r.text
            assert not any("is not this vehicle's" in w for w in r.json()["parse"]["warnings"])
        finally:
            await client.delete(f"/api/vehicles/{key}", headers=auth_headers)

    async def test_a_key_that_is_not_a_vehicle_key_never_reaches_the_upload_folder(
        self, client: AsyncClient, auth_headers, db_session, test_user
    ):
        # The vehicle lookup alone would let this through: it's a real row the
        # caller owns. Only the key's shape keeps it out of the documents path.
        key = f"{PREFIX}..ODD.KEY.0"
        db_session.add(
            Vehicle(vin=key, user_id=test_user["id"], nickname="rct-odd", vehicle_type="Car")
        )
        await db_session.commit()
        text = _certificate_text(key, first_registration="12/03/2023", inspection_due=None)
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))) as read:
            r = await client.post(
                f"/api/vehicles/{key}/registration-certificate",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
            )
        assert r.status_code == 400, r.text
        read.assert_not_awaited()
        assert not (Path(settings.documents_dir) / key).exists()

    async def test_reader_409_files_nothing(self, client: AsyncClient, auth_headers, db_session):
        vin = await _create_vehicle(client, auth_headers)
        with patch(
            READ_DOCUMENT,
            new=AsyncMock(
                side_effect=HTTPException(status_code=409, detail=AI_READING_NOT_CONFIGURED)
            ),
        ):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(_jpeg(), "cg.jpg", "image/jpeg"),
            )
        assert r.status_code == 409
        documents = await client.get(f"/api/vehicles/{vin}/documents", headers=auth_headers)
        assert documents.json()["documents"] == []


class TestReadDeadline:
    """A slow vision model ends in our own 422 before Cloudflare's default 100 s proxy timeout, on
    the wizard's parse and on the import alike, and the import files nothing."""

    @pytest.mark.parametrize("route", ["parse", "import"])
    async def test_a_model_past_the_deadline_is_read_timed_out(
        self, client: AsyncClient, auth_headers, monkeypatch: pytest.MonkeyPatch, route: str
    ):
        vin = await _create_vehicle(client, auth_headers) if route == "import" else None
        monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", 3.0)
        # Let the model call start, so the budget's own deadline is what stops it.
        monkeypatch.setattr(read_budget, "MIN_MODEL_SECONDS", 0.0)

        answer = MagicMock()
        answer.raise_for_status = MagicMock()
        answer.json = MagicMock(return_value={"choices": [{"message": {"content": "{}"}}]})

        async def _slow_model(*_a: object, **_k: object) -> MagicMock:
            await asyncio.sleep(10)
            return answer

        model = AsyncMock()
        model.post = AsyncMock(side_effect=_slow_model)
        model.__aenter__ = AsyncMock(return_value=model)
        model.__aexit__ = AsyncMock(return_value=None)
        url = (
            f"/api/vehicles/{vin}/registration-certificate"
            if vin
            else "/api/registration-certificate/parse"
        )
        with (
            patch(
                "app.services.document_reader_service.reading_enabled",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.services.document_reader_service.llm_client.require_vision_consent",
                new=AsyncMock(
                    return_value=llm_client.CheckedEndpoint(
                        "http://127.0.0.1:11434/v1", local_only=True
                    )
                ),
            ),
            patch("httpx.AsyncClient", return_value=model),
        ):
            r = await client.post(
                url, headers=auth_headers, files=_upload(_jpeg(), "cg.jpg", "image/jpeg")
            )
        assert r.status_code == 422, r.text
        assert r.json() == {"detail": "read_timed_out"}
        if vin:
            documents = await client.get(f"/api/vehicles/{vin}/documents", headers=auth_headers)
            assert documents.json()["documents"] == []


class TestParseToken:
    """B5: the wizard reads the certificate once. The parse hands back a
    token bound to the user and the file; the import after the vehicle
    exists presents the file and the token and reuses the server's own
    read. The client never sends parsed values the server trusts."""

    @staticmethod
    def _text(vin: str) -> str:
        today = date.today()
        first = (today - relativedelta(years=5, days=10)).strftime("%d/%m/%Y")
        deadline = (today - timedelta(days=30)).strftime("%d/%m/%Y")
        return (
            _certificate_text(vin, first_registration=first, inspection_due=deadline)
            # Two components, so a choice between them means something.
            .replace("Y.1 162,50   Y.3 0   Y.6 176,26", "Y.1 162,50   Y.3 50   Y.6 226,26")
        )

    async def _parse(self, client: AsyncClient, headers: dict, pdf: bytes, read: AsyncMock) -> dict:
        with patch(READ_DOCUMENT, new=read):
            r = await client.post(
                "/api/registration-certificate/parse",
                headers=headers,
                files=_upload(pdf),
            )
        assert r.status_code == 200, r.text
        return r.json()

    async def test_the_import_reuses_the_parse_and_creates_only_the_chosen_taxes(
        self, client: AsyncClient, auth_headers, db_session
    ):
        vin = _vin()
        text = self._text(vin)
        read = AsyncMock(return_value=_text_read(text))
        pdf = _text_pdf(text)  # once: each build is stamped differently
        parsed = await self._parse(client, auth_headers, pdf, read)
        token = parsed["parse_token"]
        assert token
        assert [s["code"] for s in parsed["suggested_tax_records"]] == ["Y.1", "Y.3"]

        r = await client.post(
            "/api/vehicles",
            headers=auth_headers,
            json={"vin": vin, "nickname": f"rct-{vin[-4:]}", "vehicle_type": "Car"},
        )
        assert r.status_code == 201, r.text
        with patch(READ_DOCUMENT, new=read):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(pdf),
                data={"parse_token": token, "tax_codes": ["Y.3"]},
            )
        assert r.status_code == 201, r.text
        assert read.await_count == 1  # the parse's read, and no other
        body = r.json()
        assert "license_plate" in body["applied"]
        assert body["inspection_due_recorded"] is True
        assert body["taxes_created"] == ["Y.3"]
        taxes = (
            await db_session.execute(
                select(TaxRecord.tax_type, TaxRecord.amount).where(TaxRecord.vin == vin)
            )
        ).all()
        assert [(t, str(a)) for t, a in taxes] == [("co2_malus", "50.00")]

        # Single use: presented again, the token reads the file afresh.
        with patch(READ_DOCUMENT, new=read):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(pdf),
                data={"parse_token": token},
            )
        assert r.status_code == 201, r.text
        assert read.await_count == 2

    async def test_another_users_token_is_403(
        self, client: AsyncClient, auth_headers, non_admin_headers, db_session
    ):
        text = self._text(_vin())
        read = AsyncMock(return_value=_text_read(text))
        pdf = _text_pdf(text)  # once: each build is stamped differently
        token = (await self._parse(client, auth_headers, pdf, read))["parse_token"]
        theirs = await _create_vehicle(client, non_admin_headers)
        with patch(READ_DOCUMENT, new=read):
            r = await client.post(
                f"/api/vehicles/{theirs}/registration-certificate",
                headers=non_admin_headers,
                files=_upload(pdf),
                data={"parse_token": token},
            )
        assert r.status_code == 403, r.text
        assert read.await_count == 1
        filed = (await db_session.execute(select(Document).where(Document.vin == theirs))).all()
        assert filed == []

    async def test_a_different_file_is_read_afresh(self, client: AsyncClient, auth_headers):
        vin = await _create_vehicle(client, auth_headers)
        text = self._text(vin)
        read = AsyncMock(return_value=_text_read(text))
        pdf = _text_pdf(text)  # once: each build is stamped differently
        token = (await self._parse(client, auth_headers, pdf, read))["parse_token"]
        other = text.replace("D.3 CLIO", "D.3 MEGANE")
        with patch(READ_DOCUMENT, new=read):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(_text_pdf(other)),
                data={"parse_token": token},
            )
        assert r.status_code == 201, r.text
        assert read.await_count == 2  # the hash did not match: no reuse

    async def test_an_unknown_token_is_read_afresh(self, client: AsyncClient, auth_headers):
        vin = await _create_vehicle(client, auth_headers)
        text = self._text(vin)
        read = AsyncMock(return_value=_text_read(text))
        pdf = _text_pdf(text)  # once: each build is stamped differently
        with patch(READ_DOCUMENT, new=read):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(pdf),
                data={"parse_token": "expired-or-never-issued"},
            )
        assert r.status_code == 201, r.text
        assert read.await_count == 1

    async def test_an_expired_token_is_read_afresh(
        self, client: AsyncClient, auth_headers, monkeypatch: pytest.MonkeyPatch
    ):
        from app.services import registration_certificate_service as certificates

        vin = await _create_vehicle(client, auth_headers)
        text = self._text(vin)
        read = AsyncMock(return_value=_text_read(text))
        pdf = _text_pdf(text)  # once: each build is stamped differently
        token = (await self._parse(client, auth_headers, pdf, read))["parse_token"]
        later = certificates.time.monotonic() + certificates.PARSE_TOKEN_TTL_SECONDS + 1
        monkeypatch.setattr(certificates.time, "monotonic", lambda: later)
        with patch(READ_DOCUMENT, new=read):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(pdf),
                data={"parse_token": token},
            )
        assert r.status_code == 201, r.text
        assert read.await_count == 2

    async def test_taxes_are_created_after_a_deadline_already_on_file(
        self, client: AsyncClient, auth_headers, db_session
    ):
        """CX-M1: the second import of the same certificate finds X.1 on file.
        Skipping it must not expire the user the tax records are written as."""
        vin = await _create_vehicle(client, auth_headers)
        text = self._text(vin)
        read = AsyncMock(return_value=_text_read(text))
        pdf = _text_pdf(text)  # once: each build is stamped differently
        with patch(READ_DOCUMENT, new=read):
            first = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(pdf),
            )
            assert first.status_code == 201, first.text
            assert first.json()["inspection_due_recorded"] is True
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(pdf),
                data={"tax_codes": ["Y.1", "Y.3"]},
            )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["inspection_due_recorded"] is False
        assert body["taxes_created"] == ["Y.1", "Y.3"]
        taxes = (
            await db_session.execute(select(TaxRecord.tax_type).where(TaxRecord.vin == vin))
        ).all()
        assert len(taxes) == 2

    async def test_an_unknown_tax_code_creates_nothing(
        self, client: AsyncClient, auth_headers, db_session
    ):
        vin = await _create_vehicle(client, auth_headers)
        text = self._text(vin)
        read = AsyncMock(return_value=_text_read(text))
        pdf = _text_pdf(text)  # once: each build is stamped differently
        with patch(READ_DOCUMENT, new=read):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate",
                headers=auth_headers,
                files=_upload(pdf),
                data={"tax_codes": ["Y.9"]},
            )
        assert r.status_code == 201, r.text
        assert r.json()["taxes_created"] == []
        assert (await db_session.execute(select(TaxRecord).where(TaxRecord.vin == vin))).all() == []


class TestAFailedBrakeSync:
    """A type change into a trailer syncs the brakes in the vehicle's own commit,
    so a sync that fails takes the type change with it, like any failed vehicle
    write here: the import fails, and the same import again lands it."""

    async def test_the_import_fails_and_a_retry_lands_it(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        test_sessionmaker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        caplog_only: CaplogOnly,
    ):
        vin = await _create_vehicle(client, auth_headers)
        text = _certificate_text(vin, first_registration="12/03/2023", inspection_due=None)
        text = text.replace("J M1   J.1 VP", "J O1   J.1 REM")
        real = BrakeService._sync_axle_reminders
        calls: list[str] = []

        async def times_out(self: BrakeService, synced_vin: str, *args: Any, **kwargs: Any) -> None:
            calls.append(synced_vin)
            if len(calls) == 1:
                raise OperationalError(
                    "UPDATE vehicle_reminders", {}, Exception("canceling statement: lock timeout")
                )
            await real(self, synced_vin, *args, **kwargs)

        async def stored() -> tuple[str, int]:
            async with test_sessionmaker() as fresh:
                kind = await fresh.execute(select(Vehicle.vehicle_type).where(Vehicle.vin == vin))
                taxes = await fresh.execute(select(TaxRecord.tax_type).where(TaxRecord.vin == vin))
                return kind.scalar_one(), len(taxes.all())

        monkeypatch.setattr(BrakeService, "_sync_axle_reminders", times_out)
        with (
            patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text))),
            caplog_only("app.services.vehicle_service"),
        ):
            failed = await client.post(
                f"/api/vehicles/{vin}/registration-certificate?overwrite=true",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
                data={"tax_codes": ["Y.1"]},
            )
            assert failed.status_code == 503, failed.text
            (logged,) = problems(caplog, "app.services.vehicle_service")
            assert logged.getMessage().startswith(
                f"Database connection error updating vehicle {vin}"
            )
            assert await stored() == ("Car", 0)

            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate?overwrite=true",
                headers=auth_headers,
                files=_upload(_text_pdf(text)),
                data={"tax_codes": ["Y.1"]},
            )
        assert r.status_code == 201, r.text
        body = r.json()
        assert "vehicle_type" in body["applied"]
        assert body["taxes_created"] == ["Y.1"]
        assert calls == [vin, vin]
        assert await stored() == ("Trailer", 1)


class TestTheVehicleChangesDuringTheRead:
    """The import loads the vehicle before a read of up to 90 s, so the copy
    the session holds can be out of date by the time the patch is built."""

    async def test_the_patch_is_built_against_the_row(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        test_sessionmaker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ):
        vin = await _create_vehicle(client, auth_headers)
        text_ = _certificate_text(vin, first_registration="12/03/2023", inspection_due=None)

        async def read_while_retyped(*_args: Any, **_kwargs: Any) -> DocumentReadResult:
            # Someone makes it a fifth wheel while the certificate is being read.
            async with test_sessionmaker() as other:
                await other.execute(
                    update(Vehicle).where(Vehicle.vin == vin).values(vehicle_type="FifthWheel")
                )
                await other.commit()
            return _text_read(text_)

        real_sync = BrakeService.sync_after_type_change
        synced: list[str] = []

        async def recorded(self: BrakeService, synced_vin: str, *args: Any) -> None:
            synced.append(synced_vin)
            await real_sync(self, synced_vin, *args)

        monkeypatch.setattr(BrakeService, "sync_after_type_change", recorded)
        with patch(READ_DOCUMENT, new=read_while_retyped):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate?overwrite=true",
                headers=auth_headers,
                files=_upload(_text_pdf(text_)),
            )
        assert r.status_code == 201, r.text
        # The certificate says a car, and the row says a fifth wheel now.
        assert "vehicle_type" in r.json()["applied"]
        assert synced == [vin]
        async with test_sessionmaker() as fresh:
            stored = await fresh.execute(select(Vehicle.vehicle_type).where(Vehicle.vin == vin))
            assert stored.scalar_one() == "Car"


class TestADeferredInspectionSync:
    """The overwrite's inspection sync can't get the vehicle lock in time. On
    PostgreSQL that aborts the transaction, and the import still has the
    vehicle, the user and the taxes to read and write after it."""

    async def test_the_ticked_taxes_are_still_created(
        self,
        client: AsyncClient,
        auth_headers: dict[str, str],
        test_engine: AsyncEngine,
        test_sessionmaker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        caplog_only: CaplogOnly,
    ):
        if test_engine.dialect.name == "sqlite":
            pytest.skip("Only PostgreSQL leaves a dead transaction behind a lock that timed out")
        from app.services import maintenance_service

        vin = await _create_vehicle(client, auth_headers)
        # Same type, so no brake sync: only the inspection fields move.
        text_ = _certificate_text(vin, first_registration="12/03/2023", inspection_due=None)
        real_lock = maintenance_service.lock_vehicle_for_write
        contended: list[str] = []

        async def held_elsewhere(db: AsyncSession, locked_vin: str) -> None:
            # Another writer holds the row for longer than the wait, for real. Once.
            if contended:
                await real_lock(db, locked_vin)
                return
            contended.append(locked_vin)
            async with test_sessionmaker() as holder:
                await real_lock(holder, locked_vin)
                try:
                    await db.execute(text("SET LOCAL lock_timeout = '100ms'"))
                    await real_lock(db, locked_vin)
                finally:
                    await holder.rollback()

        monkeypatch.setattr(maintenance_service, "lock_vehicle_for_write", held_elsewhere)
        with (
            patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(text_))),
            caplog_only("app.services.vehicle_lock", "app.services.inspection_schedule_service"),
        ):
            r = await client.post(
                f"/api/vehicles/{vin}/registration-certificate?overwrite=true",
                headers=auth_headers,
                files=_upload(_text_pdf(text_)),
                data={"tax_codes": ["Y.1"]},
            )
        assert r.status_code == 201, r.text
        body = r.json()
        assert "first_registration_date" in body["applied"]
        assert body["taxes_created"] == ["Y.1"]
        assert contended == [vin]
        (deferred,) = problems(caplog, "app.services.inspection_schedule_service")
        assert deferred.getMessage().startswith(f"Inspection schedule sync deferred for {vin}")

        async with test_sessionmaker() as fresh:
            stored = await fresh.execute(
                select(Vehicle.first_registration_date).where(Vehicle.vin == vin)
            )
            assert stored.scalar_one() == date(2023, 3, 12)
            taxes = await fresh.execute(select(TaxRecord.tax_type).where(TaxRecord.vin == vin))
            assert len(taxes.all()) == 1


class TestRecordInspectionDue:
    """B8 for the deadline: written under the vehicle lock and reconciled in
    the same transaction, so a failed reconcile leaves the old deadline."""

    async def test_the_deadline_and_the_reconcile_are_one_transaction(
        self, client: AsyncClient, auth_headers, db_session, monkeypatch: pytest.MonkeyPatch
    ):
        from app.services import maintenance_service
        from app.services import registration_certificate_service as certificates

        vin = await _create_vehicle(client, auth_headers, registration_country="FR")

        async def _boom(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("reconcile failed")

        monkeypatch.setattr(maintenance_service, "reconcile_vehicle_unlocked", _boom)
        with pytest.raises(RuntimeError):
            await certificates.record_inspection_due(
                db_session, vin, date.today() + timedelta(days=30), overwrite=False
            )
        await db_session.rollback()
        stored = (
            await db_session.execute(select(Vehicle.inspection_due_date).where(Vehicle.vin == vin))
        ).scalar_one()
        assert stored is None

    async def test_an_unknown_vehicle_records_nothing(self, db_session):
        from app.services import registration_certificate_service as certificates

        assert (
            await certificates.record_inspection_due(
                db_session, f"{PREFIX}NOSUCHVEHICLE", date.today(), overwrite=False
            )
            is False
        )
