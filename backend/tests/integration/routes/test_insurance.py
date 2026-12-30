"""Household insurance policies: the API, its access rules and its money rules.

A policy is a household record covering several vehicles. Access DERIVES from
those vehicles (see `InsuranceService`), so most of this file is the matrix of
who may do what, plus the allocation invariant that keeps a policy's premium
and its vehicles' shares from drifting apart.
"""

import asyncio
import csv
import io
import logging
import os
import shutil
import time
import warnings
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch

import pymupdf
import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import AsyncClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import pdf_worker
from app.models.insurance import InsuranceCoverage, InsurancePolicy
from app.models.reminder import Reminder
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from app.routes.insurance import PARTIAL_SCAN_WARNING
from app.services import document_images, document_ocr, read_budget
from app.services.document_ocr import ScanText
from app.services.document_reader_service import AI_READING_NOT_CONFIGURED, DocumentReadResult
from app.services.llm_client import CheckedEndpoint
from app.utils.household_time import household_today
from tests._logged import CaplogOnly
from tests._policy_scope import PolicyScope
from tests._pymupdf import drain_pymupdf_thread, pymupdf_busy, rendered

SECOND_VIN = "INS2NDVEH00000001"
FOREIGN_VIN = "INSFOREIGN0000001"
API = "/api/insurance/policies"


policies = PolicyScope()


@pytest_asyncio.fixture(autouse=True)
async def _clean_slate(db_session: AsyncSession):
    """Every policy a test makes goes afterwards, and the tests read only their
    own. Emptying the table instead would also delete other tests' leaked rows
    before the leak guard saw them."""
    await policies.start(db_session)
    yield
    await db_session.rollback()
    await policies.drop(db_session)
    # Every row these tests add goes again: a leftover vehicle changes other
    # suites' lists and counts.
    await db_session.execute(delete(Vehicle).where(Vehicle.vin.in_([SECOND_VIN, FOREIGN_VIN])))
    await db_session.commit()


async def _vehicle(db: AsyncSession, vin: str, owner: User, nickname: str) -> Vehicle:
    vehicle = (await db.execute(select(Vehicle).where(Vehicle.vin == vin))).scalar_one_or_none()
    if vehicle is None:
        vehicle = Vehicle(
            vin=vin, user_id=owner.id, nickname=nickname, vehicle_type="Car", year=2020
        )
        db.add(vehicle)
    vehicle.user_id = owner.id
    vehicle.archived_at = None
    await db.commit()
    return vehicle


@pytest_asyncio.fixture
async def second_vehicle(db_session: AsyncSession, owner_user: User, owned_vehicle) -> Vehicle:
    """Another vehicle of the SAME owner, with no shares at all."""
    return await _vehicle(db_session, SECOND_VIN, owner_user, "Second")


@pytest_asyncio.fixture
async def foreign_vehicle(db_session: AsyncSession, unrelated_user: User) -> Vehicle:
    """A vehicle the owner has nothing to do with."""
    return await _vehicle(db_session, FOREIGN_VIN, unrelated_user, "Foreign")


def _body(vehicles: list[dict] | None = None, **over) -> dict:
    today = household_today()
    return {
        "provider": "Progressive",
        "policy_number": "P-100",
        "start_date": (today - timedelta(days=30)).isoformat(),
        "end_date": (today + timedelta(days=150)).isoformat(),
        "premium_amount": "600.00",
        "premium_frequency": "Semi-Annual",
        "vehicles": vehicles or [],
    } | over


def _on(vin: str, **over) -> dict:
    return {"vin": vin, "policy_type": "Full Coverage"} | over


async def _create(client: AsyncClient, headers, vehicles=None, **over) -> dict:
    response = await client.post(API, json=_body(vehicles, **over), headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.integration
@pytest.mark.asyncio
class TestOnePolicyManyVehicles:
    async def test_a_policy_lists_its_vehicles_beneath_it_with_an_even_split(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        policy = await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin), _on(SECOND_VIN, policy_type="Liability")],
        )

        assert policy["premium_amount"] == "600.00"
        assert [(v["vin"], v["policy_type"], v["effective_share"]) for v in policy["vehicles"]] == [
            (owned_vehicle.vin, "Full Coverage", "300.00"),
            (SECOND_VIN, "Liability", "300.00"),
        ]
        assert policy["status"] == "active"

    async def test_the_vehicle_tab_sees_the_same_policy(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        created = await _create(client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)])

        response = await client.get(f"/api/vehicles/{SECOND_VIN}/insurance", headers=owner_headers)

        assert response.status_code == 200
        assert [p["id"] for p in response.json()] == [created["id"]]
        assert len(response.json()[0]["vehicles"]) == 2

    async def test_named_fields_live_at_both_levels_and_omitting_them_leaves_them_alone(
        self, client, owner_headers, owned_vehicle
    ):
        policy = await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin, fields=[{"label": "Collision Deductible", "value": "$500"}])],
            fields=[{"label": "Agent Phone", "value": "555-0100"}],
        )
        assert policy["fields"] == [{"label": "Agent Phone", "value": "555-0100"}]
        assert policy["vehicles"][0]["fields"] == [
            {"label": "Collision Deductible", "value": "$500"}
        ]

        # A PUT that does not mention `fields` must not clear them...
        kept = await client.put(
            f"{API}/{policy['id']}", json={"notes": "renews in spring"}, headers=owner_headers
        )
        assert kept.json()["fields"] == [{"label": "Agent Phone", "value": "555-0100"}]
        assert kept.json()["vehicles"][0]["fields"][0]["label"] == "Collision Deductible"

        # ...and an explicit empty list does.
        cleared = await client.put(
            f"{API}/{policy['id']}", json={"fields": []}, headers=owner_headers
        )
        assert cleared.json()["fields"] == []
        assert cleared.json()["vehicles"][0]["fields"] != []

    async def test_validation_names_the_field(self, client, owner_headers, owned_vehicle):
        bad_type = await client.post(
            API,
            json=_body([_on(owned_vehicle.vin, policy_type="Umbrella")]),
            headers=owner_headers,
        )
        assert bad_type.status_code == 422, "a bad type used to surface as a 409 from the CHECK"

        today = household_today()
        backwards = await client.post(
            API,
            json=_body(
                start_date=today.isoformat(), end_date=(today - timedelta(days=1)).isoformat()
            ),
            headers=owner_headers,
        )
        assert backwards.status_code == 422

    async def test_requires_authentication(self, client):
        assert (await client.get(API)).status_code == 401


@pytest.mark.integration
@pytest.mark.asyncio
class TestAllocationInvariant:
    async def test_fully_explicit_shares_must_add_up_to_the_premium(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        response = await client.post(
            API,
            json=_body(
                [
                    _on(owned_vehicle.vin, premium_share="300.00"),
                    _on(SECOND_VIN, premium_share="200.00"),
                ]
            ),
            headers=owner_headers,
        )
        assert response.status_code == 422
        assert "500" in response.text and "600" in response.text

    async def test_changing_the_premium_on_fixed_shares_needs_a_strategy(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        policy = await _create(
            client,
            owner_headers,
            [
                _on(owned_vehicle.vin, premium_share="400.00"),
                _on(SECOND_VIN, premium_share="200.00"),
            ],
        )
        url = f"{API}/{policy['id']}"

        refused = await client.put(url, json={"premium_amount": "900.00"}, headers=owner_headers)
        assert refused.status_code == 422

        rescaled = await client.put(
            url,
            json={"premium_amount": "900.00", "share_strategy": "rescale"},
            headers=owner_headers,
        )
        assert [v["premium_share"] for v in rescaled.json()["vehicles"]] == ["600.00", "300.00"]

        evened = await client.put(
            url,
            json={"premium_amount": "1000.00", "share_strategy": "reset_even"},
            headers=owner_headers,
        )
        assert [v["effective_share"] for v in evened.json()["vehicles"]] == ["500.00", "500.00"]

    async def test_the_form_can_add_a_vehicle_and_raise_the_premium_in_one_save(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        policy = await _create(
            client, owner_headers, [_on(owned_vehicle.vin, premium_share="600.00")]
        )

        saved = await client.put(
            f"{API}/{policy['id']}",
            json={
                "premium_amount": "900.00",
                "vehicles": [
                    _on(owned_vehicle.vin, premium_share="600.00"),
                    _on(SECOND_VIN, premium_share="300.00"),
                ],
            },
            headers=owner_headers,
        )

        assert saved.status_code == 200, saved.text
        assert [v["effective_share"] for v in saved.json()["vehicles"]] == ["600.00", "300.00"]

    async def test_attach_and_detach_leave_the_other_vehicles_shares_alone(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        policy = await _create(client, owner_headers, [_on(owned_vehicle.vin)])  # 600, even split
        url = f"{API}/{policy['id']}/vehicles"

        attached = (
            await client.post(
                url, json=_on(SECOND_VIN, premium_share="250.00"), headers=owner_headers
            )
        ).json()
        assert attached["premium_amount"] == "850.00"
        assert [v["effective_share"] for v in attached["vehicles"]] == ["600.00", "250.00"]

        link_id = attached["vehicles"][1]["id"]
        detached = (await client.delete(f"{url}/{link_id}", headers=owner_headers)).json()
        assert detached["premium_amount"] == "600.00"
        assert [v["effective_share"] for v in detached["vehicles"]] == ["600.00"]


@pytest.mark.integration
@pytest.mark.asyncio
class TestAccessDerivesFromTheVehicles:
    async def test_who_can_see_a_policy(
        self,
        client,
        owner_headers,
        reader_headers,
        writer_headers,
        unrelated_headers,
        admin_user_headers,
        owned_vehicle,
    ):
        policy = await _create(client, owner_headers, [_on(owned_vehicle.vin)])
        url = f"{API}/{policy['id']}"

        for headers in (owner_headers, reader_headers, writer_headers, admin_user_headers):
            assert (await client.get(url, headers=headers)).status_code == 200
        # 404, not 403: to someone with no covered vehicle the policy does not exist.
        assert (await client.get(url, headers=unrelated_headers)).status_code == 404
        listed = (await client.get(API, headers=unrelated_headers)).json()
        assert policy["id"] not in [p["id"] for p in listed]

    async def test_a_vehicle_the_caller_cannot_see_is_only_a_count(
        self, client, owner_headers, reader_headers, owned_vehicle, second_vehicle
    ):
        policy = await _create(client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)])

        seen = (await client.get(f"{API}/{policy['id']}", headers=reader_headers)).json()

        assert [v["vin"] for v in seen["vehicles"]] == [owned_vehicle.vin]
        assert seen["other_vehicle_count"] == 1
        assert seen["can_edit"] is False

    async def test_policy_writes_need_write_on_every_covered_vehicle(
        self, client, owner_headers, writer_headers, reader_headers, owned_vehicle, second_vehicle
    ):
        # The writer can write `owned_vehicle` but has no access to the second.
        policy = await _create(client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)])
        url = f"{API}/{policy['id']}"

        assert (
            await client.put(url, json={"notes": "x"}, headers=writer_headers)
        ).status_code == 403
        assert (await client.delete(url, headers=writer_headers)).status_code == 403
        assert (
            await client.put(url, json={"notes": "x"}, headers=reader_headers)
        ).status_code == 403
        assert (
            await client.put(url, json={"notes": "x"}, headers=owner_headers)
        ).status_code == 200

    async def test_moving_money_is_a_policy_write_but_a_deductible_is_a_vehicle_write(
        self, client, owner_headers, writer_headers, reader_headers, owned_vehicle, second_vehicle
    ):
        policy = await _create(client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)])
        link_id = policy["vehicles"][0]["id"]
        link_url = f"{API}/{policy['id']}/vehicles/{link_id}"

        # Setting a share shrinks the OTHER vehicle's computed share, and the
        # writer has no business with that vehicle.
        money = await client.patch(
            link_url, json={"premium_share": "550.00"}, headers=writer_headers
        )
        assert money.status_code == 403

        plain = await client.patch(link_url, json={"deductible": "250.00"}, headers=writer_headers)
        assert plain.status_code == 200, plain.text
        assert plain.json()["vehicles"][0]["deductible"] == "250.00"

        read_only = await client.patch(
            link_url, json={"deductible": "1.00"}, headers=reader_headers
        )
        assert read_only.status_code == 403

    async def test_a_vehicle_you_cannot_write_cannot_be_put_on_your_policy(
        self, client, owner_headers, owned_vehicle, foreign_vehicle
    ):
        refused = await client.post(
            API, json=_body([_on(owned_vehicle.vin), _on(FOREIGN_VIN)]), headers=owner_headers
        )
        assert refused.status_code == 403

    async def test_a_policy_with_no_vehicles_belongs_to_its_creator_and_admins(
        self, client, owner_headers, writer_headers, admin_user_headers, owned_vehicle
    ):
        umbrella = await _create(client, owner_headers, provider="Umbrella Co")
        url = f"{API}/{umbrella['id']}"

        assert (await client.get(url, headers=owner_headers)).status_code == 200
        assert (await client.get(url, headers=admin_user_headers)).status_code == 200
        assert (await client.get(url, headers=writer_headers)).status_code == 404

    async def test_auth_disabled_has_full_access(
        self, client, owner_headers, owned_vehicle, set_auth_mode
    ):
        umbrella = await _create(client, owner_headers, provider="Umbrella Co")
        await set_auth_mode("none")

        assert (await client.get(f"{API}/{umbrella['id']}")).status_code == 200
        created = await client.post(API, json=_body([_on(owned_vehicle.vin)], policy_number="N-1"))
        assert created.status_code == 201
        assert created.json()["created_by_user_id"] is None


@pytest.mark.integration
@pytest.mark.asyncio
class TestRenewReplaceAndHistory:
    async def test_a_renewal_can_be_entered_early_and_allocates_the_whole_new_premium(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        old = await _create(
            client,
            owner_headers,
            [
                _on(owned_vehicle.vin, premium_share="300.00", deductible="500.00"),
                _on(SECOND_VIN, premium_share="300.00"),
            ],
            fields=[{"label": "Agent Phone", "value": "555-0100"}],
        )

        response = await client.post(
            f"{API}/{old['id']}/renew", json={"premium_amount": "700.00"}, headers=owner_headers
        )

        assert response.status_code == 201, response.text
        new = response.json()
        assert new["status"] == "upcoming", "entered before the current term ends"
        assert new["start_date"] == old["end_date"]
        assert new["previous_policy_id"] == old["id"]
        assert [v["premium_share"] for v in new["vehicles"]] == ["350.00", "350.00"]
        assert new["vehicles"][0]["deductible"] == "500.00"
        assert new["fields"] == [{"label": "Agent Phone", "value": "555-0100"}]

        unchanged = (await client.get(f"{API}/{old['id']}", headers=owner_headers)).json()
        assert unchanged["premium_amount"] == "600.00"
        assert unchanged["status"] == "active"
        assert unchanged["has_successor"] is True

        again = await client.post(f"{API}/{old['id']}/renew", json={}, headers=owner_headers)
        assert again.status_code == 409

    async def test_switching_insurers_carries_the_vehicles_but_not_the_coverages(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        old = await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin, deductible="500.00"), _on(SECOND_VIN)],
        )
        today = household_today()

        response = await client.post(
            f"{API}/{old['id']}/replace",
            json={
                "provider": "GEICO",
                "policy_number": "G-7",
                "start_date": today.isoformat(),
                "end_date": (today + timedelta(days=180)).isoformat(),
                "premium_amount": "500.00",
                "premium_frequency": "Semi-Annual",
                "end_old_on": today.isoformat(),
            },
            headers=owner_headers,
        )

        assert response.status_code == 201, response.text
        new = response.json()
        assert new["provider"] == "GEICO"
        assert [v["vin"] for v in new["vehicles"]] == [owned_vehicle.vin, SECOND_VIN]
        assert new["vehicles"][0]["deductible"] is None
        assert [v["effective_share"] for v in new["vehicles"]] == ["250.00", "250.00"]

        ended = (await client.get(f"{API}/{old['id']}", headers=owner_headers)).json()
        assert ended["end_date"] == today.isoformat()
        # The shared boundary day: the successor has started, so the old one is over.
        assert ended["status"] == "expired"

    @pytest.mark.parametrize(
        ("end_old_in_days", "start_in_days", "said"),
        [
            pytest.param(
                5000, 5000, "The old policy can only end on a date within its term.", id="outside"
            ),
            pytest.param(
                None,
                0,
                "The new policy starts before the old one ends. For a mid-term switch, "
                "set the date the old policy ends.",
                id="overlap",
            ),
        ],
    )
    async def test_a_switch_date_problem_reads_in_plain_words(
        self,
        client,
        owner_headers,
        owned_vehicle,
        end_old_in_days: int | None,
        start_in_days: int,
        said: str,
    ):
        """The form shows these as they come, so no field names."""
        old = await _create(client, owner_headers, [_on(owned_vehicle.vin)])
        today = household_today()
        switch = {
            "provider": "GEICO",
            "policy_number": "G-9",
            "start_date": (today + timedelta(days=start_in_days)).isoformat(),
            "end_date": (today + timedelta(days=start_in_days + 180)).isoformat(),
        }
        if end_old_in_days is not None:
            switch["end_old_on"] = (today + timedelta(days=end_old_in_days)).isoformat()

        response = await client.post(
            f"{API}/{old['id']}/replace", json=switch, headers=owner_headers
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"] == said

    async def test_history_is_the_whole_chain_with_the_premium_change(
        self, client, owner_headers, owned_vehicle
    ):
        first = await _create(client, owner_headers, [_on(owned_vehicle.vin)])
        second = (
            await client.post(
                f"{API}/{first['id']}/renew",
                json={"premium_amount": "684.00"},
                headers=owner_headers,
            )
        ).json()

        for asked in (first["id"], second["id"]):
            history = (await client.get(f"{API}/{asked}/history", headers=owner_headers)).json()
            assert [h["id"] for h in history] == [first["id"], second["id"]]
            assert [h["premium_change"] for h in history] == [None, "84.00"]
            assert [h["is_current"] for h in history] == [h["id"] == asked for h in history]

    async def test_the_default_list_hides_expired_terms_and_status_all_shows_them(
        self, client, owner_headers, owned_vehicle
    ):
        today = household_today()
        old = await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            policy_number="OLD",
            start_date=(today - timedelta(days=400)).isoformat(),
            end_date=(today - timedelta(days=35)).isoformat(),
        )
        now = await _create(client, owner_headers, [_on(owned_vehicle.vin)], policy_number="NOW")

        # The owner's list may hold other tests' policies on the shared authz vehicle.
        ours = {old["id"], now["id"]}
        current = (await client.get(API, headers=owner_headers)).json()
        everything = (await client.get(f"{API}?status=all", headers=owner_headers)).json()

        assert [p["policy_number"] for p in current if p["id"] in ours] == ["NOW"]
        assert sorted(p["policy_number"] for p in everything if p["id"] in ours) == ["NOW", "OLD"]


@pytest.mark.integration
@pytest.mark.asyncio
class TestVehicleLifecycle:
    async def test_deleting_a_vehicle_removes_its_link_and_keeps_the_policy(
        self, client, db_session, owner_headers, owned_vehicle, second_vehicle
    ):
        policy = await _create(client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)])

        deleted = await client.delete(f"/api/vehicles/{SECOND_VIN}", headers=owner_headers)
        assert deleted.status_code in (200, 204), deleted.text

        kept = (await client.get(f"{API}/{policy['id']}", headers=owner_headers)).json()
        assert [v["vin"] for v in kept["vehicles"]] == [owned_vehicle.vin]

    async def test_a_transferred_vehicle_leaves_the_old_owners_policy(
        self,
        client,
        db_session,
        owner_headers,
        unrelated_headers,
        unrelated_user,
        admin_user_headers,
        owned_vehicle,
        second_vehicle,
    ):
        policy = await _create(
            client,
            owner_headers,
            [
                _on(owned_vehicle.vin, premium_share="400.00"),
                _on(SECOND_VIN, premium_share="200.00"),
            ],
        )

        moved = await client.post(
            f"/api/family/vehicles/{SECOND_VIN}/transfer",
            json={"to_user_id": unrelated_user.id, "data_included": {}},
            headers=admin_user_headers,
        )
        assert moved.status_code in (200, 201), moved.text

        # The new owner must not inherit a window into the old owner's policy.
        assert (
            await client.get(f"{API}/{policy['id']}", headers=unrelated_headers)
        ).status_code == 404
        kept = (await client.get(f"{API}/{policy['id']}", headers=owner_headers)).json()
        assert [v["vin"] for v in kept["vehicles"]] == [owned_vehicle.vin]
        assert kept["premium_amount"] == "400.00"
        assert Decimal(kept["vehicles"][0]["effective_share"]) == Decimal("400.00")


@pytest.mark.integration
@pytest.mark.asyncio
class TestCodeReviewRegressions:
    """Each of these was a real defect the code review found."""

    async def test_deleting_a_vehicle_takes_its_share_out_of_the_premium(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        # CB-R1-H1: the cascade removed the link but left the premium counting it.
        policy = await _create(
            client,
            owner_headers,
            [
                _on(owned_vehicle.vin, premium_share="400.00"),
                _on(SECOND_VIN, premium_share="200.00"),
            ],
        )

        deleted = await client.delete(f"/api/vehicles/{SECOND_VIN}", headers=owner_headers)
        assert deleted.status_code in (200, 204), deleted.text

        kept = (await client.get(f"{API}/{policy['id']}", headers=owner_headers)).json()
        assert kept["premium_amount"] == "400.00"
        assert [v["effective_share"] for v in kept["vehicles"]] == ["400.00"]
        # And the policy is still editable: 400 explicit against a 600 premium
        # would be refused by the allocation rule forever after.
        edited = await client.put(
            f"{API}/{policy['id']}", json={"notes": "x"}, headers=owner_headers
        )
        assert edited.status_code == 200, edited.text

    async def test_money_is_whole_cents(self, client, owner_headers, owned_vehicle, second_vehicle):
        # CB-R1-H3: 0.005 + 0.005 validated as 0.01, then stored as 0.01 + 0.01.
        response = await client.post(
            API,
            json=_body(
                [
                    _on(owned_vehicle.vin, premium_share="0.005"),
                    _on(SECOND_VIN, premium_share="0.005"),
                ],
                premium_amount="0.01",
            ),
            headers=owner_headers,
        )
        assert response.status_code == 422

    async def test_renewing_after_a_vehicle_left_scales_against_what_is_still_covered(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        # CB-R1-M1: the survivor's 400 was scaled by 700/600 to 466.67 and the
        # renewal was refused, because the 600 still counted the departed 200.
        policy = await _create(
            client,
            owner_headers,
            [
                _on(owned_vehicle.vin, premium_share="400.00"),
                _on(SECOND_VIN, premium_share="200.00"),
            ],
        )
        left = await client.put(
            f"{API}/{policy['id']}",
            json={
                "vehicles": [
                    _on(owned_vehicle.vin, premium_share="400.00"),
                    _on(SECOND_VIN, premium_share="200.00", effective_to=policy["start_date"]),
                ]
            },
            headers=owner_headers,
        )
        assert left.status_code == 200, left.text

        renewed = await client.post(
            f"{API}/{policy['id']}/renew", json={"premium_amount": "700.00"}, headers=owner_headers
        )

        assert renewed.status_code == 201, renewed.text
        assert [(v["vin"], v["premium_share"]) for v in renewed.json()["vehicles"]] == [
            (owned_vehicle.vin, "700.00")
        ]

    async def test_a_creator_with_read_only_access_to_a_vehicle_can_still_edit_the_policy(
        self, client, db_session, reader_headers, reader_user, owned_vehicle, owner_headers
    ):
        # CF-R1-M1: the form always sends the whole vehicle list, and an
        # UNCHANGED vehicle demanded write access the creator did not have.
        policy = await _create(client, owner_headers, [_on(owned_vehicle.vin)])
        row = await db_session.get(InsurancePolicy, policy["id"])
        row.created_by_user_id = reader_user.id
        await db_session.commit()

        untouched = await client.put(
            f"{API}/{policy['id']}",
            json={"provider": "Progressive Direct", "vehicles": [_on(owned_vehicle.vin)]},
            headers=reader_headers,
        )
        assert untouched.status_code == 200, untouched.text
        assert untouched.json()["provider"] == "Progressive Direct"

        changed = await client.put(
            f"{API}/{policy['id']}",
            json={"vehicles": [_on(owned_vehicle.vin, deductible="250.00")]},
            headers=reader_headers,
        )
        assert changed.status_code == 403

    async def test_switching_insurers_can_carry_the_new_coverages_in_one_step(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        # CF-R1-H2: the form offered coverage edits the endpoint ignored.
        old = await _create(client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)])
        today = household_today()

        response = await client.post(
            f"{API}/{old['id']}/replace",
            json={
                "provider": "GEICO",
                "policy_number": "G-8",
                "start_date": today.isoformat(),
                "end_date": (today + timedelta(days=180)).isoformat(),
                "premium_amount": "500.00",
                "end_old_on": today.isoformat(),
                "vehicles": [
                    _on(
                        owned_vehicle.vin,
                        policy_type="Liability",
                        premium_share="500.00",
                        deductible="1000.00",
                    )
                ],
            },
            headers=owner_headers,
        )

        assert response.status_code == 201, response.text
        (vehicle,) = response.json()["vehicles"]
        assert (vehicle["vin"], vehicle["policy_type"], vehicle["deductible"]) == (
            owned_vehicle.vin,
            "Liability",
            "1000.00",
        )

    async def test_a_creator_who_can_only_read_a_vehicle_can_still_switch_insurers(
        self, client, db_session, reader_headers, reader_user, owned_vehicle, owner_headers
    ):
        # CF-R2-M1: CREATING a link needs write on the vehicle, so an explicit
        # vehicle list 403s for this user. CARRYING every vehicle over does not,
        # which is what the form sends when it cannot edit a vehicle.
        old = await _create(client, owner_headers, [_on(owned_vehicle.vin, deductible="500.00")])
        row = await db_session.get(InsurancePolicy, old["id"])
        row.created_by_user_id = reader_user.id
        await db_session.commit()
        today = household_today()
        switch = {
            "provider": "GEICO",
            "policy_number": "G-9",
            "start_date": today.isoformat(),
            "end_date": (today + timedelta(days=180)).isoformat(),
            "end_old_on": today.isoformat(),
        }

        explicit = await client.post(
            f"{API}/{old['id']}/replace",
            json=switch | {"vehicles": [_on(owned_vehicle.vin)]},
            headers=reader_headers,
        )
        assert explicit.status_code == 403

        carried = await client.post(
            f"{API}/{old['id']}/replace", json=switch, headers=reader_headers
        )
        assert carried.status_code == 201, carried.text
        assert [v["vin"] for v in carried.json()["vehicles"]] == [owned_vehicle.vin]


@pytest.mark.integration
@pytest.mark.asyncio
class TestPrReviewRegressions:
    """The three findings from the PR #177 review."""

    @staticmethod
    def _switch(today, **over) -> dict:
        return {
            "provider": "GEICO",
            "policy_number": "G-PR",
            "start_date": (today + timedelta(days=150)).isoformat(),
            "end_date": (today + timedelta(days=330)).isoformat(),
            "premium_amount": "250.00",
        } | over

    async def test_moving_one_vehicle_to_a_new_insurer_leaves_the_old_policy_alive(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        # P1: the new policy superseded the WHOLE old one, so the vehicle left
        # behind could never be renewed and its expiry reminder went silent.
        old = await _create(client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)])
        today = household_today()

        moved = await client.post(
            f"{API}/{old['id']}/replace",
            json=self._switch(today, vins=[SECOND_VIN]),
            headers=owner_headers,
        )
        assert moved.status_code == 201, moved.text
        assert [v["vin"] for v in moved.json()["vehicles"]] == [SECOND_VIN]
        assert moved.json()["previous_policy_id"] is None, "a partial move supersedes nothing"

        still = (await client.get(f"{API}/{old['id']}", headers=owner_headers)).json()
        assert still["has_successor"] is False
        assert still["status"] == "active"
        # The moved vehicle stops costing on the old policy from the switch date.
        by_vin = {v["vin"]: v for v in still["vehicles"]}
        assert by_vin[SECOND_VIN]["effective_to"] == old["end_date"]
        assert by_vin[owned_vehicle.vin]["effective_to"] is None

        # ...and the old policy can still be renewed, for the vehicle that stayed.
        renewed = await client.post(f"{API}/{old['id']}/renew", json={}, headers=owner_headers)
        assert renewed.status_code == 201, renewed.text
        assert [v["vin"] for v in renewed.json()["vehicles"]] == [owned_vehicle.vin]

    async def test_a_mid_term_switch_does_not_bring_back_a_vehicle_that_already_left(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        # P2: with `end_old_on` and no explicit list, EVERY link was carried,
        # including one whose cover ended earlier in the term.
        old = await _create(client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)])
        today = household_today()
        left_on = (today - timedelta(days=10)).isoformat()
        edited = await client.put(
            f"{API}/{old['id']}",
            json={"vehicles": [_on(owned_vehicle.vin), _on(SECOND_VIN, effective_to=left_on)]},
            headers=owner_headers,
        )
        assert edited.status_code == 200, edited.text

        switched = await client.post(
            f"{API}/{old['id']}/replace",
            json=self._switch(today, start_date=today.isoformat(), end_old_on=today.isoformat()),
            headers=owner_headers,
        )

        assert switched.status_code == 201, switched.text
        assert [v["vin"] for v in switched.json()["vehicles"]] == [owned_vehicle.vin]
        # Every still-covered vehicle moved, so this one DOES supersede the old policy.
        assert switched.json()["previous_policy_id"] == old["id"]

    async def test_a_renewal_or_switch_may_not_overlap_the_term_it_follows(
        self, client, owner_headers, owned_vehicle
    ):
        # P2: an overlapping successor left both terms active, and analytics
        # accrued both premiums for the overlap.
        old = await _create(client, owner_headers, [_on(owned_vehicle.vin)])
        today = household_today()

        early = await client.post(
            f"{API}/{old['id']}/renew",
            json={
                "start_date": today.isoformat(),
                "end_date": (today + timedelta(days=180)).isoformat(),
            },
            headers=owner_headers,
        )
        assert early.status_code == 422, early.text

        overlapping_switch = await client.post(
            f"{API}/{old['id']}/replace",
            json=self._switch(today, start_date=today.isoformat()),
            headers=owner_headers,
        )
        assert overlapping_switch.status_code == 422, overlapping_switch.text

        # Ending the old policy on the switch date is how a mid-term switch is said.
        clean = await client.post(
            f"{API}/{old['id']}/replace",
            json=self._switch(today, start_date=today.isoformat(), end_old_on=today.isoformat()),
            headers=owner_headers,
        )
        assert clean.status_code == 201, clean.text


def _coverage(key: str, **over) -> dict:
    return {"coverage_key": key, **over}


@pytest.mark.integration
@pytest.mark.asyncio
class TestStandardCoverages:
    """The catalogue in `app.utils.insurance_coverages`, over the API.

    A coverage ROW means the coverage is carried; its amounts say how much. The
    order they come back in is the catalogue's, never the order they were sent,
    so two vehicles on one policy can never render their coverage in a
    different sequence.
    """

    async def test_a_vehicle_keeps_the_coverages_it_was_created_with(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        policy = await _create(
            client,
            auth_headers,
            [
                _on(
                    owned_vehicle.vin,
                    coverages=[
                        _coverage(
                            "bodily_injury",
                            limit_primary="100000.00",
                            limit_secondary="300000.00",
                            premium="55.00",
                        ),
                        _coverage("roadside_assistance"),
                    ],
                )
            ],
        )
        coverages = policy["vehicles"][0]["coverages"]
        assert [c["coverage_key"] for c in coverages] == ["bodily_injury", "roadside_assistance"]
        assert coverages[0]["limit_secondary"] == "300000.00"
        # Carried, unpriced: the row alone is the fact.
        assert coverages[1]["limit_primary"] is None

    async def test_coverages_come_back_in_catalogue_order(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        policy = await _create(
            client,
            auth_headers,
            [
                _on(
                    owned_vehicle.vin,
                    coverages=[
                        _coverage("roadside_assistance"),
                        _coverage("collision", deductible="500.00"),
                        _coverage("bodily_injury", limit_primary="100000.00"),
                    ],
                )
            ],
        )
        assert [c["coverage_key"] for c in policy["vehicles"][0]["coverages"]] == [
            "bodily_injury",
            "collision",
            "roadside_assistance",
        ]

    async def test_an_amount_the_coverage_has_no_slot_for_is_refused(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        """Stored, it would be money no screen ever shows."""
        response = await client.post(
            API,
            json=_body(
                [_on(owned_vehicle.vin, coverages=[_coverage("collision", limit_primary="100.00")])]
            ),
            headers=auth_headers,
        )
        assert response.status_code == 422, response.text

    async def test_the_same_coverage_twice_is_refused_in_plain_words(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        """No code name: the coverage labels live in the frontend, so it doesn't say which."""
        response = await client.post(
            API,
            json=_body(
                [
                    _on(
                        owned_vehicle.vin,
                        coverages=[_coverage("collision"), _coverage("collision")],
                    )
                ]
            ),
            headers=auth_headers,
        )
        assert response.status_code == 422, response.text
        (problem,) = response.json()["details"]
        assert problem["loc"] == ["body", "vehicles", "0", "coverages"]
        assert problem["msg"] == "Value error, A coverage is listed more than once"

    async def test_a_fractional_count_is_refused(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        """ "Maximum days" is a count; the flat exports write counts whole, so
        a fraction accepted here could not be exported and read back."""
        response = await client.post(
            API,
            json=_body(
                [
                    _on(
                        owned_vehicle.vin,
                        coverages=[_coverage("rental_reimbursement", limit_secondary="30.50")],
                    )
                ]
            ),
            headers=auth_headers,
        )
        assert response.status_code == 422, response.text

    async def test_a_whole_count_is_accepted(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        policy = await _create(
            client,
            auth_headers,
            [
                _on(
                    owned_vehicle.vin,
                    coverages=[
                        _coverage("rental_reimbursement", limit_primary="50", limit_secondary="30")
                    ],
                )
            ],
        )
        assert policy["vehicles"][0]["coverages"][0]["limit_secondary"] == "30.00"

    async def test_a_key_outside_the_catalogue_is_refused(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        response = await client.post(
            API,
            json=_body([_on(owned_vehicle.vin, coverages=[_coverage("flood")])]),
            headers=auth_headers,
        )
        assert response.status_code == 422, response.text

    async def test_editing_a_vehicle_replaces_its_coverages_wholesale(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        """A coverage the user removed has to be gone, not merely unmentioned."""
        policy = await _create(
            client,
            auth_headers,
            [
                _on(
                    owned_vehicle.vin,
                    coverages=[_coverage("collision", deductible="500.00"), _coverage("glass")],
                )
            ],
        )
        link = policy["vehicles"][0]
        response = await client.patch(
            f"{API}/{policy['id']}/vehicles/{link['id']}",
            json={"coverages": [_coverage("collision", deductible="1000.00")]},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        coverages = response.json()["vehicles"][0]["coverages"]
        assert [c["coverage_key"] for c in coverages] == ["collision"]
        assert coverages[0]["deductible"] == "1000.00"

    async def test_omitting_coverages_on_a_patch_leaves_them_alone(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        policy = await _create(
            client,
            auth_headers,
            [_on(owned_vehicle.vin, coverages=[_coverage("collision", deductible="500.00")])],
        )
        link = policy["vehicles"][0]
        response = await client.patch(
            f"{API}/{policy['id']}/vehicles/{link['id']}",
            json={"notes": "just a note"},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        assert len(response.json()["vehicles"][0]["coverages"]) == 1

    async def test_renewing_carries_the_coverages_into_the_next_term(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        """Same insurer, next term: the coverage is the thing that does not change."""
        policy = await _create(
            client,
            auth_headers,
            [
                _on(
                    owned_vehicle.vin,
                    coverages=[
                        _coverage("collision", deductible="500.00", premium="299.00"),
                        _coverage("roadside_assistance"),
                    ],
                )
            ],
        )
        response = await client.post(
            f"{API}/{policy['id']}/renew",
            json={"premium_amount": "700.00"},
            headers=auth_headers,
        )
        assert response.status_code == 201, response.text
        coverages = response.json()["vehicles"][0]["coverages"]
        assert [c["coverage_key"] for c in coverages] == ["collision", "roadside_assistance"]
        assert coverages[0]["deductible"] == "500.00"

    async def test_renewing_tolerates_a_coverage_key_outside_the_catalogue(
        self, client: AsyncClient, auth_headers, owned_vehicle, db_session: AsyncSession
    ):
        """A key a newer catalogue added, met after a downgrade.

        Reading such a policy already drops the row rather than failing the
        whole read. Renewing validated the STORED rows against the catalogue
        instead, so it answered 500 and the household got no next term at all.
        """
        policy = await _create(
            client,
            auth_headers,
            [
                _on(
                    owned_vehicle.vin,
                    coverages=[
                        _coverage("collision", deductible="500.00"),
                        _coverage("glass"),
                    ],
                )
            ],
        )
        # A downgrade is the only way to get such a row, so write it the way a
        # downgrade leaves it: in the table, behind the schema's back.
        await db_session.execute(
            update(InsuranceCoverage)
            .where(InsuranceCoverage.coverage_key == "glass")
            .values(coverage_key="pet_injury")
        )
        await db_session.commit()

        read = await client.get(f"{API}/{policy['id']}", headers=auth_headers)
        assert read.status_code == 200, read.text
        assert [c["coverage_key"] for c in read.json()["vehicles"][0]["coverages"]] == ["collision"]

        response = await client.post(
            f"{API}/{policy['id']}/renew",
            json={"premium_amount": "700.00"},
            headers=auth_headers,
        )
        assert response.status_code == 201, response.text
        carried = response.json()["vehicles"][0]["coverages"]
        assert [c["coverage_key"] for c in carried] == ["collision"]

    async def test_switching_insurers_does_not_carry_the_old_coverages(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        """A new insurer writes new coverage; carrying the old would invent it."""
        policy = await _create(
            client,
            auth_headers,
            [_on(owned_vehicle.vin, coverages=[_coverage("collision", deductible="500.00")])],
        )
        today = household_today()
        response = await client.post(
            f"{API}/{policy['id']}/replace",
            json={
                "provider": "State Farm",
                "policy_number": "SF-1",
                "start_date": (today + timedelta(days=150)).isoformat(),
                "end_date": (today + timedelta(days=330)).isoformat(),
            },
            headers=auth_headers,
        )
        assert response.status_code == 201, response.text
        assert response.json()["vehicles"][0]["coverages"] == []

    async def test_an_untouched_vehicle_needs_no_write_access(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        """The form resends every vehicle; resending identical coverages is not
        an edit, so a reader-on-one-vehicle creator can still fix the provider."""
        policy = await _create(
            client,
            auth_headers,
            [
                _on(
                    owned_vehicle.vin,
                    coverages=[
                        _coverage("bodily_injury", limit_primary="100000.00"),
                        _coverage("collision", deductible="500.00"),
                    ],
                )
            ],
        )
        resent = [
            _on(
                owned_vehicle.vin,
                coverages=[
                    _coverage("collision", deductible="500.00"),
                    _coverage("bodily_injury", limit_primary="100000.00"),
                ],
            )
        ]
        response = await client.put(
            f"{API}/{policy['id']}",
            json={"provider": "Progressive Direct", "vehicles": resent},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["provider"] == "Progressive Direct"


# ---------------------------------------------------------------------------
# Europe (#211): the formulas, the no-claims class, the document parse
# ---------------------------------------------------------------------------

AVIS_ECHEANCE = """MAIF
Avis d'échéance
Contrat n° 1234567 A
Immatriculation : AB-123-CD
Période de garantie : du 01/01/2026 au 31/12/2026
Formule : Tiers étendu
Coefficient de réduction-majoration (bonus-malus) : 0,50
Responsabilité civile : illimitée
Bris de glace : franchise 80 €
Vol et tentative de vol : franchise 300 €
Cotisation annuelle TTC : 612,40 €
Franchise : 300 €
"""

READ_DOCUMENT = "app.routes.insurance.document_reader_service.read_document"
READING_ENABLED = "app.routes.insurance.document_reader_service.reading_enabled"
TESSERACT = "pytesseract.image_to_string"
VISION_CONSENT = "app.services.document_reader_service.llm_client.require_vision_consent"
#: What consent hands back for the default endpoint: local, so the send is pinned.
LOCAL_ENDPOINT = CheckedEndpoint("http://127.0.0.1:11434/v1", local_only=True)
#: Where a refused photo could be logged on its way to the 422.
_OCR_LOGGERS = (
    "app.services.document_ocr",
    "app.services.document_images",
    "app.services.document_reader_service",
    "app.utils.error_handlers",
)


def _reading(on: bool):
    """Document reading on or off for one request, whatever the settings table holds."""
    return patch(READING_ENABLED, new=AsyncMock(return_value=on))


def _text_read(text: str) -> DocumentReadResult:
    return DocumentReadResult(kind="insurance_policy", source="text", raw_text=text)


def _llm_read(fields: dict) -> DocumentReadResult:
    return DocumentReadResult(
        kind="insurance_policy", source="llm", fields=fields, model="llava", pages=1
    )


def _upload(name: str = "avis.pdf", mime: str = "application/pdf"):
    return {"file": (name, b"%PDF-1.4 not really", mime)}


def _scan_upload():
    """A real one-page PDF with no text layer, so it goes to the scan's render."""
    doc = pymupdf.open()
    doc.new_page(width=200, height=200)
    data = doc.tobytes()
    doc.close()
    return {"file": ("scan.pdf", data, "application/pdf")}


@pytest.mark.integration
@pytest.mark.asyncio
class TestEuropeanPolicies:
    async def test_a_third_party_vehicle_carries_its_no_claims_class(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        policy = await _create(
            client,
            auth_headers,
            [_on(owned_vehicle.vin, policy_type="Third Party Extended", no_claims_class="0,50")],
            provider="MAIF",
        )
        (vehicle,) = policy["vehicles"]
        assert vehicle["policy_type"] == "Third Party Extended"
        # Typed with its French comma, stored with a point.
        assert vehicle["no_claims_class"] == "0.50"

        # A link edit changes it, and '' clears it.
        link = f"{API}/{policy['id']}/vehicles/{vehicle['id']}"
        response = await client.patch(link, json={"no_claims_class": "SF 12"}, headers=auth_headers)
        assert response.status_code == 200, response.text
        assert response.json()["vehicles"][0]["no_claims_class"] == "SF 12"
        response = await client.patch(link, json={"no_claims_class": ""}, headers=auth_headers)
        assert response.status_code == 200, response.text
        assert response.json()["vehicles"][0]["no_claims_class"] is None

    async def test_the_vocabulary_is_held(self, client: AsyncClient, auth_headers, owned_vehicle):
        vin = owned_vehicle.vin
        for bad in (
            {"policy_type": "Gold"},
            {"no_claims_class": "a class name far too long"},
            {"no_claims_class": "0.50€"},
        ):
            response = await client.post(API, json=_body([_on(vin) | bad]), headers=auth_headers)
            assert response.status_code == 422, (bad, response.text)

    async def test_the_class_follows_a_renewal_and_a_switch(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        vin = owned_vehicle.vin
        policy = await _create(
            client, auth_headers, [_on(vin, policy_type="Third Party", no_claims_class="0.50")]
        )
        renewed = await client.post(
            f"{API}/{policy['id']}/renew", json={"premium_amount": "640.00"}, headers=auth_headers
        )
        assert renewed.status_code == 201, renewed.text
        assert renewed.json()["vehicles"][0]["no_claims_class"] == "0.50"

        # Carried over by VIN only: no vehicle list, so the new insurer's
        # coverages are not entered here.
        switch = _body(
            provider="MACIF",
            policy_number="M-1",
            start_date=renewed.json()["end_date"],
            end_date=(household_today() + timedelta(days=900)).isoformat(),
        )
        del switch["vehicles"]
        switched = await client.post(
            f"{API}/{renewed.json()['id']}/replace",
            json=switch | {"vins": [vin]},
            headers=auth_headers,
        )
        assert switched.status_code == 201, switched.text
        # The relevé d'information carries the coefficient to the new insurer.
        assert switched.json()["vehicles"][0]["no_claims_class"] == "0.50"

    @pytest.mark.parametrize(
        ("filename", "got"), [("policy.docx", ".docx"), ("policy", "no extension")]
    )
    async def test_a_refused_file_names_every_type_it_takes(
        self, client: AsyncClient, auth_headers, filename: str, got: str
    ):
        """HEIC and HEIF are taken too, and the refusal used to leave them out."""
        response = await client.post(
            "/api/insurance/parse-pdf",
            files={"file": (filename, b"x", "application/octet-stream")},
            headers=auth_headers,
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == (
            f"Invalid file type. Allowed: .heic, .heif, .jpeg, .jpg, .pdf, .png. Got: {got}"
        )

    async def test_a_french_pdf_is_matched_by_its_plate(
        self, client: AsyncClient, auth_headers, owned_vehicle, db_session: AsyncSession
    ):
        owned_vehicle.license_plate = "ab 123 cd"
        await db_session.commit()
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(AVIS_ECHEANCE))):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source"] == "text"
        assert body["parser_used"] == "FrenchInsurance"
        assert body["data"]["provider"] == "MAIF"
        assert body["data"]["policy_type"] == "Third Party Extended"
        assert body["data"]["no_claims_class"] == "0.50"
        assert body["data"]["premium_amount"] == "612.40"
        assert body["data"]["start_date"] == "2026-01-01"
        assert body["plates"] == ["AB-123-CD"]
        (vehicle,) = body["vehicles"]
        assert vehicle["matched"] is True
        assert vehicle["matched_by"] == "plate"
        assert vehicle["vin"] == owned_vehicle.vin
        assert vehicle["plate"] == "AB-123-CD"
        assert vehicle["no_claims_class"] == "0.50"
        assert vehicle["deductible"] == "300"
        assert [c["coverage_key"] for c in vehicle["coverages"]] == [
            "glass",
            "third_party_liability",
            "theft",
        ]
        assert body["coverages"] == vehicle["coverages"]

    async def test_a_plate_the_garage_does_not_know_is_listed_unmatched(
        self, client: AsyncClient, auth_headers, owned_vehicle, db_session: AsyncSession
    ):
        owned_vehicle.license_plate = None
        await db_session.commit()
        with patch(READ_DOCUMENT, new=AsyncMock(return_value=_text_read(AVIS_ECHEANCE))):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 200, response.text
        (vehicle,) = response.json()["vehicles"]
        assert (vehicle["matched"], vehicle["vin"], vehicle["plate"]) == (
            False,
            None,
            "AB-123-CD",
        )

    async def test_a_photo_is_read_by_the_model(
        self, client: AsyncClient, auth_headers, owned_vehicle
    ):
        fields = {
            "insurer": "MACIF",
            "policy_number": "M-77",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "premium": "480",
            "payment_frequency": "annual",
            "deductible": None,
            "policy_type": "tous risques",
            "coverages": [
                {"name": "Dommages tous accidents", "limit": None},
                {"name": "Protection des bagages", "limit": 500},
            ],
            "plates": [],
            "vins": [owned_vehicle.vin],
            "no_claims_class": "0.64",
            "currency": "EUR",
        }
        with _reading(True), patch(READ_DOCUMENT, new=AsyncMock(return_value=_llm_read(fields))):
            response = await client.post(
                "/api/insurance/parse-pdf",
                files=_upload("avis.jpg", "image/jpeg"),
                headers=auth_headers,
            )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source"] == "llm"
        assert body["parser_used"] == "vision:llava"
        assert body["data"]["policy_type"] == "Full Coverage"
        assert body["data"]["premium_frequency"] == "Annual"
        (vehicle,) = body["vehicles"]
        assert (vehicle["matched"], vehicle["matched_by"], vehicle["vin"]) == (
            True,
            "vin",
            owned_vehicle.vin,
        )
        assert [c["coverage_key"] for c in vehicle["coverages"]] == ["all_accidents_damage"]
        assert "Coverage not in the catalogue: Protection des bagages" in body["warnings"]

    async def test_the_reader_409_is_relayed(self, client: AsyncClient, auth_headers):
        # A scanned PDF nothing offline can read still asks for AI reading.
        with patch(
            READ_DOCUMENT,
            new=AsyncMock(
                side_effect=HTTPException(status_code=409, detail=AI_READING_NOT_CONFIGURED)
            ),
        ):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 409
        assert response.json()["detail"] == AI_READING_NOT_CONFIGURED

    async def test_a_scan_read_offline_isnt_text_checked_again(
        self, client: AsyncClient, auth_headers
    ):
        """The offline read already looked at the text layer, inside its own
        clock. Asking again would wait up to 45 s more, only to say no."""
        with (
            _reading(False),
            patch(
                "app.services.document_reader_service.has_text_layer",
                new=AsyncMock(return_value=False),
            ) as text_check,
        ):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == AI_READING_NOT_CONFIGURED
        text_check.assert_not_awaited()

    async def test_a_heic_photo_is_an_accepted_upload(self, client: AsyncClient, auth_headers):
        with (
            _reading(True),
            patch(READ_DOCUMENT, new=AsyncMock(return_value=_llm_read({"insurer": "AXA"}))),
        ):
            response = await client.post(
                "/api/insurance/parse-pdf",
                files=_upload("avis.heic", "image/heic"),
                headers=auth_headers,
            )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["provider"] == "AXA"


POLICY_PHOTO_TEXT = """Progressive Direct
Policy Number: 123456789
Policy Period: 01/15/2026 - 07/15/2026
Total Premium: $612.40
"""
#: The test image carries the binary and says so; a bare runner may not.
_HAS_TESSERACT = (
    shutil.which("tesseract") is not None or os.environ.get("MYGARAGE_REQUIRE_TESSERACT") == "1"
)


def _png(text: str | None = None) -> bytes:
    """A white PNG, with ``text`` printed big enough for Tesseract to read."""
    image = Image.new("RGB", (900, 260), "white")
    if text:
        font = ImageFont.load_default(size=28)
        ImageDraw.Draw(image).multiline_text((30, 30), text, fill="black", font=font, spacing=14)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _photo(data: bytes | None = None, name: str = "policy.png", mime: str = "image/png"):
    return {"file": (name, _png() if data is None else data, mime)}


@pytest.mark.integration
@pytest.mark.asyncio
class TestPolicyPhotosWithoutAi:
    """With document reading off, a photo goes through Tesseract and the same
    parsers a scanned PDF does, and one it can't read is `photo_unreadable`."""

    async def test_a_photo_is_read_offline(self, client: AsyncClient, auth_headers):
        with _reading(False), patch(TESSERACT, return_value=POLICY_PHOTO_TEXT) as ocr:
            response = await client.post(
                "/api/insurance/parse-pdf", files=_photo(), headers=auth_headers
            )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source"] == "text"
        assert body["data"]["provider"] == "Progressive"
        assert body["data"]["policy_number"] == "123456789"
        assert body["data"]["start_date"] == "2026-01-15"
        ocr.assert_called_once()

    async def test_an_insurer_no_parser_knows_still_reads(self, client: AsyncClient, auth_headers):
        text = "Acme Mutual\nPolicy Number: ACME12345\nPolicy Period: 02/01/2026 - 08/01/2026\n"
        with _reading(False), patch(TESSERACT, return_value=text):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_photo(), headers=auth_headers
            )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert (data["provider"], data["policy_number"]) == ("Unknown", "ACME12345")
        assert data["start_date"] == "2026-02-01"

    @pytest.mark.parametrize(
        ("ocr_text", "data"),
        [
            pytest.param("Pol1cy", None, id="too_little_text"),
            pytest.param(
                "lorem ipsum dolor sit amet consectetur adipiscing elit sed do", None, id="noise"
            ),
            pytest.param("", b"not an image at all", id="not_an_image"),
        ],
    )
    async def test_a_photo_it_cannot_read_is_photo_unreadable(
        self, client: AsyncClient, auth_headers, ocr_text: str, data: bytes | None
    ):
        with _reading(False), patch(TESSERACT, return_value=ocr_text):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_photo(data), headers=auth_headers
            )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "photo_unreadable"

    async def test_a_provider_hint_does_not_make_noise_readable(
        self, client: AsyncClient, auth_headers
    ):
        # The hinted parser stamps its own name on anything; noise still names no insurer.
        noise = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do"
        with _reading(False), patch(TESSERACT, return_value=noise):
            response = await client.post(
                "/api/insurance/parse-pdf?provider=progressive",
                files=_photo(),
                headers=auth_headers,
            )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "photo_unreadable"

    async def test_a_parse_that_fails_is_photo_unreadable(self, client: AsyncClient, auth_headers):
        failed = {"success": False, "error": "Could not extract text from document"}
        with (
            _reading(False),
            patch(TESSERACT, return_value=POLICY_PHOTO_TEXT),
            patch(
                "app.routes.insurance.document_ocr_service.parse_insurance_text",
                return_value=failed,
            ),
        ):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_photo(), headers=auth_headers
            )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "photo_unreadable"

    async def test_with_reading_on_a_photo_still_goes_to_the_model(
        self, client: AsyncClient, auth_headers
    ):
        reader = AsyncMock(return_value=_llm_read({"insurer": "AXA"}))
        with _reading(True), patch(READ_DOCUMENT, new=reader), patch(TESSERACT) as ocr:
            response = await client.post(
                "/api/insurance/parse-pdf", files=_photo(), headers=auth_headers
            )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "llm"
        reader.assert_awaited_once()
        ocr.assert_not_called()

    async def test_a_busy_pdf_reader_is_a_clean_503(
        self, client: AsyncClient, auth_headers, monkeypatch: pytest.MonkeyPatch
    ):
        # Another upload holds the PDF reader past the wait: a clear answer, not a hang.
        with pymupdf_busy(monkeypatch):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 503, response.text
        assert response.headers["Retry-After"] == "30"
        assert "Try again" in response.json()["detail"]
        assert response.json()["code"] == "pdf_busy"

    async def test_a_scan_out_of_ocr_time_on_an_idle_reader_still_reaches_the_model(
        self,
        client: AsyncClient,
        auth_headers,
        monkeypatch: pytest.MonkeyPatch,
        pdf_jobs_in_thread: None,
    ):
        """Nobody else held the PDF reader; the scan's own render just ran past
        the OCR's share. That's no 503: the model still has its time. Scaled
        down: 1.5 s of OCR time, a 3 s render."""
        monkeypatch.setattr("app.routes.insurance.AI_SCAN_OCR_SECONDS", 1.5)
        ran: list[bool] = []

        def _slow_render(_pdf: bytes, *_limits: Any) -> Any:
            ran.append(True)
            time.sleep(3)
            return rendered([])

        monkeypatch.setattr(pdf_worker, "render_pages", _slow_render)
        reader = AsyncMock(return_value=_llm_read({"insurer": "AXA"}))
        try:
            with _reading(True), patch(READ_DOCUMENT, new=reader):
                response = await client.post(
                    "/api/insurance/parse-pdf", files=_scan_upload(), headers=auth_headers
                )
        finally:
            drain_pymupdf_thread()
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "llm"
        reader.assert_awaited_once()
        assert ran == [True]  # the slow render ran, not a fake the call couldn't fit

    @staticmethod
    def _another_upload_takes_the_reader_after_our_text_read(
        monkeypatch: pytest.MonkeyPatch, hold: float
    ) -> list[int]:
        """Our text read finds no text layer, and another upload's job lands on the
        reader right behind it, so our scan render waits behind that one. Counts
        every page render that really runs. Needs ``pdf_jobs_in_thread``."""
        renders: list[int] = []
        real_render = pdf_worker.render_pages

        def _text_then_someone_else(_pdf: bytes, *_limits: Any) -> pdf_worker.TextRead:
            document_images._PYMUPDF_POOL.submit(time.sleep, hold)
            return pdf_worker.TextRead(text="", read=1, total=1, stopped_by="", cut=False)

        def _counted_render(*args: Any) -> Any:
            renders.append(1)
            return real_render(*args)

        monkeypatch.setattr(pdf_worker, "pdf_text", _text_then_someone_else)
        monkeypatch.setattr(pdf_worker, "render_pages", _counted_render)
        return renders

    async def test_with_ai_on_a_busy_reader_during_the_short_render_wait_goes_to_the_model(
        self,
        client: AsyncClient,
        auth_headers,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        caplog_only: CaplogOnly,
        pdf_jobs_in_thread: None,
    ):
        """The scan's render only waits what's left of the OCR's share, but the
        vision read waits its own full turn, so contention there isn't a 503.
        And the render our scan gave up on was dropped from the queue, so the
        vision render never waits behind our own leftover. Scaled down: 2 s of
        OCR time (a render needs at least 1 s left), another upload holding the
        reader 3.5 s."""
        monkeypatch.setattr("app.routes.insurance.AI_SCAN_OCR_SECONDS", 2.0)
        renders = self._another_upload_takes_the_reader_after_our_text_read(monkeypatch, 3.5)

        async def _vision(_db: Any, **kwargs: Any) -> DocumentReadResult:
            # The real vision render, so it really queues on the reader.
            pages = await document_images.to_images(
                kwargs["file_bytes"], kwargs["filename"], kwargs["content_type"]
            )
            assert pages
            return _llm_read({"insurer": "AXA"})

        reader = AsyncMock(side_effect=_vision)
        try:
            with (
                caplog_only(document_ocr.__name__),
                caplog.at_level(logging.INFO, logger=document_ocr.__name__),
                _reading(True),
                patch(READ_DOCUMENT, new=reader),
            ):
                response = await client.post(
                    "/api/insurance/parse-pdf", files=_scan_upload(), headers=auth_headers
                )
        finally:
            drain_pymupdf_thread()
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "llm"
        reader.assert_awaited_once()
        # Only the vision render ran: the scan's queued one never did.
        assert renders == [1]
        # The render really found the reader busy. A slow runner that skipped the
        # render for want of time would get here too, without this line.
        assert any("the reader was busy" in r.getMessage() for r in caplog.records)

    async def test_with_ai_off_a_busy_reader_during_the_render_is_still_a_503(
        self,
        client: AsyncClient,
        auth_headers,
        monkeypatch: pytest.MonkeyPatch,
        pdf_jobs_in_thread: None,
    ):
        """Nothing else can read the scan, so a reader held by someone else is
        the 503 that says to try again."""
        monkeypatch.setattr(document_ocr, "SCAN_OCR_SECONDS", 1.5)
        renders = self._another_upload_takes_the_reader_after_our_text_read(monkeypatch, 3.0)
        try:
            with _reading(False):
                response = await client.post(
                    "/api/insurance/parse-pdf", files=_scan_upload(), headers=auth_headers
                )
        finally:
            drain_pymupdf_thread()
        assert response.status_code == 503, response.text
        assert response.headers["Retry-After"] == "30"
        assert response.json()["code"] == "pdf_busy"
        assert renders == []

    async def test_a_scan_the_clock_cut_short_goes_to_the_model_with_ai_on(
        self, client: AsyncClient, auth_headers
    ):
        """The pages it got read like a clean policy, but the vehicles on the
        pages it didn't would be missing. The model reads the whole thing."""
        reader = AsyncMock(return_value=_llm_read({"insurer": "AXA"}))
        partial = AsyncMock(return_value=ScanText(POLICY_PHOTO_TEXT, cut_short=True))
        with (
            _reading(True),
            patch("app.routes.insurance.document_ocr_service.read_pdf", new=partial),
            patch(READ_DOCUMENT, new=reader),
        ):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 200, response.text
        assert response.json()["source"] == "llm"
        reader.assert_awaited_once()
        assert reader.await_args is not None
        assert reader.await_args.kwargs["offline_read_done"] is True

    @pytest.mark.parametrize("cut_short", [True, False])
    async def test_with_ai_off_a_cut_short_scan_says_some_pages_werent_read(
        self, client: AsyncClient, auth_headers, cut_short: bool
    ):
        """Nothing else can read the rest, so the pages it got are used, and the
        response says it isn't the whole document."""
        scan = AsyncMock(return_value=ScanText(POLICY_PHOTO_TEXT, cut_short=cut_short))
        reader = AsyncMock()
        with (
            _reading(False),
            patch("app.routes.insurance.document_ocr_service.read_pdf", new=scan),
            patch(READ_DOCUMENT, new=reader),
        ):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["source"] == "text"
        assert body["data"]["policy_number"] == "123456789"
        reader.assert_not_awaited()
        assert (PARTIAL_SCAN_WARNING in body["warnings"]) is cut_short

    async def test_a_read_past_its_deadline_is_read_timed_out(
        self, client: AsyncClient, auth_headers, monkeypatch: pytest.MonkeyPatch
    ):
        """Slow offline OCR ends in our own 422 before Cloudflare's default 100 s
        proxy timeout, and nothing after the read (the parse, vehicle matching) runs."""
        monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", 0.2)

        async def _slow_ocr(*_a: object, **_k: object) -> ScanText:
            await asyncio.sleep(10)
            return ScanText(POLICY_PHOTO_TEXT)

        with (
            patch("app.routes.insurance.document_ocr_service.read_pdf", new=_slow_ocr),
            patch("app.routes.insurance.document_ocr_service.parse_insurance_text") as parse,
            patch(
                "app.routes.insurance.InsuranceService.attachable_vehicles", new=AsyncMock()
            ) as matching,
        ):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 422, response.text
        assert response.json() == {"detail": "read_timed_out"}
        parse.assert_not_called()
        matching.assert_not_awaited()

    async def test_a_model_past_the_deadline_is_read_timed_out(
        self, client: AsyncClient, auth_headers, monkeypatch: pytest.MonkeyPatch
    ):
        """A photo with AI reading on goes to the vision model; a model slower
        than what's left of the read ends in the same 422."""
        monkeypatch.setattr(read_budget, "READ_BUDGET_SECONDS", 3.0)
        # Let the model call start, so the budget's own deadline is what stops it.
        monkeypatch.setattr(read_budget, "MIN_MODEL_SECONDS", 0.0)

        async def _slow_model(*_a: object, **_k: object) -> object:
            await asyncio.sleep(10)
            raise AssertionError("the deadline should have stopped the model call")

        model = AsyncMock()
        model.post = AsyncMock(side_effect=_slow_model)
        model.__aenter__ = AsyncMock(return_value=model)
        model.__aexit__ = AsyncMock(return_value=None)
        with (
            _reading(True),
            patch(VISION_CONSENT, new=AsyncMock(return_value=LOCAL_ENDPOINT)),
            patch("httpx.AsyncClient", return_value=model),
            patch(
                "app.routes.insurance.InsuranceService.attachable_vehicles", new=AsyncMock()
            ) as matching,
        ):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_photo(), headers=auth_headers
            )
        assert response.status_code == 422, response.text
        assert response.json() == {"detail": "read_timed_out"}
        matching.assert_not_awaited()

    @pytest.mark.parametrize(("reading", "seconds"), [(True, 30.0), (False, 60.0)])
    async def test_with_ai_on_a_scan_gets_half_the_ocr_time(
        self, client: AsyncClient, auth_headers, reading: bool, seconds: float
    ):
        """With AI reading on, a scan nothing reads offline still goes to the
        model, so the OCR gets 30 s and the model keeps at least 60 s of the read."""
        ocr = AsyncMock(return_value=ScanText(""))
        with (
            _reading(reading),
            patch("app.routes.insurance.document_ocr_service.read_pdf", new=ocr),
            patch(READ_DOCUMENT, new=AsyncMock(return_value=_llm_read({"insurer": "AXA"}))),
        ):
            response = await client.post(
                "/api/insurance/parse-pdf", files=_upload(), headers=auth_headers
            )
        assert response.status_code == 200, response.text
        ocr.assert_awaited_once()
        assert ocr.await_args is not None
        assert ocr.await_args.kwargs["ocr_seconds"] == seconds

    @pytest.mark.parametrize("reading", [False, True], ids=["offline", "vision"])
    async def test_a_photo_over_the_pixel_budget_says_so(
        self,
        client: AsyncClient,
        auth_headers,
        reading: bool,
        caplog: pytest.LogCaptureFixture,
        caplog_only: CaplogOnly,
    ):
        """Its own answer, not "try a clearer one": a clearer photo of the same
        size is refused the same way. The user's file, so no ERROR in the log."""
        buffer = io.BytesIO()
        Image.new("1", (10000, 6000), 1).save(buffer, format="PNG")
        with (
            caplog_only(*_OCR_LOGGERS),
            _reading(reading),
            patch(VISION_CONSENT, new=AsyncMock(return_value=LOCAL_ENDPOINT)),
            patch(TESSERACT) as ocr,
        ):
            response = await client.post(
                "/api/insurance/parse-pdf",
                files=_photo(buffer.getvalue(), name="huge.png"),
                headers=auth_headers,
            )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "photo_too_large"
        ocr.assert_not_called()
        assert not [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert any("pixel budget" in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize("reading", [False, True], ids=["offline", "vision"])
    @pytest.mark.parametrize("guard", ["error", "warning_as_error"])
    async def test_a_photo_pillow_refuses_for_size_says_so(
        self,
        client: AsyncClient,
        auth_headers,
        reading: bool,
        guard: str,
        monkeypatch: pytest.MonkeyPatch,
        caplog_only: CaplogOnly,
    ):
        """Pillow's own decompression-bomb guard fires in Image.open, before our
        budget check gets a look. Same answer as our check, not "unreadable".
        Scaled down: a 100x100 photo against a lowered Pillow limit."""
        buffer = io.BytesIO()
        Image.new("RGB", (100, 100), "white").save(buffer, format="PNG")
        # 10,000 px: over twice the limit is the error, just over it the warning.
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 4_000 if guard == "error" else 6_000)
        with (
            caplog_only(*_OCR_LOGGERS),
            warnings.catch_warnings(),
            _reading(reading),
            patch(VISION_CONSENT, new=AsyncMock(return_value=LOCAL_ENDPOINT)),
            patch(TESSERACT) as ocr,
        ):
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            response = await client.post(
                "/api/insurance/parse-pdf",
                files=_photo(buffer.getvalue(), name="huge.png"),
                headers=auth_headers,
            )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == "photo_too_large"
        ocr.assert_not_called()

    @pytest.mark.skipif(not _HAS_TESSERACT, reason="no tesseract binary on this runner")
    async def test_real_tesseract_reads_a_rendered_policy(self, client: AsyncClient, auth_headers):
        with _reading(False):
            response = await client.post(
                "/api/insurance/parse-pdf",
                files=_photo(_png(POLICY_PHOTO_TEXT)),
                headers=auth_headers,
            )
        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert data["provider"] == "Progressive"
        assert data["policy_number"] == "123456789"
        assert (data["start_date"], data["end_date"]) == ("2026-01-15", "2026-07-15")


HOUSEHOLD_EXPORT = "/api/export/insurance/csv"


def _household_rows(text: str, *numbers: str) -> list[tuple[str, ...]]:
    """The export's rows for these policy numbers, in file order. Other tests'
    leftovers can sit in the shared database, so each test reads only its own."""
    return [
        (row["Policy Number"], row["Vehicle"], row["Premium"])
        for row in csv.DictReader(io.StringIO(text))
        if row["Policy Number"] in numbers
    ]


@pytest.mark.integration
@pytest.mark.asyncio
class TestHouseholdExport:
    async def test_a_row_per_covered_vehicle_carrying_its_share(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        await _create(
            client,
            owner_headers,
            [
                _on(owned_vehicle.vin, deductible="500.00", notes="daily"),
                _on(SECOND_VIN, policy_type="Liability"),
            ],
            policy_number="HH-SPLIT",
            premium_amount="600.01",
        )

        response = await client.get(HOUSEHOLD_EXPORT, headers=owner_headers)

        assert response.status_code == 200, response.text
        rows = [
            row
            for row in csv.DictReader(io.StringIO(response.text))
            if row["Policy Number"] == "HH-SPLIT"
        ]
        assert [
            (r["Vehicle"], r["Type"], r["Premium"], r["Deductible"], r["Notes"]) for r in rows
        ] == [
            ("Authz Test Vehicle", "Full Coverage", "300.01", "500.00", "daily"),
            ("Second", "Liability", "300.00", "", ""),
        ]
        assert sum(Decimal(r["Premium"]) for r in rows) == Decimal("600.01")

    async def test_the_columns_are_the_vehicle_files_with_vehicle_in_front(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin), _on(SECOND_VIN, deductible="250.00", notes="weekend")],
            policy_number="HH-COLS",
        )

        household = list(
            csv.reader(
                io.StringIO((await client.get(HOUSEHOLD_EXPORT, headers=owner_headers)).text)
            )
        )
        per_vehicle = list(
            csv.reader(
                io.StringIO(
                    (
                        await client.get(
                            f"/api/export/vehicles/{SECOND_VIN}/insurance/csv",
                            headers=owner_headers,
                        )
                    ).text
                )
            )
        )

        assert household[0] == [*per_vehicle[0][:2], "Vehicle", *per_vehicle[0][2:]]
        (vehicle_row,) = [row for row in per_vehicle[1:] if row[3] == "HH-COLS"]
        (household_row,) = [
            row for row in household[1:] if row[4] == "HH-COLS" and row[2] == "Second"
        ]
        assert household_row == [*vehicle_row[:2], "Second", *vehicle_row[2:]]

    async def test_a_family_member_gets_only_the_vehicles_they_can_see_at_their_share(
        self, client, owner_headers, reader_headers, owned_vehicle, second_vehicle
    ):
        # The reader has a read share on `owned_vehicle` and nothing on the second.
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin), _on(SECOND_VIN)],
            policy_number="HH-SHARED",
        )
        await _create(client, owner_headers, [_on(SECOND_VIN)], policy_number="HH-HIDDEN")

        response = await client.get(HOUSEHOLD_EXPORT, headers=reader_headers)

        assert response.status_code == 200, response.text
        # 300.00, the vehicle's share: splitting over what the reader can see would say 600.00.
        assert _household_rows(response.text, "HH-SHARED", "HH-HIDDEN") == [
            ("HH-SHARED", "Authz Test Vehicle", "300.00")
        ]

    async def test_auth_off_exports_every_policy(
        self,
        client,
        owner_headers,
        unrelated_headers,
        owned_vehicle,
        second_vehicle,
        foreign_vehicle,
        set_auth_mode,
    ):
        await _create(
            client, owner_headers, [_on(owned_vehicle.vin), _on(SECOND_VIN)], policy_number="HH-OWN"
        )
        await _create(client, unrelated_headers, [_on(FOREIGN_VIN)], policy_number="HH-FOREIGN")
        await set_auth_mode("none")

        response = await client.get(HOUSEHOLD_EXPORT)

        assert response.status_code == 200, response.text
        assert sorted(_household_rows(response.text, "HH-OWN", "HH-FOREIGN")) == [
            ("HH-FOREIGN", "Foreign", "600.00"),
            ("HH-OWN", "Authz Test Vehicle", "300.00"),
            ("HH-OWN", "Second", "300.00"),
        ]

    async def test_a_policy_with_no_vehicles_is_one_row_carrying_the_whole_premium(
        self, client, owner_headers, owned_vehicle
    ):
        await _create(client, owner_headers, policy_number="HH-BARE", provider="Umbrella Co")

        response = await client.get(HOUSEHOLD_EXPORT, headers=owner_headers)

        (row,) = [
            row
            for row in csv.DictReader(io.StringIO(response.text))
            if row["Policy Number"] == "HH-BARE"
        ]
        assert row["Provider"] == "Umbrella Co"
        assert row["Premium Frequency"] == "Semi-Annual"
        assert row["Start Date"] and row["End Date"]
        # Nothing else to split it with, so the umbrella keeps its premium.
        assert row["Premium"] == "600.00"
        link_columns = ("Vehicle", "Type", "Deductible", "No-Claims Class")
        assert [row[name] for name in (*link_columns, "Coverage Limits", "Notes")] == [""] * 6

    async def test_a_creator_who_can_see_none_of_the_vehicles_gets_no_premium(
        self, client, db_session, writer_headers, writer_user, owned_vehicle
    ):
        await _create(client, writer_headers, [_on(owned_vehicle.vin)], policy_number="HH-GONE")
        # The share goes; the policy stays readable because the writer made it.
        await db_session.execute(
            delete(VehicleShare).where(
                VehicleShare.vehicle_vin == owned_vehicle.vin,
                VehicleShare.user_id == writer_user.id,
            )
        )
        await db_session.commit()

        response = await client.get(HOUSEHOLD_EXPORT, headers=writer_headers)

        (row,) = [
            row
            for row in csv.DictReader(io.StringIO(response.text))
            if row["Policy Number"] == "HH-GONE"
        ]
        # A hidden vehicle's cost stays out, or a spreadsheet total would count it.
        assert row["Provider"] == "Progressive"
        assert [row[name] for name in ("Vehicle", "Type", "Premium")] == ["", "", ""]

    async def test_every_status_newest_start_first_then_by_vehicle(
        self, client, owner_headers, owned_vehicle, second_vehicle
    ):
        today = household_today()

        def span(start: int, end: int) -> dict:
            return {
                "start_date": (today + timedelta(days=start)).isoformat(),
                "end_date": (today + timedelta(days=end)).isoformat(),
            }

        # Listed by end date the long term comes first; by start date it's second.
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            policy_number="HH-LONG",
            **span(-300, 400),
        )
        # The second vehicle's link comes first, so only a sort puts it after the first.
        await _create(
            client,
            owner_headers,
            [_on(SECOND_VIN), _on(owned_vehicle.vin)],
            policy_number="HH-SHORT",
            **span(-30, 150),
        )
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            policy_number="HH-OLD",
            **span(-700, -400),
        )

        response = await client.get(HOUSEHOLD_EXPORT, headers=owner_headers)

        numbers = ("HH-LONG", "HH-SHORT", "HH-OLD")
        assert [row[:2] for row in _household_rows(response.text, *numbers)] == [
            ("HH-SHORT", "Authz Test Vehicle"),
            ("HH-SHORT", "Second"),
            ("HH-LONG", "Authz Test Vehicle"),
            ("HH-OLD", "Authz Test Vehicle"),
        ]

    async def test_requires_authentication(self, client):
        assert (await client.get(HOUSEHOLD_EXPORT)).status_code == 401


SEARCH = "/api/search"


def _policy_hits(response) -> list[dict]:
    assert response.status_code == 200, response.text
    return [hit for hit in response.json()["results"] if hit["type"] == "policy"]


def _span(start: int, end: int) -> dict:
    today = household_today()
    return {
        "start_date": (today + timedelta(days=start)).isoformat(),
        "end_date": (today + timedelta(days=end)).isoformat(),
    }


@pytest.mark.integration
@pytest.mark.asyncio
class TestGlobalSearch:
    async def test_finds_a_policy_by_provider_and_by_a_policy_number_fragment(
        self, client, owner_headers, owned_vehicle
    ):
        policy = await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            provider="GEICO",
            policy_number="GZ-48213-77",
        )
        expected = {
            "type": "policy",
            "id": str(policy["id"]),
            "title": "GEICO",
            "subtitle": "GZ-48213-77",
            "vin": None,
            "href": f"/insurance?policy={policy['id']}",
        }

        for needle in ("geico", "48213"):
            hits = _policy_hits(
                await client.get(SEARCH, params={"q": needle}, headers=owner_headers)
            )
            assert expected in hits, needle

    async def test_the_policys_own_notes_match_but_a_vehicle_links_notes_dont(
        self, client, owner_headers, owned_vehicle
    ):
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            provider="Notes Policy Co",
            notes="garaged at the lakehouse",
        )
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin, notes="lakehouse in summer")],
            provider="Link Notes Co",
        )

        hits = _policy_hits(
            await client.get(SEARCH, params={"q": "lakehouse"}, headers=owner_headers)
        )

        titles = [hit["title"] for hit in hits]
        assert "Notes Policy Co" in titles
        assert "Link Notes Co" not in titles

    @pytest.mark.parametrize("needle", ["étoile", "ÉTOILE", "évry"])
    async def test_an_accented_name_matches_whatever_the_case(
        self, client, owner_headers, owned_vehicle, needle: str
    ):
        """SQLite's LIKE only folds ASCII, so Étoile and étoile never met there."""
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            provider="Étoile Assurances",
            notes="Garé à Évry",
        )

        hits = _policy_hits(await client.get(SEARCH, params={"q": needle}, headers=owner_headers))

        assert [hit["title"] for hit in hits] == ["Étoile Assurances"]

    async def test_unreadable_accented_matches_dont_hide_a_readable_one(
        self, client, owner_headers, reader_headers, owned_vehicle, second_vehicle
    ):
        for number in range(3):
            await _create(
                client,
                owner_headers,
                [_on(SECOND_VIN)],
                provider="Mutuelle Éole",
                policy_number=f"EOLE-HIDDEN-{number}",
                **_span(-30, 300 + number),
            )
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            provider="Mutuelle Éole",
            policy_number="EOLE-SHARED",
            **_span(-30, 100),
        )

        response = await client.get(
            SEARCH, params={"q": "éole", "limit": 1}, headers=reader_headers
        )

        assert [hit["subtitle"] for hit in _policy_hits(response)] == ["EOLE-SHARED"]

    async def test_a_percent_in_the_query_is_literal(self, client, owner_headers, owned_vehicle):
        await _create(client, owner_headers, [_on(owned_vehicle.vin)], provider="Rate 50% Mutual")
        await _create(client, owner_headers, [_on(owned_vehicle.vin)], provider="Rate 5050 Mutual")

        hits = _policy_hits(await client.get(SEARCH, params={"q": "50%"}, headers=owner_headers))

        titles = [hit["title"] for hit in hits]
        assert "Rate 50% Mutual" in titles
        assert "Rate 5050 Mutual" not in titles

    async def test_a_family_member_finds_only_the_policies_they_can_read(
        self,
        client,
        owner_headers,
        reader_headers,
        unrelated_headers,
        owned_vehicle,
        second_vehicle,
    ):
        # The reader has a read share on `owned_vehicle` and nothing on the second.
        await _create(client, owner_headers, [_on(owned_vehicle.vin)], provider="Kestrel Shared")
        await _create(client, owner_headers, [_on(SECOND_VIN)], provider="Kestrel Hidden")

        async def titles(headers) -> list[str]:
            response = await client.get(SEARCH, params={"q": "kestrel"}, headers=headers)
            return sorted(hit["title"] for hit in _policy_hits(response))

        assert await titles(owner_headers) == ["Kestrel Hidden", "Kestrel Shared"]
        assert await titles(reader_headers) == ["Kestrel Shared"]
        assert await titles(unrelated_headers) == []

    async def test_an_expired_policy_is_found(self, client, owner_headers, owned_vehicle):
        policy = await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            provider="Bygone Mutual",
            **_span(-700, -400),
        )
        assert policy["status"] == "expired"

        hits = _policy_hits(await client.get(SEARCH, params={"q": "bygone"}, headers=owner_headers))

        assert [hit["href"] for hit in hits] == [f"/insurance?policy={policy['id']}"]

    async def test_results_stop_at_the_limit(self, client, owner_headers, owned_vehicle):
        for number in range(4):
            await _create(
                client,
                owner_headers,
                [_on(owned_vehicle.vin)],
                provider="Osprey Mutual",
                policy_number=f"OSP-{number}",
            )

        response = await client.get(
            SEARCH, params={"q": "osprey", "limit": 3}, headers=owner_headers
        )

        assert len(_policy_hits(response)) == 3
        assert len(response.json()["results"]) == 3

    async def test_unreadable_matches_past_the_limit_dont_hide_a_readable_one(
        self, client, owner_headers, reader_headers, owned_vehicle, second_vehicle
    ):
        # The unreadable ones end later, so they sort ahead of the one the reader can see.
        for number in range(4):
            await _create(
                client,
                owner_headers,
                [_on(SECOND_VIN)],
                provider="Heron Mutual",
                policy_number=f"HER-HIDDEN-{number}",
                **_span(-30, 300 + number),
            )
        await _create(
            client,
            owner_headers,
            [_on(owned_vehicle.vin)],
            provider="Heron Mutual",
            policy_number="HER-SHARED",
            **_span(-30, 100),
        )

        response = await client.get(
            SEARCH, params={"q": "heron", "limit": 3}, headers=reader_headers
        )

        assert [hit["subtitle"] for hit in _policy_hits(response)] == ["HER-SHARED"]

    async def test_policies_rank_after_vehicles_and_before_reminders(
        self, client, owner_headers, owned_vehicle, db_session
    ):
        vin = owned_vehicle.vin  # the commit below expires the fixture's row
        # 25 matching reminders: ranked ahead, they'd fill all 20 slots.
        db_session.add_all(
            [
                Reminder(
                    vin=vin,
                    title=f"Audi inspection {i}",
                    reminder_type="date",
                    status="pending",
                )
                for i in range(25)
            ]
        )
        await db_session.commit()
        try:
            policy = await _create(client, owner_headers, [_on(vin)], provider="Audi Insurance")

            response = await client.get(SEARCH, params={"q": "audi"}, headers=owner_headers)

            assert response.status_code == 200, response.text
            results = response.json()["results"]
            keys = [(hit["type"], hit["id"]) for hit in results]
            vehicle_at = keys.index(("vehicle", vin))
            policy_at = keys.index(("policy", str(policy["id"])))
            reminder_at = [i for i, hit in enumerate(results) if hit["type"] == "reminder"]
            assert reminder_at, "the reminders should fill the rest of the page"
            assert vehicle_at < policy_at < min(reminder_at)
        finally:
            await db_session.rollback()
            await db_session.execute(
                delete(Reminder).where(
                    Reminder.vin == vin, Reminder.title.like("Audi inspection %")
                )
            )
            await db_session.commit()
