"""Station spend on address book entries: what each caller spent at a station.

Totals cover the caller's own and shared vehicles, archived ones included, and
the average per fuel kind is spend over quantity, counting only fills that have
both a cost and a quantity.
"""

import uuid
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, event
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.address_book import AddressBookEntry
from app.models.fuel import FuelRecord
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from app.routes.address_book import _by_spend
from app.schemas.address_book import StationFuelKind
from tests._fuel_lines import lined_columns, two_fuel_lines

API = "/api/address-book"


class Garage:
    """The vehicles and stations one test works with, all gone afterwards."""

    def __init__(self, db: AsyncSession, owner: User, reader: User) -> None:
        self.db = db
        self.owner = owner
        self.reader = reader
        suffix = uuid.uuid4().hex[:10].upper()
        # Shared read-only with the reader.
        self.shared_vin = f"STSH{suffix}000"[:17]
        # The owner's alone: the reader can't see it.
        self.hidden_vin = f"STHD{suffix}000"[:17]
        # The reader's own, archived.
        self.archived_vin = f"STAR{suffix}000"[:17]
        self.station_ids: list[int] = []

    async def build(self) -> None:
        self.db.add_all(
            [
                Vehicle(
                    vin=self.shared_vin,
                    user_id=self.owner.id,
                    nickname="Shared",
                    vehicle_type="Car",
                    year=2020,
                ),
                Vehicle(
                    vin=self.hidden_vin,
                    user_id=self.owner.id,
                    nickname="Hidden",
                    vehicle_type="Car",
                    year=2020,
                ),
                Vehicle(
                    vin=self.archived_vin,
                    user_id=self.reader.id,
                    nickname="Archived",
                    vehicle_type="Car",
                    year=2005,
                    archived_at=datetime(2025, 1, 1, tzinfo=UTC),
                ),
            ]
        )
        await self.db.flush()
        self.db.add(
            VehicleShare(
                vehicle_vin=self.shared_vin,
                user_id=self.reader.id,
                permission="read",
                shared_by=self.owner.id,
            )
        )
        await self.db.commit()

    async def station(self, name: str = "Station") -> int:
        entry = AddressBookEntry(
            business_name=f"{name} {uuid.uuid4().hex[:8]}",
            category="Gas Station",
            source="manual",
        )
        self.db.add(entry)
        await self.db.commit()
        self.station_ids.append(entry.id)
        return entry.id

    async def fill(self, station_id: int, vin: str | None = None, **fields: Any) -> None:
        self.db.add(
            FuelRecord(
                vin=vin or self.shared_vin,
                date=date(2026, 6, 1),
                station_address_book_id=station_id,
                **fields,
            )
        )
        await self.db.commit()

    async def drop(self) -> None:
        await self.db.rollback()
        vins = [self.shared_vin, self.hidden_vin, self.archived_vin]
        await self.db.execute(delete(FuelRecord).where(FuelRecord.vin.in_(vins)))
        await self.db.execute(delete(VehicleShare).where(VehicleShare.vehicle_vin.in_(vins)))
        await self.db.execute(delete(Vehicle).where(Vehicle.vin.in_(vins)))
        await self.db.execute(
            delete(AddressBookEntry).where(AddressBookEntry.id.in_(self.station_ids))
        )
        await self.db.commit()


@pytest_asyncio.fixture
async def garage(
    db_session: AsyncSession, owner_user: User, reader_user: User
) -> AsyncGenerator[Garage]:
    g = Garage(db_session, owner_user, reader_user)
    await g.build()
    yield g
    await g.drop()


async def _stats(client: AsyncClient, headers: dict[str, str], station_id: int) -> dict | None:
    response = await client.get(API, headers=headers)
    assert response.status_code == 200, response.text
    by_id = {e["id"]: e for e in response.json()["entries"]}
    return by_id[station_id]["fuel_stats"]


def _kinds(stats: dict) -> dict[str, tuple[Decimal, Decimal]]:
    return {k["kind"]: (Decimal(k["quantity"]), Decimal(k["spent"])) for k in stats["kinds"]}


@pytest.mark.integration
@pytest.mark.asyncio
class TestStationSpend:
    async def test_two_fills_total_and_average_by_volume(self, client, owner_headers, garage):
        station = await garage.station()
        await garage.fill(station, liters=Decimal("40"), cost=Decimal("60"))
        await garage.fill(station, liters=Decimal("10"), cost=Decimal("20"))

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert stats["fill_count"] == 2
        assert Decimal(stats["total_spent"]) == Decimal("80")
        # $80 over 50 L is $1.60/L. An average of the two fill prices ($1.50
        # and $2.00) would read $1.75.
        assert _kinds(stats) == {"liquid": (Decimal("50"), Decimal("80"))}

    async def test_cost_is_already_net_of_the_rebate(self, client, owner_headers, garage):
        station = await garage.station()
        await garage.fill(station, liters=Decimal("30"), cost=Decimal("55"), rebate=Decimal("5"))

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert Decimal(stats["total_spent"]) == Decimal("55")
        assert _kinds(stats) == {"liquid": (Decimal("30"), Decimal("55"))}

    async def test_a_zero_cost_fill_counts_as_zero(self, client, owner_headers, garage):
        station = await garage.station()
        await garage.fill(station, liters=Decimal("10"), cost=Decimal("0"))
        await garage.fill(station, liters=Decimal("10"), cost=Decimal("30"))

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert Decimal(stats["total_spent"]) == Decimal("30")
        # The free 10 L is in the average: $30 over 20 L.
        assert _kinds(stats) == {"liquid": (Decimal("20"), Decimal("30"))}

    async def test_a_fill_with_no_cost_counts_but_leaves_spend_and_quantity(
        self, client, owner_headers, garage
    ):
        station = await garage.station()
        await garage.fill(station, liters=Decimal("40"), cost=Decimal("60"))
        await garage.fill(station, liters=Decimal("25"), cost=None)

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert stats["fill_count"] == 2
        assert Decimal(stats["total_spent"]) == Decimal("60")
        assert _kinds(stats) == {"liquid": (Decimal("40"), Decimal("60"))}

    async def test_only_unpriced_fills_give_a_count_and_no_kinds(
        self, client, owner_headers, garage
    ):
        station = await garage.station()
        await garage.fill(station, liters=Decimal("25"), cost=None)

        stats = await _stats(client, owner_headers, station)

        assert stats == {"fill_count": 1, "total_spent": "0.00", "kinds": []}

    async def test_a_gas_fill_and_a_charge_are_two_kinds(self, client, owner_headers, garage):
        station = await garage.station()
        await garage.fill(station, liters=Decimal("40"), cost=Decimal("60"))
        await garage.fill(station, kwh=Decimal("50"), cost=Decimal("15"))

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert Decimal(stats["total_spent"]) == Decimal("75")
        assert _kinds(stats) == {
            "liquid": (Decimal("40"), Decimal("60")),
            "electric": (Decimal("50"), Decimal("15")),
        }

    async def test_a_tank_refill_with_no_litres_counts_in_spend_not_the_average(
        self, client, owner_headers, garage
    ):
        station = await garage.station()
        await garage.fill(station, propane_liters=Decimal("20"), cost=Decimal("40"))
        await garage.fill(
            station, tank_size_kg=Decimal("9.072"), tank_quantity=1, cost=Decimal("30")
        )

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert stats["fill_count"] == 2
        assert Decimal(stats["total_spent"]) == Decimal("70")
        # $40 over 20 L is $2.00/L; the refill isn't read as a liquid fill either.
        assert _kinds(stats) == {"propane": (Decimal("20"), Decimal("40"))}

    async def test_gasoline_and_diesel_average_apart(self, client, owner_headers, garage):
        station = await garage.station()
        await garage.fill(
            station, liters=Decimal("80"), cost=Decimal("120"), fuel_type_used="gasoline"
        )
        await garage.fill(
            station, liters=Decimal("50"), cost=Decimal("90"), fuel_type_used="diesel"
        )
        await garage.fill(station, liters=Decimal("10"), cost=Decimal("17"))

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert _kinds(stats) == {
            "gasoline": (Decimal("80"), Decimal("120")),
            "diesel": (Decimal("50"), Decimal("90")),
            "liquid": (Decimal("10"), Decimal("17")),
        }
        # Biggest spend first, not the alphabetical order a GROUP BY tends to give.
        assert [k["kind"] for k in stats["kinds"]] == ["gasoline", "diesel", "liquid"]

    async def test_a_tank_refill_is_propane_even_with_litres_on_the_liquid_column(
        self, client, owner_headers, garage
    ):
        station = await garage.station()
        await garage.fill(
            station,
            tank_size_kg=Decimal("9.072"),
            tank_quantity=1,
            liters=Decimal("10"),
            cost=Decimal("30"),
        )

        stats = await _stats(client, owner_headers, station)

        assert stats == {"fill_count": 1, "total_spent": "30.00", "kinds": []}

    async def test_a_litre_fill_tagged_electric_stays_out_of_the_kwh_average(
        self, client, owner_headers, garage
    ):
        station = await garage.station()
        await garage.fill(station, kwh=Decimal("50"), cost=Decimal("15"))
        await garage.fill(
            station, liters=Decimal("40"), cost=Decimal("60"), fuel_type_used="electric"
        )

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert _kinds(stats) == {
            "electric": (Decimal("50"), Decimal("15")),
            "liquid": (Decimal("40"), Decimal("60")),
        }

    async def test_hybrid_fills_are_gasoline_from_the_pump(self, client, owner_headers, garage):
        station = await garage.station()
        await garage.fill(
            station, liters=Decimal("40"), cost=Decimal("60"), fuel_type_used="gasoline"
        )
        await garage.fill(
            station, liters=Decimal("20"), cost=Decimal("30"), fuel_type_used="hybrid"
        )

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert _kinds(stats) == {"gasoline": (Decimal("60"), Decimal("90"))}

    async def test_plugin_hybrid_fills_are_gasoline_from_the_pump(
        self, client, owner_headers, garage
    ):
        station = await garage.station()
        await garage.fill(
            station, liters=Decimal("40"), cost=Decimal("60"), fuel_type_used="gasoline"
        )
        await garage.fill(
            station, liters=Decimal("10"), cost=Decimal("16"), fuel_type_used="plugin_hybrid"
        )

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert _kinds(stats) == {"gasoline": (Decimal("50"), Decimal("76"))}

    async def test_an_lpg_litre_fill_joins_the_propane_average(self, client, owner_headers, garage):
        station = await garage.station()
        await garage.fill(
            station, liters=Decimal("30"), cost=Decimal("45"), fuel_type_used="propane_lpg"
        )
        await garage.fill(station, propane_liters=Decimal("20"), cost=Decimal("40"))

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        # One propane line, litres either way: $85 over 50 L.
        assert _kinds(stats) == {"propane": (Decimal("50"), Decimal("85"))}

    async def test_zero_kwh_still_reads_as_a_charge(self, client, owner_headers, garage):
        # Any kWh value makes it electric, as in fuel analytics. Zero kWh is no
        # quantity, so it counts in spend but in no average.
        station = await garage.station()
        await garage.fill(station, kwh=Decimal("0"), liters=Decimal("40"), cost=Decimal("60"))

        stats = await _stats(client, owner_headers, station)

        assert stats == {"fill_count": 1, "total_spent": "60.00", "kinds": []}

    async def test_a_fill_with_two_fuels_stays_out_of_the_average(
        self, client, owner_headers, garage
    ):
        """An RV's diesel and propane on one record, $250 together. Its whole
        cost over the 20 L of propane read as $12.50/L propane. The cost isn't
        split per fuel, so it counts in spend and nowhere else."""
        station = await garage.station()
        await garage.fill(
            station,
            liters=Decimal("100"),
            propane_liters=Decimal("20"),
            cost=Decimal("250"),
            fuel_type_used="diesel",
        )
        await garage.fill(station, propane_liters=Decimal("10"), cost=Decimal("25"))

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert stats["fill_count"] == 2
        assert Decimal(stats["total_spent"]) == Decimal("275")
        assert _kinds(stats) == {"propane": (Decimal("10"), Decimal("25"))}

    async def test_a_fill_with_fuel_lines_stays_out_of_the_e85_average(
        self, client, owner_headers, garage
    ):
        """Two pumps on one fill-up (#344): its blended price is no one fuel's. Labelled
        e85, it read as 60 L of E85 for 75.00, so it counts in spend and nowhere else."""
        station = await garage.station()
        await garage.fill(
            station, liters=Decimal("10.000"), cost=Decimal("15.00"), fuel_type_used="e85"
        )
        await garage.fill(station, **lined_columns(two_fuel_lines()))

        stats = await _stats(client, owner_headers, station)

        assert stats is not None
        assert stats["fill_count"] == 2
        assert Decimal(stats["total_spent"]) == Decimal("75.00")
        assert _kinds(stats) == {"e85": (Decimal("10.000"), Decimal("15.00"))}

    async def test_a_charge_with_litres_on_it_stays_out_of_the_average(
        self, client, owner_headers, garage
    ):
        station = await garage.station()
        await garage.fill(station, kwh=Decimal("30"), liters=Decimal("20"), cost=Decimal("45"))

        stats = await _stats(client, owner_headers, station)

        assert stats == {"fill_count": 1, "total_spent": "45.00", "kinds": []}

    async def test_a_station_with_no_fills_has_no_stats(self, client, owner_headers, garage):
        station = await garage.station()

        assert await _stats(client, owner_headers, station) is None


@pytest.mark.integration
@pytest.mark.asyncio
class TestStationSpendScope:
    async def test_the_reader_sees_shared_and_archived_but_not_hidden_fills(
        self, client, owner_headers, reader_headers, garage
    ):
        station = await garage.station()
        await garage.fill(station, garage.shared_vin, liters=Decimal("40"), cost=Decimal("60"))
        await garage.fill(station, garage.hidden_vin, liters=Decimal("30"), cost=Decimal("90"))
        await garage.fill(station, garage.archived_vin, liters=Decimal("10"), cost=Decimal("20"))

        reader = await _stats(client, reader_headers, station)
        owner = await _stats(client, owner_headers, station)

        assert reader is not None
        assert reader["fill_count"] == 2
        assert Decimal(reader["total_spent"]) == Decimal("80")
        assert _kinds(reader) == {"liquid": (Decimal("50"), Decimal("80"))}
        # The owner has no share on the reader's archived car.
        assert owner is not None
        assert owner["fill_count"] == 2
        assert Decimal(owner["total_spent"]) == Decimal("150")

    async def test_fills_only_on_a_hidden_vehicle_give_no_stats(
        self, client, reader_headers, garage
    ):
        station = await garage.station()
        await garage.fill(station, garage.hidden_vin, liters=Decimal("30"), cost=Decimal("90"))

        assert await _stats(client, reader_headers, station) is None

    async def test_an_admin_sees_the_whole_household(self, client, admin_user_headers, garage):
        station = await garage.station()
        await garage.fill(station, garage.shared_vin, liters=Decimal("40"), cost=Decimal("60"))
        await garage.fill(station, garage.hidden_vin, liters=Decimal("30"), cost=Decimal("90"))
        await garage.fill(station, garage.archived_vin, liters=Decimal("10"), cost=Decimal("20"))

        stats = await _stats(client, admin_user_headers, station)

        assert stats is not None
        assert stats["fill_count"] == 3
        assert Decimal(stats["total_spent"]) == Decimal("170")

    async def test_one_entry_reads_its_stats_with_the_same_scope(
        self, client, reader_headers, garage
    ):
        station = await garage.station()
        await garage.fill(station, garage.shared_vin, liters=Decimal("40"), cost=Decimal("60"))
        await garage.fill(station, garage.hidden_vin, liters=Decimal("30"), cost=Decimal("90"))

        response = await client.get(f"{API}/{station}", headers=reader_headers)

        assert response.status_code == 200, response.text
        stats = response.json()["fuel_stats"]
        assert stats["fill_count"] == 1
        assert Decimal(stats["total_spent"]) == Decimal("60")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_saved_edit_answers_with_the_callers_stats(client, reader_headers, garage):
    station = await garage.station()
    await garage.fill(station, garage.shared_vin, liters=Decimal("40"), cost=Decimal("60"))
    await garage.fill(station, garage.hidden_vin, liters=Decimal("30"), cost=Decimal("90"))

    response = await client.put(
        f"{API}/{station}", json={"notes": "cheap on Tuesdays"}, headers=reader_headers
    )

    assert response.status_code == 200, response.text
    stats = response.json()["fuel_stats"]
    assert stats["fill_count"] == 1
    assert Decimal(stats["total_spent"]) == Decimal("60")


def test_kinds_sort_by_spend_then_name() -> None:
    def k(kind: str, spent: str) -> StationFuelKind:
        return StationFuelKind(kind=kind, quantity=Decimal("10"), spent=Decimal(spent))

    ordered = _by_spend([k("gasoline", "60"), k("diesel", "60"), k("electric", "90")])

    assert [x.kind for x in ordered] == ["electric", "diesel", "gasoline"]


def _statement_recorder(statements: list[str]) -> Callable[..., None]:
    def record(
        conn: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    return record


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_list_reads_every_stations_stats_in_one_query(
    client, owner_headers, garage, db_session
):
    stations = [await garage.station(f"Many {n}") for n in range(5)]
    for n, station in enumerate(stations):
        await garage.fill(station, liters=Decimal("10"), cost=Decimal(10 + n))

    engine = db_session.bind
    statements: list[str] = []
    record = _statement_recorder(statements)
    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        response = await client.get(API, headers=owner_headers)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)

    assert response.status_code == 200, response.text
    by_id = {e["id"]: e for e in response.json()["entries"]}
    assert [Decimal(by_id[s]["fuel_stats"]["total_spent"]) for s in stations] == [
        Decimal(10 + n) for n in range(5)
    ]
    fuel_reads = [s for s in statements if "fuel_records" in s.lower()]
    assert len(fuel_reads) == 1, fuel_reads
