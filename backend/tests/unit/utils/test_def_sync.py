"""
Unit tests for DEF sync utility.

Tests auto-syncing of DEF observation records from fuel records.
"""

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.def_record import DEFRecord
from app.models.fuel import FuelRecord
from app.utils.def_sync import (
    delete_def_for_fuel_record,
    follow_fuel_edit,
    sync_def_from_fuel_record,
)
from tests._logged import CaplogOnly, problems


@pytest_asyncio.fixture
async def clean_def_records(db_session: AsyncSession, test_vehicle):
    """Clean up DEF records for test vehicle before each test."""
    await db_session.execute(delete(DEFRecord).where(DEFRecord.vin == test_vehicle["vin"]))
    await db_session.commit()
    yield
    await db_session.execute(delete(DEFRecord).where(DEFRecord.vin == test_vehicle["vin"]))
    await db_session.commit()


@pytest_asyncio.fixture
async def fuel_record_ids(db_session: AsyncSession, test_vehicle) -> AsyncIterator[list[int]]:
    """Two real fuel records to act as sync origins.

    def_records.origin_fuel_record_id is a real FK and the engine enforces
    it (foreign_keys=ON) — fabricated ids like 999 are rejected, exactly as
    they would be in production.
    """
    records = [
        FuelRecord(
            vin=test_vehicle["vin"],
            date=date(2024, 6, 15),
            odometer_km=Decimal("80467.20"),
            liters=Decimal("40.000"),
            is_full_tank=True,
        ),
        FuelRecord(
            vin=test_vehicle["vin"],
            date=date(2024, 7, 1),
            odometer_km=Decimal("82076.34"),
            liters=Decimal("38.000"),
            is_full_tank=True,
        ),
    ]
    db_session.add_all(records)
    await db_session.commit()
    ids = [r.id for r in records]
    yield ids
    await db_session.execute(delete(FuelRecord).where(FuelRecord.id.in_(ids)))
    await db_session.commit()


@pytest.mark.integration
@pytest.mark.def_records
@pytest.mark.asyncio
class TestDEFSync:
    """Test DEF sync utility functions."""

    async def test_sync_creates_new_record(
        self, db_session: AsyncSession, test_vehicle, clean_def_records, fuel_record_ids
    ):
        """Test that sync creates a new DEF record with correct entry_type."""
        result = await sync_def_from_fuel_record(
            db=db_session,
            vin=test_vehicle["vin"],
            date=date(2024, 6, 15),
            odometer_km=Decimal("80467.20"),
            fill_level=Decimal("0.75"),
            fuel_record_id=fuel_record_ids[0],
        )

        assert result is not None
        assert result.vin == test_vehicle["vin"]
        assert result.date == date(2024, 6, 15)
        assert result.odometer_km == Decimal("80467.20")
        assert result.fill_level == Decimal("0.75")
        assert result.entry_type == "auto_fuel_sync"
        assert result.origin_fuel_record_id == fuel_record_ids[0]

    async def test_sync_updates_existing_record(
        self, db_session: AsyncSession, test_vehicle, clean_def_records, fuel_record_ids
    ):
        """Test that sync updates an existing auto-synced record by origin_fuel_record_id."""
        # Create initial
        initial = await sync_def_from_fuel_record(
            db=db_session,
            vin=test_vehicle["vin"],
            date=date(2024, 6, 15),
            odometer_km=Decimal("80467.20"),
            fill_level=Decimal("0.75"),
            fuel_record_id=fuel_record_ids[0],
        )
        assert initial is not None
        initial_id = initial.id

        # Update with new values
        updated = await sync_def_from_fuel_record(
            db=db_session,
            vin=test_vehicle["vin"],
            date=date(2024, 6, 20),
            odometer_km=Decimal("81271.67"),
            fill_level=Decimal("0.50"),
            fuel_record_id=fuel_record_ids[0],
        )

        assert updated is not None
        assert updated.id == initial_id  # Same record updated
        assert updated.fill_level == Decimal("0.50")
        assert updated.date == date(2024, 6, 20)
        assert updated.odometer_km == Decimal("81271.67")

    async def test_sync_with_none_mileage(
        self, db_session: AsyncSession, test_vehicle, clean_def_records, fuel_record_ids
    ):
        """Test that sync works when mileage is None."""
        result = await sync_def_from_fuel_record(
            db=db_session,
            vin=test_vehicle["vin"],
            date=date(2024, 7, 1),
            odometer_km=None,
            fill_level=Decimal("0.50"),
            fuel_record_id=fuel_record_ids[0],
        )

        assert result is not None
        assert result.odometer_km is None
        assert result.fill_level == Decimal("0.50")

    async def test_sync_different_fuel_records_create_separate(
        self, db_session: AsyncSession, test_vehicle, clean_def_records, fuel_record_ids
    ):
        """Test that syncs for different fuel records create separate DEF records."""
        result1 = await sync_def_from_fuel_record(
            db=db_session,
            vin=test_vehicle["vin"],
            date=date(2024, 6, 1),
            odometer_km=Decimal("78857.66"),
            fill_level=Decimal("0.90"),
            fuel_record_id=fuel_record_ids[0],
        )

        result2 = await sync_def_from_fuel_record(
            db=db_session,
            vin=test_vehicle["vin"],
            date=date(2024, 7, 1),
            odometer_km=Decimal("82076.34"),
            fill_level=Decimal("0.60"),
            fuel_record_id=fuel_record_ids[1],
        )

        assert result1 is not None
        assert result2 is not None
        assert result1.id != result2.id
        assert result1.origin_fuel_record_id == fuel_record_ids[0]
        assert result2.origin_fuel_record_id == fuel_record_ids[1]


@pytest.mark.integration
@pytest.mark.def_records
@pytest.mark.asyncio
class TestDeleteDEFForFuelRecord:
    """Test deleting DEF records linked to a fuel record."""

    async def test_delete_returns_count(
        self, db_session: AsyncSession, test_vehicle, clean_def_records, fuel_record_ids
    ):
        """Test that delete returns the number of records deleted."""
        # Create a linked DEF record
        await sync_def_from_fuel_record(
            db=db_session,
            vin=test_vehicle["vin"],
            date=date(2024, 8, 1),
            odometer_km=Decimal("88513.92"),
            fill_level=Decimal("0.80"),
            fuel_record_id=fuel_record_ids[0],
        )

        count = await delete_def_for_fuel_record(
            db=db_session, vin=test_vehicle["vin"], fuel_record_id=fuel_record_ids[0]
        )
        await db_session.commit()  # Caller must commit

        assert count == 1

        # Verify record is gone
        result = await db_session.execute(
            select(DEFRecord).where(DEFRecord.origin_fuel_record_id == fuel_record_ids[0])
        )
        assert result.scalar_one_or_none() is None

    async def test_delete_returns_zero_when_no_linked(self, db_session: AsyncSession):
        """Test that delete returns 0 when no linked records exist."""
        # Deleting by a nonexistent id is legal (no FK check on DELETE) - stays literal.
        count = await delete_def_for_fuel_record(
            db=db_session, vin="NOSUCHVIN", fuel_record_id=99999
        )
        await db_session.commit()

        assert count == 0

    async def test_delete_does_not_commit(
        self, db_session: AsyncSession, test_vehicle, clean_def_records, fuel_record_ids
    ):
        """Test that delete does NOT commit — caller manages transaction."""
        # Create a linked DEF record
        await sync_def_from_fuel_record(
            db=db_session,
            vin=test_vehicle["vin"],
            date=date(2024, 9, 1),
            odometer_km=Decimal("90122.85"),
            fill_level=Decimal("0.65"),
            fuel_record_id=fuel_record_ids[0],
        )

        count = await delete_def_for_fuel_record(
            db=db_session, vin=test_vehicle["vin"], fuel_record_id=fuel_record_ids[0]
        )
        assert count == 1

        # Rollback instead of commit — record should still exist
        await db_session.rollback()

        result = await db_session.execute(
            select(DEFRecord).where(DEFRecord.origin_fuel_record_id == fuel_record_ids[0])
        )
        record = result.scalar_one_or_none()
        assert record is not None, "Record should still exist after rollback"


async def _two_def_records(db: AsyncSession, vin: str, fuel_id: int) -> None:
    """What old data can hold: two DEF records one fill-up wrote."""
    for level in ("0.50", "0.60"):
        db.add(
            DEFRecord(
                vin=vin,
                date=date(2024, 6, 15),
                fill_level=Decimal(level),
                entry_type="auto_fuel_sync",
                origin_fuel_record_id=fuel_id,
            )
        )
    await db.commit()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_fill_up_with_two_def_records_fails_loudly_and_says_why(
    db_session: AsyncSession,
    test_vehicle,
    clean_def_records,
    fuel_record_ids: list[int],
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
) -> None:
    """Saving a DEF level can't pick one; the user sees a 500, so the log has to explain it."""
    vin = test_vehicle["vin"]
    fuel_id = fuel_record_ids[0]
    await _two_def_records(db_session, vin, fuel_id)

    with caplog_only("app.utils.def_sync"), pytest.raises(MultipleResultsFound):
        await sync_def_from_fuel_record(
            db_session, vin, date(2024, 6, 16), Decimal("80500"), Decimal("0.7"), fuel_id
        )
    await db_session.rollback()

    # 4fcf4a63: raised with nothing logged
    [logged] = problems(caplog, "app.utils.def_sync")
    message = logged.getMessage()
    assert str(fuel_id) in message and vin in message, message
    assert "delete the extra one from the DEF page" in message, message


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_fill_up_edit_with_two_def_records_moves_neither_and_says_why(
    db_session: AsyncSession,
    test_vehicle,
    clean_def_records,
    fuel_record_ids: list[int],
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
) -> None:
    """The normal fuel form sends no DEF level, so the edit goes through without them."""
    vin = test_vehicle["vin"]
    fuel_id = fuel_record_ids[0]
    await _two_def_records(db_session, vin, fuel_id)

    with caplog_only("app.utils.def_sync"):
        # 1d79768c: raised MultipleResultsFound, a 500 on the fuel edit
        await follow_fuel_edit(db_session, vin, fuel_id, date(2024, 6, 16), Decimal("80500"))
    await db_session.commit()

    [logged] = problems(caplog, "app.utils.def_sync")
    message = logged.getMessage()
    assert str(fuel_id) in message and vin in message, message
    assert "delete the extra one from the DEF page" in message, message
    db_session.expire_all()
    left = await db_session.scalars(
        select(DEFRecord)
        .where(DEFRecord.origin_fuel_record_id == fuel_id)
        .order_by(DEFRecord.fill_level)
    )
    assert [(r.date, r.odometer_km, r.fill_level) for r in left.all()] == [
        (date(2024, 6, 15), None, Decimal("0.50")),
        (date(2024, 6, 15), None, Decimal("0.60")),
    ]
