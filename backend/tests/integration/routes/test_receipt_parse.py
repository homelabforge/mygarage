"""Integration tests for opt-in LLM fuel receipt parse."""

import asyncio
import io
import json
import math
import os
import shutil
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fuel import FuelRecord
from app.models.settings import Setting
from app.services import read_budget
from app.services.document_images import RECEIPT_FORMATS
from app.services.receipt_parse_service import receipt_is_pdf
from tests._pymupdf import pymupdf_busy


def _bmp() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (20, 20), "white").save(buffer, format="BMP")
    return buffer.getvalue()


#: A real BMP, whose DIB header size at byte 14 says it is one.
_BMP = _bmp()

#: The first bytes of a JPEG, so the upload passes the type check and OCR is what's tested.
JPEG_HEAD = b"\xff\xd8\xff\xe0"

#: The test image carries the binary and says so; a bare runner may not.
_HAS_TESSERACT = (
    shutil.which("tesseract") is not None or os.environ.get("MYGARAGE_REQUIRE_TESSERACT") == "1"
)


def _app_receipt() -> bytes:
    """A fuel stop app's receipt as a phone screenshot: a white strip on the
    app's dark frame, dashed rules, and the figures in a right-hand column."""
    font = ImageFont.load_default(size=44)
    width, height, left, right = 1320, 1500, 90, 1230
    image = Image.new("RGB", (width, height), (30, 33, 48))
    draw = ImageDraw.Draw(image)
    draw.rectangle((left, 15, right, height), fill="white")
    y = 60
    for text in ("STORE 101", "12 Main St", "Springfield, MO 65801"):
        draw.text(
            ((left + right - draw.textlength(text, font=font)) / 2, y),
            text,
            font=font,
            fill="black",
        )
        y += 56
    y += 40
    rows: list[tuple[int, str, str | None, str | None] | None] = [
        (120, "11/14/2026 Tkt #12345678", None, None),
        None,
        (120, "Qty  Name", "Price", "Total"),
        None,
        (255, "PLS", None, "42.17"),
        (285, "Pump:", "3", None),
        (285, "Gallons:", "13.059", None),
        (285, "Price / Gal:", "3.229", None),
        None,
        (120, "Subtotal", None, "42.17"),
        (120, "Sales Tax", None, "0.00"),
        (120, "Total", None, "42.17"),
        None,
        (120, "Date: 11/14/2026", None, None),
    ]
    for row in rows:
        if row is None:
            draw.text((115, y - 20), "-" * 45, font=font, fill="black")
            y += 60
            continue
        x, label, middle, end = row
        draw.text((x, y), label, font=font, fill="black")
        if middle is not None:
            draw.text((880, y), middle, font=font, fill="black")
        if end is not None:
            draw.text(
                (right - 12 - draw.textlength(end, font=font), y), end, font=font, fill="black"
            )
        y += 68
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


async def set_settings(db_session, settings_dict: dict[str, str]) -> None:
    for key, value in settings_dict.items():
        result = await db_session.execute(select(Setting).where(Setting.key == key))
        existing = result.scalar_one_or_none()
        if existing:
            existing.value = value
        else:
            db_session.add(Setting(key=key, value=value))
    await db_session.commit()


_PROMPT_KEYS = (
    "date",
    "time",
    "odometer",
    "odometer_unit",
    "volume",
    "volume_unit",
    "kwh",
    "cost",
    "price_per_unit",
    "price_volume_unit",
    "fuel_type_used",
    "notes",
    "station_name",
)


#: What Tesseract's image_to_data hands back for a page with no words on it.
_NO_WORDS: dict[str, list[Any]] = {
    k: [] for k in ("block_num", "par_num", "line_num", "text", "conf")
}


async def _parse_with_llm(
    client: AsyncClient,
    auth_headers: dict[str, str],
    vin: str,
    db_session: AsyncSession,
    llm_reply: dict[str, object],
) -> tuple[dict[str, Any], str]:
    """Run the parse route against a mocked LLM; return the draft and the system prompt."""
    await set_settings(
        db_session,
        {
            "llm_receipt_parse_enabled": "true",
            "llm_base_url": "http://127.0.0.1:11434/v1",
            "llm_model": "llama3.2",
        },
    )
    mock_response = MagicMock()
    mock_response.raise_for_status = MagicMock()
    mock_response.json = MagicMock(
        return_value={"choices": [{"message": {"content": json.dumps(llm_reply)}}]}
    )
    with patch("httpx.AsyncClient") as mock_client:
        mock_instance = AsyncMock()
        mock_instance.post = AsyncMock(return_value=mock_response)
        mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
        mock_instance.__aexit__ = AsyncMock(return_value=None)
        mock_client.return_value = mock_instance

        response = await client.post(
            f"/api/vehicles/{vin}/fuel/parse-receipt",
            data={"text": "Shell station receipt"},
            headers=auth_headers,
        )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "llm"
    payload = mock_instance.post.await_args.kwargs["json"]
    system = next(m["content"] for m in payload["messages"] if m["role"] == "system")
    return body["draft"], system


@pytest.mark.integration
@pytest.mark.asyncio
class TestReceiptParse:
    async def test_disabled_returns_403(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "false"})
        response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
            data={"text": "Shell 12.4 gal $45.50"},
            headers=auth_headers,
        )
        assert response.status_code == 403
        assert "disabled" in response.json()["detail"].lower()

    async def test_mocked_llm_returns_draft_keys(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        # Metric receipt: litres and km pass straight through to the draft.
        draft, system = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "date": "2026-08-01",
                "odometer": 12345.0,
                "odometer_unit": "km",
                "volume": 45.4,
                "volume_unit": "L",
                "kwh": None,
                "cost": 52.10,
                "price_per_unit": 1.147,
                "price_volume_unit": "L",
                "fuel_type_used": "Regular",
                "notes": None,
                "station_name": "Shell",
            },
        )

        # The prompt asks for values and units as printed, not pre-converted.
        for key in _PROMPT_KEYS:
            assert key in system
        assert "odometer_km" not in system

        assert set(draft) >= {
            "date",
            "odometer_km",
            "liters",
            "kwh",
            "cost",
            "price_per_unit",
            "fuel_type_used",
            "notes",
            "station_name",
        }
        assert draft["date"] == "2026-08-01"
        assert draft["odometer_km"] == 12345.0
        assert draft["liters"] == 45.4
        assert draft["price_per_unit"] == 1.147
        assert draft["price_basis"] == "per_volume"
        assert draft["cost"] == 52.10
        assert draft["kwh"] is None
        assert draft["station_name"] == "Shell"
        assert draft["fuel_type_used"] == "Regular"

        count = await db_session.execute(
            select(func.count())
            .select_from(FuelRecord)
            .where(
                FuelRecord.vin == test_vehicle["vin"],
                FuelRecord.notes == "Shell station receipt",
            )
        )
        assert count.scalar_one() == 0

    async def test_us_units_convert_on_the_server(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "odometer": 1000,
                "odometer_unit": "mi",
                "volume": 10,
                "volume_unit": "gal",
                "cost": 35.00,
                "price_per_unit": 3.50,
                "price_volume_unit": "gal",
            },
        )
        # Rounded to the FuelRecord column scales: odometer_km 2, liters 3,
        # price_per_unit 4.
        assert draft["liters"] == 37.854
        assert draft["odometer_km"] == 1609.34
        assert draft["price_per_unit"] == 0.9246
        # Cost is money, not a unit: it comes through untouched.
        assert draft["cost"] == 35.0

    @pytest.mark.parametrize(
        ("odometer_unit", "volume_unit", "price_unit", "expected"),
        [
            ("Kilometres", "Litres", "litre", (500.0, 40.0, 1.5)),
            ("KILOMETER", "liter", "Liters", (500.0, 40.0, 1.5)),
            ("Miles", "Gallons", "GALLON", (804.67, 151.416, 0.3963)),
            ("mile", "GAL", "gallons", (804.67, 151.416, 0.3963)),
        ],
    )
    async def test_unit_spellings_are_case_insensitive(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session,
        odometer_unit,
        volume_unit,
        price_unit,
        expected,
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "odometer": 500,
                "odometer_unit": odometer_unit,
                "volume": 40,
                "volume_unit": volume_unit,
                "price_per_unit": 1.5,
                "price_volume_unit": price_unit,
            },
        )
        assert (draft["odometer_km"], draft["liters"], draft["price_per_unit"]) == expected

    async def test_missing_or_unknown_unit_nulls_only_that_value(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                # No unit at all: we can't know km from miles, so null.
                "odometer": 1000,
                "volume": 40,
                "volume_unit": "L",
                "cost": 60,
                # Imperial gallons aren't on the list, so the price goes null
                # rather than being read as US gallons or litres.
                "price_per_unit": 1.5,
                "price_volume_unit": "imp gal",
            },
        )
        assert draft["odometer_km"] is None
        assert draft["price_per_unit"] is None
        # The values with a known unit survive their neighbours going null.
        assert draft["liters"] == 40.0
        assert draft["cost"] == 60.0

    async def test_non_numeric_values_are_null(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "odometer": True,
                "odometer_unit": "km",
                "volume": "about forty",
                "volume_unit": "L",
                "kwh": [12],
                "cost": "n/a",
                "price_per_unit": "NaN",
                "price_volume_unit": "L",
                "notes": "pump 4",
                "station_name": 76,
                "date": 20260801,
            },
        )
        assert draft["odometer_km"] is None
        assert draft["liters"] is None
        assert draft["kwh"] is None
        assert draft["cost"] is None
        assert draft["price_per_unit"] is None
        # Text fields that aren't text are null too, not a 500.
        assert draft["station_name"] is None
        assert draft["date"] is None
        assert draft["notes"] == "pump 4"

    @pytest.mark.parametrize(
        ("printed", "kept"),
        [
            # OCR reads the Loves heart logo as a copyright sign.
            ("© Loves", "Loves"),
            ("Love's Travel Stop ®", "Love's Travel Stop"),
            ("™Pilot", "Pilot"),
            ("7-Eleven", "7-Eleven"),
            ("Shell (Main St)", "Shell (Main St)"),
            ("  Circle\u00a0 K \n", "Circle K"),
            ("\ufeffShell\u200b", "Shell"),
            ("©", None),
            (" ", None),
        ],
    )
    async def test_symbols_round_the_station_name_come_off(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session,
        printed: str,
        kept: str | None,
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"station_name": printed, "notes": "© pump 4 "},
        )
        assert draft["station_name"] == kept
        # Notes keep what the receipt printed.
        assert draft["notes"] == "© pump 4 "

    async def test_the_prompt_asks_for_the_date_the_form_takes(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        _, system = await _parse_with_llm(
            client, auth_headers, test_vehicle["vin"], db_session, {"date": "2026-12-06"}
        )
        assert "YYYY-MM-DD" in system

    @pytest.mark.parametrize(
        "printed",
        [
            # As printed on the receipt: the date field took it and went red.
            "12/06/2026",
            "2026-02-30",
            "2026-12-6",
            "20261206",
            " ",
        ],
    )
    async def test_a_date_the_form_cant_take_is_null(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session, printed: str
    ):
        draft, _ = await _parse_with_llm(
            client, auth_headers, test_vehicle["vin"], db_session, {"date": printed}
        )
        assert draft["date"] is None

    async def test_an_iso_date_with_spaces_round_it_is_kept(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client, auth_headers, test_vehicle["vin"], db_session, {"date": " 2026-12-06 "}
        )
        assert draft["date"] == "2026-12-06"

    @pytest.mark.skipif(not _HAS_TESSERACT, reason="no tesseract binary on this runner")
    async def test_an_app_receipt_hands_the_model_its_gallons_and_total(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        """A fuel stop app's receipt (white strip on a dark frame, figures in a
        right-hand column) lost every figure to Tesseract's page layout, so the
        model saw a date and a store and nothing to fill in."""
        await set_settings(
            db_session,
            {
                "llm_receipt_parse_enabled": "true",
                "llm_base_url": "http://127.0.0.1:11434/v1",
                "llm_model": "llama3.2",
            },
        )
        reply = MagicMock()
        reply.raise_for_status = MagicMock()
        reply.json = MagicMock(return_value={"choices": [{"message": {"content": "{}"}}]})
        with patch("httpx.AsyncClient") as llm:
            instance = AsyncMock()
            instance.post = AsyncMock(return_value=reply)
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=None)
            llm.return_value = instance
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("receipt.jpg", _app_receipt(), "image/jpeg")},
                headers=auth_headers,
            )

        assert response.status_code == 200, response.text
        messages = instance.post.await_args.kwargs["json"]["messages"]
        sent = next(m["content"] for m in messages if m["role"] == "user")
        assert "13.059" in sent
        assert "42.17" in sent

    async def test_the_model_never_sees_the_logo_read_as_a_letter(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        """At --psm 6 Tesseract reads the Loves heart as a "C" it isn't sure
        of, and the model copied it: the station came back "C Loves"."""
        await set_settings(
            db_session,
            {
                "llm_receipt_parse_enabled": "true",
                "llm_base_url": "http://127.0.0.1:11434/v1",
                "llm_model": "llama3.2",
            },
        )
        words = {
            "block_num": [1, 1, 1, 1],
            "par_num": [1, 1, 1, 1],
            "line_num": [1, 1, 2, 2],
            "text": ["C", "Loves", "Gallons:", "6.423"],
            "conf": [62, 94, 96, 96],
        }
        photo = io.BytesIO()
        Image.new("RGB", (300, 200), "white").save(photo, format="JPEG")
        reply = MagicMock()
        reply.raise_for_status = MagicMock()
        reply.json = MagicMock(return_value={"choices": [{"message": {"content": "{}"}}]})
        with (
            patch("pytesseract.image_to_data", return_value=words),
            patch("httpx.AsyncClient") as llm,
        ):
            instance = AsyncMock()
            instance.post = AsyncMock(return_value=reply)
            instance.__aenter__ = AsyncMock(return_value=instance)
            instance.__aexit__ = AsyncMock(return_value=None)
            llm.return_value = instance
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("receipt.jpg", photo.getvalue(), "image/jpeg")},
                headers=auth_headers,
            )

        assert response.status_code == 200, response.text
        messages = instance.post.await_args.kwargs["json"]["messages"]
        sent = next(m["content"] for m in messages if m["role"] == "user")
        assert sent == "Receipt text:\nLoves\nGallons: 6.423"

    @pytest.mark.parametrize("price_unit", [None, "kWh", "gal", "L"])
    async def test_a_charge_receipt_prices_the_kwh_as_printed(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session, price_unit
    ):
        # kWh and no litres: the price is per kWh whatever unit came with it, never per gallon.
        draft, system = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"kwh": 40, "price_per_unit": 0.35, "price_volume_unit": price_unit, "cost": 14},
        )
        assert (draft["kwh"], draft["price_per_unit"], draft["price_basis"]) == (
            40.0,
            0.35,
            "per_kwh",
        )
        assert "kWh" in system

    async def test_a_receipt_with_litres_and_kwh_prices_the_litres(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "volume": 10,
                "volume_unit": "gal",
                "kwh": 40,
                "price_per_unit": 3.50,
                "price_volume_unit": "gal",
            },
        )
        assert (draft["price_per_unit"], draft["price_basis"]) == (0.9246, "per_volume")

    async def test_a_zero_kwh_beside_an_unread_volume_is_not_a_charge(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        # The volume's unit didn't read, so there are no litres, but 0 kWh doesn't make it a charge.
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "volume": 10,
                "volume_unit": "bananas",
                "kwh": 0,
                "price_per_unit": 3.50,
                "price_volume_unit": "gal",
            },
        )
        assert draft["liters"] is None
        assert (draft["price_per_unit"], draft["price_basis"]) == (0.9246, "per_volume")

    async def test_a_receipt_with_no_price_has_no_basis(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client, auth_headers, test_vehicle["vin"], db_session, {"kwh": 40, "cost": 14}
        )
        assert draft["price_per_unit"] is None
        assert draft["price_basis"] is None

    async def test_unit_from_the_wrong_family_nulls_that_value(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        # Known spellings, wrong field: km isn't a volume, L isn't a distance.
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "odometer": 1000,
                "odometer_unit": "L",
                "volume": 40,
                "volume_unit": "km",
                "price_per_unit": 1.5,
                "price_volume_unit": "mi",
                "cost": 60,
            },
        )
        assert draft["odometer_km"] is None
        assert draft["liters"] is None
        assert draft["price_per_unit"] is None
        assert draft["cost"] == 60.0

    async def test_zero_or_negative_measurements_are_null(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "odometer": 0,
                "odometer_unit": "km",
                "volume": -5,
                "volume_unit": "gal",
                # Rounds to 0.0000 at the column's scale, so it's a zero too.
                "price_per_unit": 0.00001,
                "price_volume_unit": "L",
                "cost": -10,
                "kwh": -3,
            },
        )
        assert draft["odometer_km"] is None
        assert draft["liters"] is None
        assert draft["price_per_unit"] is None
        assert draft["cost"] is None
        assert draft["kwh"] is None

    async def test_zero_cost_and_kwh_survive(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        # A free charge is a real receipt, so zero stays zero.
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"cost": 0, "kwh": 0},
        )
        assert draft["cost"] == 0.0
        assert draft["kwh"] == 0.0

    async def test_value_too_big_for_its_column_is_null(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                # Nine whole digits: fine for Decimal, too wide for NUMERIC(10, 2).
                "odometer": 123456789,
                "odometer_unit": "km",
                "volume": 1e30,
                "volume_unit": "L",
                # Ten whole digits against NUMERIC(13, 4), finite on purpose: 10**400
                # goes inf and serializes as null on its own. Mutation: skip _stored
                # for price only and this goes red.
                "price_per_unit": 1234567890,
                "price_volume_unit": "L",
                "cost": 1e30,
                # Six whole digits against NUMERIC(8, 3).
                "kwh": 123456,
            },
        )
        assert draft["odometer_km"] is None
        assert draft["liters"] is None
        assert draft["price_per_unit"] is None
        assert draft["cost"] is None
        assert draft["kwh"] is None

    @pytest.mark.parametrize(
        ("number_key", "unit_key", "unit", "draft_key"),
        [
            ("odometer", "odometer_unit", "mi", "odometer_km"),
            ("price_per_unit", "price_volume_unit", "gal", "price_per_unit"),
        ],
        ids=["odometer-mi", "price-per-gal"],
    )
    async def test_a_number_too_long_to_convert_is_null_not_a_500(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session,
        number_key: str,
        unit_key: str,
        unit: str,
        draft_key: str,
    ):
        # A million digits is past Decimal's exponent limit, so the mi and gal
        # conversions used to overflow into a 500 before any width check.
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {number_key: "9" * 1_000_010, unit_key: unit, "cost": "12"},
        )
        assert draft[draft_key] is None
        assert draft["cost"] == 12.0

    async def test_negative_zero_cost_and_kwh_come_back_as_plain_zero(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        # "-0.00" passed the >= 0 check and came back as -0.0.
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"cost": "-0.00", "kwh": -0.0},
        )
        assert draft["cost"] == 0.0
        assert draft["kwh"] == 0.0
        assert math.copysign(1.0, draft["cost"]) == 1.0
        assert math.copysign(1.0, draft["kwh"]) == 1.0

    async def test_largest_value_that_fits_survives(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        # Guard on the bound's edge: an off-by-one in the precision check nulls these.
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "odometer": "99999999.99",
                "odometer_unit": "km",
                "cost": "9999999999.99",
                "kwh": "99999.999",
            },
        )
        assert draft["odometer_km"] == 99999999.99
        assert draft["cost"] == 9999999999.99
        assert draft["kwh"] == 99999.999

    async def test_number_strings_must_be_plain_decimals(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "volume": "1_000",
                "volume_unit": "L",
                "odometer": "1e3",
                "odometer_unit": "km",
                "price_per_unit": "9e999999",
                "price_volume_unit": "gal",
                "cost": "12",
                "kwh": "12.5",
            },
        )
        assert draft["liters"] is None
        assert draft["odometer_km"] is None
        assert draft["price_per_unit"] is None
        assert draft["cost"] == 12.0
        assert draft["kwh"] == 12.5

    async def test_numeric_strings_are_numbers(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {
                "odometer": "1000",
                "odometer_unit": "mi",
                "volume": " 10.0 ",
                "volume_unit": "gal",
                "cost": "35.00",
                "kwh": "12.5",
            },
        )
        assert draft["odometer_km"] == 1609.34
        assert draft["liters"] == 37.854
        assert draft["cost"] == 35.0
        assert draft["kwh"] == 12.5

    async def test_oversized_file_returns_413(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        with patch("app.routes.fuel.MAX_RECEIPT_UPLOAD_BYTES", 16):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("receipt.jpg", b"x" * 64, "image/jpeg")},
                headers=auth_headers,
            )
        assert response.status_code == 413
        assert (
            "too large" in response.json()["detail"].lower()
            or "exceeds" in response.json()["detail"].lower()
        )

    async def test_oversize_upload_is_never_read_into_memory(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        # Patch starlette's UploadFile, NOT fastapi's. fastapi.datastructures
        # .UploadFile is a distinct subclass, but the multipart parser builds the
        # starlette base class regardless of the annotation, so patching the
        # subclass intercepts nothing (verified: await_count 1 vs 0).
        with (
            patch(
                "starlette.datastructures.UploadFile.read",
                new=AsyncMock(return_value=b""),
            ) as read_mock,
            patch("app.routes.fuel.MAX_RECEIPT_UPLOAD_BYTES", 16),
        ):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("receipt.jpg", b"x" * 64, "image/jpeg")},
                headers=auth_headers,
            )
        assert response.status_code == 413
        # The point of the fix: an oversize body is rejected on its spooled size,
        # never materialised as a full-size bytes object in memory.
        read_mock.assert_not_awaited()

    async def test_unreadable_image_reports_error_instead_of_calling_llm(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        with (
            patch(
                "app.services.document_ocr.DocumentOCRService.extract_text_from_bytes",
                new=AsyncMock(side_effect=RuntimeError("tesseract exploded")),
            ),
            # Patch the constructor, not .post: the test client is itself an
            # httpx.AsyncClient, and patching the method would break its own
            # request. The service builds a fresh client inside the call, so a
            # constructor that is never invoked proves no LLM request happened.
            patch("httpx.AsyncClient") as llm_client,
        ):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("blurry.jpg", JPEG_HEAD + b"blurry", "image/jpeg")},
                headers=auth_headers,
            )
        assert response.status_code == 400
        assert "could not read" in response.json()["detail"].lower()
        # A receipt we could not read must not spend a 60s LLM call that can
        # only come back all-null, then report success to the user.
        llm_client.assert_not_called()

    async def test_a_busy_pdf_reader_is_a_503_not_ocr_failed(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session, monkeypatch
    ):
        """The reader was only busy: Retry-After, and no LLM call on no text."""
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        with pymupdf_busy(monkeypatch), patch("httpx.AsyncClient") as llm_client:
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("receipt.pdf", b"%PDF-1.4 receipt", "application/pdf")},
                headers=auth_headers,
            )
        assert response.status_code == 503, response.text
        assert response.headers["Retry-After"] == "30"
        llm_client.assert_not_called()

    async def test_a_tiff_receipt_is_read(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        """A scanner's TIFF reached OCR before photo formats were narrowed, and
        still does: first page, inside the pixel budget."""
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        pages = [Image.new("RGB", (300, 200), "white"), Image.new("RGB", (50, 50), "black")]
        buffer = io.BytesIO()
        pages[0].save(buffer, format="TIFF", save_all=True, append_images=pages[1:])
        seen: list[tuple[int, int]] = []

        def _ocr(image: Any, *_a: Any, **_k: Any) -> dict[str, list[Any]]:
            seen.append(image.size)
            return _NO_WORDS

        with patch("pytesseract.image_to_data", side_effect=_ocr):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("scan.tiff", buffer.getvalue(), "image/tiff")},
                headers=auth_headers,
            )
        # Blank page, so nothing to read, but it reached Tesseract as the first page.
        assert seen == [(300, 200)]
        assert response.status_code == 400
        assert "could not read" in response.json()["detail"].lower()

    async def test_a_bigtiff_receipt_is_read(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        """A BigTIFF is still a TIFF to Pillow, so it reaches OCR like one."""
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        buffer = io.BytesIO()
        Image.new("RGB", (300, 200), "white").save(buffer, format="TIFF", big_tiff=True)
        assert buffer.getvalue()[:4] == b"II+\x00"
        seen: list[tuple[int, int]] = []

        def _ocr(image: Any, *_a: Any, **_k: Any) -> dict[str, list[Any]]:
            seen.append(image.size)
            return _NO_WORDS

        with patch("pytesseract.image_to_data", side_effect=_ocr):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("scan.tif", buffer.getvalue(), "image/tiff")},
                headers=auth_headers,
            )
        assert seen == [(300, 200)]
        assert response.status_code == 400
        assert "could not read" in response.json()["detail"].lower()

    @pytest.mark.parametrize(
        ("name", "data"),
        [
            pytest.param("notes.txt", b"just some text", id="text"),
            pytest.param("receipt.jpg", b"MZ\x90\x00 not a photo", id="renamed"),
            pytest.param("notes.txt", b"BMW service 40 L 60.00", id="text-starting-bm"),
        ],
    )
    async def test_a_file_that_isnt_a_receipt_is_refused(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session, name: str, data: bytes
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        with patch(
            "app.services.document_ocr.DocumentOCRService.extract_text_from_bytes",
            new=AsyncMock(return_value="never"),
        ) as ocr:
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": (name, data, "application/octet-stream")},
                headers=auth_headers,
            )
        assert response.status_code == 400
        assert response.json()["detail"] == (
            "A receipt has to be a PDF or an image: JPEG, PNG, WebP, HEIC, GIF, BMP or TIFF."
        )
        ocr.assert_not_awaited()

    @pytest.mark.parametrize(
        ("name", "data", "is_pdf"),
        [
            pytest.param("IMG_20261130_101500", JPEG_HEAD + b"photo", False, id="no-extension"),
            pytest.param("receipt.jfif", JPEG_HEAD + b"photo", False, id="jfif"),
            pytest.param("receipt.jpg", b"%PDF-1.4 a pdf", True, id="pdf-named-jpg"),
            pytest.param("receipt.pdf", JPEG_HEAD + b"photo", False, id="jpeg-named-pdf"),
            pytest.param(
                "scan.pdf", b"\x00" * 600 + b"%PDF-1.7 late marker", True, id="pdf-marker-late"
            ),
            pytest.param(
                "photo.jpg",
                JPEG_HEAD + b"Exif comment: saved from %PDF-1.4",
                False,
                id="jpeg-mentioning-pdf",
            ),
            pytest.param("scan.bmp", _BMP, False, id="bmp"),
        ],
    )
    async def test_the_bytes_decide_what_a_receipt_is(
        self,
        client: AsyncClient,
        auth_headers,
        test_vehicle,
        db_session,
        name: str,
        data: bytes,
        is_pdf: bool,
    ):
        """Phones save .jfif, .jpe or no extension, and a name can lie either way.
        The first bytes pick PyMuPDF or Pillow."""
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        with patch(
            "app.services.document_ocr.DocumentOCRService.extract_text_from_bytes",
            new=AsyncMock(return_value=""),
        ) as ocr:
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": (name, data, "application/octet-stream")},
                headers=auth_headers,
            )
        assert response.status_code == 400, response.text
        assert "could not read" in response.json()["detail"].lower()
        ocr.assert_awaited_once()
        assert ocr.await_args is not None
        assert ocr.await_args.kwargs["is_pdf"] is is_pdf

    async def test_typed_text_wins_and_the_file_is_never_checked(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        with patch(
            "app.services.receipt_parse_service.llm_client.chat_completion",
            new=AsyncMock(return_value="{}"),
        ):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                data={"text": "Shell 40 L 60.00"},
                files={"file": ("notes.txt", b"not a receipt", "text/plain")},
                headers=auth_headers,
            )
        assert response.status_code == 200, response.text

    async def test_parsing_off_is_a_403_before_any_file_check(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "false"})
        response = await client.post(
            f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
            files={"file": ("notes.txt", b"not a receipt", "text/plain")},
            headers=auth_headers,
        )
        assert response.status_code == 403

    async def test_a_receipt_photo_over_the_pixel_budget_says_so(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        buffer = io.BytesIO()
        Image.new("1", (10000, 6000), 1).save(buffer, format="PNG")
        with patch("pytesseract.image_to_data", return_value=_NO_WORDS) as ocr:
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("huge.png", buffer.getvalue(), "image/png")},
                headers=auth_headers,
            )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "photo_too_large"
        ocr.assert_not_called()

    async def test_ocr_yielding_nothing_says_so(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        # document_ocr swallows a missing OCR dependency and returns "", so this
        # is the shape a user hits when tesseract is absent, not a synthetic case.
        with patch(
            "app.services.document_ocr.DocumentOCRService.extract_text_from_bytes",
            new=AsyncMock(return_value=""),
        ):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("blank.jpg", JPEG_HEAD + b"blank", "image/jpeg")},
                headers=auth_headers,
            )
        assert response.status_code == 400
        detail = response.json()["detail"].lower()
        # Telling someone who just uploaded a photo to "provide an image" is wrong.
        assert "could not read" in detail
        assert "provide text or an image file" not in detail

    async def test_a_read_past_its_deadline_is_read_timed_out(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session, monkeypatch
    ):
        """Slow OCR ends in our own 422 before Cloudflare's default 100 s proxy timeout, and no model
        call is started on the way out."""
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", 0.2)

        async def _slow_ocr(*_a: Any, **_k: Any) -> str:
            await asyncio.sleep(3)
            return "Shell 12.4 gal $45.50"

        with (
            patch(
                "app.services.document_ocr.DocumentOCRService.extract_text_from_bytes",
                new=_slow_ocr,
            ),
            patch("httpx.AsyncClient") as llm_client,
        ):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                files={"file": ("slow.jpg", JPEG_HEAD + b"slow", "image/jpeg")},
                headers=auth_headers,
            )
        assert response.status_code == 422, response.text
        assert response.json() == {"detail": "read_timed_out"}
        llm_client.assert_not_called()

    async def test_oversized_text_returns_413(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {"llm_receipt_parse_enabled": "true"})
        with patch("app.routes.fuel.MAX_RECEIPT_TEXT_CHARS", 8):
            response = await client.post(
                f"/api/vehicles/{test_vehicle['vin']}/fuel/parse-receipt",
                data={"text": "this is longer than eight"},
                headers=auth_headers,
            )
        assert response.status_code == 413


def _saved(fmt: str, **options: Any) -> bytes:
    """A small image saved by Pillow, the way a scanner or phone app would."""
    mode = options.pop("mode", "RGB")
    buffer = io.BytesIO()
    Image.new(mode, (16, 16)).save(buffer, format=fmt, **options)
    return buffer.getvalue()


def _opens(data: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(data), formats=RECEIPT_FORMATS) as image:
            image.load()
        return True
    except Exception:  # noqa: BLE001 - any refusal means Pillow can't read it
        return False


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(_saved("JPEG"), id="jpeg"),
        pytest.param(_saved("PNG"), id="png"),
        pytest.param(_saved("WEBP"), id="webp"),
        pytest.param(_saved("HEIF"), id="heif"),
        pytest.param(_saved("GIF"), id="gif"),
        pytest.param(_saved("BMP"), id="bmp"),
        pytest.param(_saved("TIFF"), id="tiff"),
        pytest.param(_saved("TIFF", mode="I;16B"), id="tiff-big-endian"),
        pytest.param(_saved("TIFF", big_tiff=True), id="bigtiff"),
        # Pillow writes this one but can't read it back (2026-12), so it's refused.
        pytest.param(_saved("TIFF", mode="I;16B", big_tiff=True), id="bigtiff-big-endian"),
    ],
)
def test_the_receipt_signature_check_agrees_with_pillow(data: bytes) -> None:
    """A file the decoders open passes the signature check, and one they can't
    is refused up front instead of failing as "could not read any text"."""
    try:
        accepted = receipt_is_pdf(data) is False
    except HTTPException:
        accepted = False
    assert accepted is _opens(data), data[:8]


def test_number_caps_whole_digits() -> None:
    """The cap itself. Fifteen whole digits is more than any column holds, sixteen is refused."""
    from app.services.receipt_parse_service import _number

    assert _number("1" * 15) == Decimal("1" * 15)
    assert _number("-" + "1" * 15 + ".5") == Decimal("-" + "1" * 15 + ".5")
    assert _number("1" * 16) is None


def _png_bytes() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (40, 80), "white").save(out, format="PNG")
    return out.getvalue()


def _llm_response(content: str) -> MagicMock:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value={"choices": [{"message": {"content": content}}]})
    return response


# What gemma3:4b returned for a real Engen slip that prints the litres bare
# ("15.42 R 459.21") and no unit price: the rand sign as the volume's unit (the
# real reply), and an invented price (to check it is replaced).
_VISION_REPLY = json.dumps(
    {
        "date": "2026-10-24",
        "time": "8:20",
        "station_name": "Engen Zaaymans Garage",
        "fuel_type_used": "gasoline",
        "volume": "15.42",
        "volume_unit": "R",
        "cost": "459.21",
        "price_per_unit": 30.00,
        "price_volume_unit": "L",
    }
)

_VISION_SETTINGS = {
    "llm_receipt_parse_enabled": "true",
    "llm_base_url": "http://127.0.0.1:11434/v1",
    "llm_model": "qwen2.5:7b",
    "llm_vision_model": "gemma3:4b",
}


async def _upload_photo(client: AsyncClient, auth_headers, vin: str, posts: list, ocr_text: str):
    """Post a PNG to the parse route with the LLM replies in ``posts`` (in order)."""
    with (
        patch("httpx.AsyncClient") as mock_client,
        patch(
            "app.services.document_ocr.DocumentOCRService.extract_text_from_bytes",
            new=AsyncMock(return_value=ocr_text),
        ) as ocr,
    ):
        mock_instance = AsyncMock()
        mock_instance.post = AsyncMock(side_effect=posts)
        mock_instance.__aenter__ = AsyncMock(return_value=mock_instance)
        mock_instance.__aexit__ = AsyncMock(return_value=None)
        mock_client.return_value = mock_instance
        response = await client.post(
            f"/api/vehicles/{vin}/fuel/parse-receipt",
            files={"file": ("slip.png", _png_bytes(), "image/png")},
            headers=auth_headers,
        )
    assert response.status_code == 200, response.text
    return response.json()["draft"], mock_instance.post, ocr


@pytest.mark.integration
@pytest.mark.asyncio
class TestReceiptParseVision:
    async def test_photo_goes_to_the_vision_model_without_ocr(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, _VISION_SETTINGS)
        draft, post, ocr = await _upload_photo(
            client, auth_headers, test_vehicle["vin"], [_llm_response(_VISION_REPLY)], "unused"
        )
        ocr.assert_not_awaited()
        payload = post.await_args.kwargs["json"]
        assert payload["model"] == "gemma3:4b"
        assert payload["messages"][1]["content"][1]["image_url"]["url"].startswith(
            "data:image/jpeg;base64,"
        )
        assert draft["time"] == "08:20"
        assert draft["station_name"] == "Engen Zaaymans Garage"
        # The bare 15.42 is read in the household's unit, not dropped over "R".
        assert draft["liters"] in (15.42, 58.371)
        assert draft["cost"] == 459.21
        # The slip's own numbers, not the model's invented 30.00.
        assert draft["price_per_unit"] == round(459.21 / draft["liters"], 4)

    async def test_blank_vision_model_keeps_the_ocr_path(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {**_VISION_SETTINGS, "llm_vision_model": ""})
        reply = _llm_response(json.dumps({"volume": 15.42, "volume_unit": "L", "cost": 459.21}))
        draft, post, ocr = await _upload_photo(
            client, auth_headers, test_vehicle["vin"], [reply], "15.42 R 459.21"
        )
        ocr.assert_awaited_once()
        payload = post.await_args.kwargs["json"]
        assert payload["model"] == "qwen2.5:7b"
        assert isinstance(payload["messages"][1]["content"], str)
        assert draft["liters"] == 15.42

    async def test_external_endpoint_never_gets_the_photo(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        await set_settings(db_session, {**_VISION_SETTINGS, "llm_base_url": "https://1.1.1.1/v1"})
        reply = _llm_response(json.dumps({"volume": 15.42, "volume_unit": "L"}))
        _, post, ocr = await _upload_photo(
            client, auth_headers, test_vehicle["vin"], [reply], "15.42"
        )
        ocr.assert_awaited_once()
        assert post.await_count == 1
        assert isinstance(post.await_args.kwargs["json"]["messages"][1]["content"], str)

    async def test_failed_vision_call_falls_back_to_ocr_and_the_text_model(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        import httpx

        await set_settings(db_session, _VISION_SETTINGS)
        reply = _llm_response(json.dumps({"volume": 15.42, "volume_unit": "L", "cost": 459.21}))
        draft, post, ocr = await _upload_photo(
            client,
            auth_headers,
            test_vehicle["vin"],
            [httpx.ConnectError("model not found"), reply],
            "Unleaded 95 P 7 15.42 R 459.21",
        )
        ocr.assert_awaited_once()
        assert post.await_args_list[1].kwargs["json"]["model"] == "qwen2.5:7b"
        assert draft["price_per_unit"] == 29.7802


@pytest.mark.integration
@pytest.mark.asyncio
class TestReceiptDraftSettling:
    async def test_missing_price_is_total_over_volume(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"volume": 11.702, "volume_unit": "L", "cost": 347.43},
        )
        assert draft["price_per_unit"] == 29.6898

    async def test_missing_cost_or_volume_comes_from_the_other_two(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"volume": 5.36, "volume_unit": "L", "price_per_unit": 29.69, "price_volume_unit": "L"},
        )
        assert draft["cost"] == 159.14
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"cost": 342.83, "price_per_unit": 29.69, "price_volume_unit": "L"},
        )
        assert draft["liters"] == 11.547

    @pytest.mark.parametrize(
        ("printed", "expected"),
        [
            ("08:20", "08:20"),
            ("8:05 AM", "08:05"),
            ("4:03 PM", "16:03"),
            ("12:10 am", "00:10"),
            ("12:30 PM", "12:30"),
            ("15:37:21", "15:37"),
            ("13:00 PM", None),
            ("25:00", None),
        ],
    )
    async def test_time_is_canonical_hh_mm(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session, printed, expected
    ):
        draft, system = await _parse_with_llm(
            client, auth_headers, test_vehicle["vin"], db_session, {"time": printed}
        )
        assert draft["time"] == expected
        assert "gasoline" in system


@pytest.mark.integration
@pytest.mark.asyncio
class TestReceiptVolumeUnitFallback:
    async def _user_volume_unit(self, client: AsyncClient, auth_headers) -> str:
        """The shared test user's volume unit, read rather than set (see test_unit_preferences)."""
        from app.utils.unit_resolution import base_preset_for

        r = await client.get("/api/auth/me", headers=auth_headers)
        assert r.status_code == 200, r.text
        me = r.json()
        return me["unit_volume"] or base_preset_for(me["unit_preference"]).volume

    @pytest.mark.parametrize("printed", [None, "", "R", "$", "ZAR"])
    async def test_bare_volume_is_read_in_the_households_unit(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session, printed
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"volume": 15.42, "volume_unit": printed, "cost": 459.21},
        )
        unit = await self._user_volume_unit(client, auth_headers)
        expected = {"L": 15.42, "gal_us": 58.371}[unit]
        assert draft["liters"] == expected

    @pytest.mark.parametrize("printed", ["imp gal", "kWh", "litros?", "km"])
    async def test_a_volume_unit_we_cant_read_still_nulls_the_volume(
        self, client: AsyncClient, auth_headers, test_vehicle, db_session, printed
    ):
        draft, _ = await _parse_with_llm(
            client,
            auth_headers,
            test_vehicle["vin"],
            db_session,
            {"volume": 15.42, "volume_unit": printed, "cost": 459.21},
        )
        assert draft["liters"] is None
        assert draft["cost"] == 459.21


def test_a_dd_mm_yy_slip_date_read_as_yy_mm_dd_is_put_right() -> None:
    """ "22-10-26" (22 Oct 2026) comes back from the model as 2026-10-22's mirror."""
    from datetime import date

    from app.services.receipt_parse_service import _date

    today = date(2026, 11, 2)
    assert _date("2022-10-26", today) == "2026-10-22"
    assert _date("2025-10-26", today) == "2026-10-25"
    # Already recent, or a mirror that isn't recent either: as given.
    assert _date("2026-10-24", today) == "2026-10-24"
    assert _date("2024-03-15", today) == "2024-03-15"
    # A future date ("27-10-26" read as 2027-10-26) is mirrored too.
    assert _date("2027-10-26", today) == "2026-10-27"
    # But only into the recent past: never a future mirror, nor an impossible date.
    assert _date("2030-12-26", today) == "2030-12-26"
    assert _date("2031-02-26", today) == "2031-02-26"
    # Not an ISO date at all: untouched, as before.
    # Not an ISO date at all: null, as upstream's _iso_date has it.
    assert _date("24/10/2026", today) is None
    assert _date(None, today) is None


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        # How gemma4:e4b returned the TOTAL Tokai slip (IMG_5610).
        ("R2, 344.60", Decimal("2344.60")),
        ("R29.37", Decimal("29.37")),
        ("R29.37/L", Decimal("29.37")),
        ("79.830 L", Decimal("79.830")),
        ("R2,344.60", Decimal("2344.60")),
        ("R 2 344.60", Decimal("2344.60")),
        ("2.344,60", Decimal("2344.60")),
        ("29.37 ZAR", Decimal("29.37")),
        ("€1.859", Decimal("1.859")),
        ("1,85", Decimal("1.85")),
        ("1,234,567.89", Decimal("1234567.89")),
        ("121 264 km", Decimal("121264")),
        # 1859 or 1.859? Null, not a guess.
        ("1,859", None),
        ("1,2,3", None),
        ("2 34.60", None),
        ("R", None),
        ("1_000", None),
        ("1e3", None),
    ],
)
def test_amounts_are_read_as_printed(printed: str, expected: Decimal | None) -> None:
    from app.services.receipt_parse_service import _number

    assert _number(printed) == expected


def test_a_price_with_a_currency_for_its_unit_is_per_the_volume_unit() -> None:
    """IMG_5610 as gemma4:e4b read it: money as printed, price unit "R"."""
    from datetime import date

    from app.services.receipt_parse_service import _build_draft

    draft = _build_draft(
        {
            "date": "2026-11-10",
            "time": "08:15",
            "volume": 79.83,
            "volume_unit": "Litre(s)",
            "cost": "R2, 344.60",
            "price_per_unit": "R29.37",
            "price_volume_unit": "R",
        },
        "L",
        today=date(2026, 11, 10),
    )
    assert draft["liters"] == Decimal("79.830")
    assert draft["cost"] == Decimal("2344.60")
    assert draft["price_per_unit"] == Decimal("29.370")


@pytest.mark.parametrize("printed", ["per L", "/L", "/ litre", "Per Litre"])
def test_a_price_unit_written_as_per_unit_is_read(printed: str) -> None:
    from app.services.receipt_parse_service import _unit

    assert _unit(printed, ("L", "gal")) == "L"


def test_a_price_unit_we_cannot_convert_still_nulls_the_price() -> None:
    from app.services.receipt_parse_service import _build_draft

    draft = _build_draft(
        {"volume": 40, "volume_unit": "L", "price_per_unit": 1.5, "price_volume_unit": "imp gal"},
        "L",
    )
    assert draft["price_per_unit"] is None
