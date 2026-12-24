"""Country profiles: every shipped file validates, `extends` merges, resolution order."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path

import pytest
from sqlalchemy import select

from app.constants.countries import EU_MEMBER_STATES, ISO_3166_ALPHA2
from app.models.settings import Setting
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.country_profile import CountryProfile
from app.services import country_profile_service as svc


@pytest.fixture(autouse=True)
def _fresh_cache():
    svc.clear_cache()
    yield
    svc.clear_cache()


def test_iso_list_has_the_249_assigned_codes():
    assert len(ISO_3166_ALPHA2) == 249
    assert all(len(c) == 2 and c.isupper() for c in ISO_3166_ALPHA2)
    assert EU_MEMBER_STATES <= ISO_3166_ALPHA2
    assert len(EU_MEMBER_STATES) == 27


def test_every_shipped_profile_validates():
    ids = svc.available_profile_ids()
    assert "EU" in ids and "FR" in ids
    for profile_id in ids:
        profile = svc.load_profile(profile_id)
        assert profile is not None, profile_id
        assert profile.country == profile_id
        if profile_id != "EU":
            assert profile.extends == "EU"
            assert profile.country in ISO_3166_ALPHA2
        assert profile.sources, f"{profile_id} cites no source"


def test_no_profile_offers_two_presets_for_the_same_fuel():
    """The fuel form matches a preset by fuel type, grade and octane; two
    names for one combination make the dropdown snap back."""
    for profile_id in svc.available_profile_ids():
        profile = svc.load_profile(profile_id)
        assert profile is not None
        keys = [(g.fuel_type, g.grade, g.octane) for g in profile.fuel.grades]
        assert len(keys) == len(set(keys)), profile_id


def test_no_age_limit_is_a_multiple_of_four():
    """A 29 February car tested on a leap-year 28 February reads a year younger
    than the walk says, which only matters if a limit sits on a multiple of 4
    (see `theoretical_due_dates`)."""
    for profile_id in svc.available_profile_ids():
        profile = svc.load_profile(profile_id)
        assert profile is not None
        if profile.inspection is None:
            continue
        for schedule in profile.inspection.schedules:
            for step in schedule.steps:
                if step.until_age_years is not None:
                    assert step.until_age_years % 4, (profile_id, step)


def test_extends_replaces_sections_and_concatenates_sources():
    eu = svc.load_profile("EU")
    fr = svc.load_profile("FR")
    assert eu is not None and fr is not None
    # FR restates the inspection section wholesale.
    assert fr.inspection is not None and fr.inspection.name == "Contrôle technique"
    assert fr.inspection.lead_window_months == 6
    # Sources are the baseline's followed by the country's own.
    assert len(fr.sources) > len(eu.sources)
    assert fr.sources[: len(eu.sources)] == eu.sources
    # A section FR does not restate comes from the baseline.
    assert fr.default_reminder_packs == eu.default_reminder_packs


def test_fr_profile_facts():
    fr = svc.load_profile("FR")
    assert fr is not None and fr.inspection is not None
    cars = next(s for s in fr.inspection.schedules if "Car" in s.vehicle_types)
    assert [s.first_after_years or s.every_years for s in cars.steps] == [4, 2]
    motos = next(s for s in fr.inspection.schedules if "Motorcycle" in s.vehicle_types)
    assert [s.first_after_years or s.every_years for s in motos.steps] == [5, 3]
    assert fr.fuel.octane_scale == "RON"
    assert {g.id for g in fr.fuel.grades} >= {"sp95_e10", "sp98", "gazole", "gpl"}
    assert fr.lez.scheme == "critair"
    assert fr.registration_certificate.energy_codes["GO"] == "diesel"
    assert fr.data_sources.recalls == ["rappelconso"]


def test_pt_profile_facts():
    pt = svc.load_profile("PT")
    assert pt is not None and pt.inspection is not None
    assert pt.inspection.name == "Inspeção periódica"
    assert pt.inspection.lead_window_months == 3
    assert pt.inspection.retest_window_months is None
    assert pt.inspection.retest_window_days == 30
    assert pt.inspection.cycle_start == "anniversary"
    cars = next(s for s in pt.inspection.schedules if "Car" in s.vehicle_types)
    assert [s.first_after_years or s.every_years for s in cars.steps] == [4, 2, 1]
    assert cars.steps[1].until_age_years == 7
    assert set(cars.vehicle_types) == {"Car", "SUV", "Electric", "Hybrid", "RV"}
    assert cars.note is not None
    assert "30 dias" in cars.note and "15 dias" in cars.note
    assert "1 mês" not in cars.note
    truck = next(s for s in pt.inspection.schedules if "Truck" in s.vehicle_types)
    assert [s.first_after_years or s.every_years for s in truck.steps] == [2, 1]
    assert truck.note is not None and "2 anos" in truck.note
    assert all("Motorcycle" not in s.vehicle_types for s in pt.inspection.schedules)
    assert pt.fuel.octane_scale == "RON"
    grades = {grade.label: grade for grade in pt.fuel.grades}
    assert grades["Gasolina 95"].grade == "E5"
    assert grades["Gasolina 95 (E10)"].grade == "E10"
    # E5/E10 are ethanol labels, independent of the octane rating.
    assert grades["Gasolina 98"].grade == "E5"
    assert grades["Gasolina 98 (E10)"].grade == "E10"
    assert grades["Gasóleo"].grade == "B7"
    assert "Gasóleo Aditivado" not in grades
    assert pt.taxes.names["registration_tax"] == "Imposto sobre Veículos (ISV)"
    assert pt.taxes.names["circulation_tax"] == "Imposto Único de Circulação (IUC)"
    assert pt.insurance.no_claims is not None
    assert pt.insurance.no_claims.scheme == "bonus_malus"
    assert pt.tolls.systems == ["Via Verde"]
    assert "CERTIFICADO DE MATRÍCULA" in pt.registration_certificate.markers
    assert pt.data_sources.recalls == []
    assert pt.data_sources.recall_lookup is not None
    assert pt.data_sources.recall_lookup.name == "ACAP RECALL"
    assert pt.data_sources.recall_lookup.url == "https://recall.motordata.pt/"


def test_nl_schedules_are_fuel_dependent():
    nl = svc.load_profile("NL")
    assert nl is not None and nl.inspection is not None
    diesel = next(s for s in nl.inspection.schedules if "diesel" in s.fuel_types)
    petrol = next(s for s in nl.inspection.schedules if "gasoline" in s.fuel_types)
    assert diesel.steps[0].first_after_years == 3
    assert petrol.steps[1].until_age_years == 7
    assert [s.until_age_years for s in petrol.steps[1:]] == [7, 30, None]
    assert [s.until_age_years for s in diesel.steps[1:]] == [30, None]
    # L11, D7: CNG and hydrogen sit on the gas grid with diesel.
    assert {"cng", "hydrogen"} <= set(diesel.fuel_types)
    assert "cng" not in petrol.fuel_types
    assert "hydrogen" not in petrol.fuel_types
    # L1 15(2): a first APK in the two months before the duty starts runs from it.
    assert nl.inspection.first_test_carries_over is True


@pytest.mark.parametrize(
    ("country", "months", "days", "counts_from"),
    [
        # L13 11.2: the plazo runs from the first failure since the last pass.
        ("ES", 2, None, "first_failure"),
        # D10: France, Germany and Italy count the same way until it's researched.
        ("FR", 2, None, "first_failure"),
        ("DE", 1, None, "first_failure"),
        ("IT", 1, None, "first_failure"),
        # D2, L7: four weeks from each failed control.
        ("LU", None, 28, "newest_failure"),
        # L9: 30 days from each failed inspection.
        ("PT", None, 30, "newest_failure"),
    ],
)
def test_retest_windows_count_where_each_law_counts_them(
    country: str, months: int | None, days: int | None, counts_from: str
):
    profile = svc.load_profile(country)
    assert profile is not None and profile.inspection is not None
    assert profile.inspection.retest_window_months == months
    assert profile.inspection.retest_window_days == days
    assert profile.inspection.retest_from == counts_from


def test_profile_id_resolution():
    assert svc.profile_id_for_country("FR") == "FR"
    assert svc.profile_id_for_country(" fr ") == "FR"
    assert svc.profile_id_for_country("PT") == "PT"
    pt = svc.profile_for_country("PT")
    assert pt is not None and pt.country == "PT"
    # A member state without its own file reads the EU baseline.
    assert svc.profile_id_for_country("AT") == "EU"
    at = svc.profile_for_country("AT")
    assert at is not None
    assert at.country == "EU"
    # Outside the EU, no profile.
    assert svc.profile_id_for_country("US") is None
    assert svc.profile_for_country("US") is None
    assert svc.profile_for_country(None) is None
    assert svc.profile_for_country("") is None


def test_list_profiles_summaries():
    summaries = {s.country: s for s in svc.list_profiles()}
    assert summaries["FR"].has_inspection is True
    assert summaries["FR"].lez_scheme == "critair"
    assert summaries["FR"].octane_scale == "RON"
    assert summaries["EU"].lez_scheme is None


def test_extends_cycle_is_refused(tmp_path: Path, monkeypatch):
    (tmp_path / "AA.json").write_text(json.dumps({"country": "AA", "extends": "BB"}))
    (tmp_path / "BB.json").write_text(json.dumps({"country": "BB", "extends": "AA"}))
    monkeypatch.setattr(svc, "PROFILES_DIR", tmp_path)
    svc.clear_cache()
    with pytest.raises(svc.ProfileError):
        svc.load_profile("AA")


def test_unknown_parent_is_refused(tmp_path: Path, monkeypatch):
    (tmp_path / "AA.json").write_text(json.dumps({"country": "AA", "extends": "ZZ"}))
    monkeypatch.setattr(svc, "PROFILES_DIR", tmp_path)
    svc.clear_cache()
    with pytest.raises(svc.ProfileError):
        svc.load_profile("AA")


def test_inspection_names_skip_a_broken_profile(tmp_path: Path, monkeypatch, caplog):
    # One bad file mustn't stop every sync from checking a title.
    shipped = svc.PROFILES_DIR
    for profile_id in ("EU", "FR", "NL"):
        (tmp_path / f"{profile_id}.json").write_text(
            (shipped / f"{profile_id}.json").read_text(encoding="utf-8"), encoding="utf-8"
        )
    (tmp_path / "AA.json").write_text("{ not json")
    (tmp_path / "BB.json").write_text(json.dumps({"country": "BB", "bogus": 1}))
    (tmp_path / "CC.json").write_text(json.dumps({"country": "CC", "extends": "ZZ"}))
    monkeypatch.setattr(svc, "PROFILES_DIR", tmp_path)
    svc.clear_cache()
    with caplog.at_level("ERROR", logger=svc.__name__):
        names = svc.inspection_names()
    assert names == {"Periodic technical inspection", "Contrôle technique", "APK"}
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert [r.getMessage().split()[2] for r in errors] == ["AA.json", "BB.json", "CC.json"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_inspection_names_skip_an_unreadable_profile(tmp_path: Path, monkeypatch, caplog):
    for profile_id in ("EU", "FR"):
        (tmp_path / f"{profile_id}.json").write_text(
            (svc.PROFILES_DIR / f"{profile_id}.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    unreadable = tmp_path / "AA.json"
    unreadable.write_text(json.dumps({"country": "AA"}))
    unreadable.chmod(0)
    monkeypatch.setattr(svc, "PROFILES_DIR", tmp_path)
    svc.clear_cache()
    try:
        with caplog.at_level("ERROR", logger=svc.__name__):
            assert svc.inspection_names() == {"Periodic technical inspection", "Contrôle technique"}
    finally:
        unreadable.chmod(0o600)
    assert [r.getMessage().split()[2] for r in caplog.records] == ["AA.json"]


@pytest.mark.parametrize("profile_id", ["../etc", "FR\n"])
def test_bad_profile_id_never_touches_the_filesystem(profile_id: str):
    with pytest.raises(svc.ProfileError):
        svc.load_profile(profile_id)


def test_schema_refuses_unknown_keys_and_bad_steps():
    with pytest.raises(ValueError):
        CountryProfile.model_validate({"country": "FR", "bogus": 1})
    with pytest.raises(ValueError):
        CountryProfile.model_validate(
            {
                "country": "FR",
                "inspection": {
                    "name": "x",
                    "schedules": [
                        # Two first_after steps: not a cadence.
                        {
                            "vehicle_types": ["Car"],
                            "steps": [{"first_after_years": 4}, {"first_after_years": 2}],
                        }
                    ],
                },
            }
        )


_ANNIVERSARY = {"cycle_start": "anniversary", "lead_window_months": 3}


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        pytest.param(
            {"lead_window_months": 1, "lead_window_days": 30}, "not both", id="lead-months-and-days"
        ),
        pytest.param(
            {"retest_window_months": 1, "retest_window_days": 30},
            "not both",
            id="retest-months-and-days",
        ),
        # PT's 15-day repeat needs a fact the app doesn't record (L9).
        pytest.param({"retest_repeat_window_days": 15}, "Extra inputs", id="repeat-window-unknown"),
        pytest.param({"cycle_start": "carry_over"}, "needs a lead window", id="carry-over-no-lead"),
        pytest.param(
            {"cycle_start": "anniversary"}, "needs a lead window", id="anniversary-no-lead"
        ),
        pytest.param(
            {"age_on": "cycle_start", "cycle_start": "test_date"},
            "only with carry_over",
            id="age-on-with-test-date",
        ),
        pytest.param(
            {"age_on": "cycle_start", **_ANNIVERSARY},
            "only with carry_over",
            id="age-on-with-anniversary",
        ),
        pytest.param(
            {"first_cycle_on_grid": True}, "only with carry_over", id="grid-with-test-date"
        ),
        pytest.param(
            {"first_test_carries_over": True},
            "only with carry_over",
            id="first-test-with-test-date",
        ),
        pytest.param(
            {"early_test_keeps_expiry": True},
            "only with carry_over",
            id="early-test-with-test-date",
        ),
        pytest.param(
            {"first_cycle_on_grid": True, **_ANNIVERSARY},
            "only with carry_over",
            id="grid-with-anniversary",
        ),
        pytest.param(
            {"first_test_carries_over": True, **_ANNIVERSARY},
            "only with carry_over",
            id="first-test-with-anniversary",
        ),
        pytest.param(
            {"early_test_keeps_expiry": True, **_ANNIVERSARY},
            "only with carry_over",
            id="early-test-with-anniversary",
        ),
        pytest.param(
            {"retest_from": "first_failure"}, "needs a retest window", id="first-failure-no-window"
        ),
        pytest.param({"lead_window_days": 0}, "between 1 and 120", id="lead-days-0"),
        pytest.param({"lead_window_days": 121}, "between 1 and 120", id="lead-days-121"),
        pytest.param({"retest_window_days": 0}, "between 1 and 120", id="retest-days-0"),
        pytest.param({"retest_window_days": 121}, "between 1 and 120", id="retest-days-121"),
        pytest.param({"retest_window_months": 0}, "between 1 and 3", id="retest-months-0"),
        # The reminder hint takes 3 months or less as a re-test window.
        pytest.param({"retest_window_months": 4}, "between 1 and 3", id="retest-months-4"),
    ],
)
def test_schema_refuses_bad_inspection_windows(overrides: dict[str, object], match: str):
    # The base validates, so each case fails on its own keys alone.
    _inspection_profile({})
    with pytest.raises(ValueError, match=match):
        _inspection_profile(overrides)


def _inspection_profile(overrides: Mapping[str, object]) -> CountryProfile:
    """A profile whose inspection section is a minimal valid one plus `overrides`."""
    return CountryProfile.model_validate(
        {
            "country": "FR",
            "inspection": {
                "name": "x",
                "schedules": [
                    {
                        "vehicle_types": ["Car"],
                        "steps": [{"first_after_years": 4}, {"every_years": 2}],
                    }
                ],
                **overrides,
            },
        }
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"lead_window_days": 1},
        {"lead_window_days": 120},
        {"retest_window_days": 1},
        {"retest_window_days": 120},
        {"retest_window_months": 1},
        {"retest_window_months": 3},
        {"retest_window_days": 28, "retest_from": "first_failure"},
        {"cycle_start": "anniversary", "lead_window_months": 3, "retest_window_days": 30},
        {
            "cycle_start": "carry_over",
            "lead_window_days": 56,
            "age_on": "cycle_start",
            "first_test_carries_over": True,
            "first_cycle_on_grid": True,
            "early_test_keeps_expiry": True,
            "retest_window_months": 2,
            "retest_from": "first_failure",
        },
    ],
)
def test_schema_accepts_the_window_vocabulary(overrides: dict[str, object]):
    """The bounds are inclusive, and every key works where D-B allows it."""
    rules = _inspection_profile(overrides).inspection
    assert rules is not None
    assert {key: getattr(rules, key) for key in overrides} == overrides


def test_recall_lookup_must_be_an_https_url():
    base = {"country": "PT", "sources": []}
    profile = CountryProfile.model_validate(
        base
        | {"data_sources": {"recall_lookup": {"name": "Register", "url": "https://example.org/"}}}
    )
    assert profile.data_sources.recall_lookup is not None
    for url in (
        "http://example.org/",
        "ftp://example.org/",
        "javascript:alert(1)",
        "https://",
        "https://@",
        "https://:443",
        "recall.motordata.pt",
    ):
        with pytest.raises(ValueError, match="https"):
            CountryProfile.model_validate(
                base | {"data_sources": {"recall_lookup": {"name": "Register", "url": url}}}
            )


@pytest.mark.asyncio
async def test_resolve_country_precedence(db_session, test_user, test_vehicle, keep_rows):
    vehicle = (
        await db_session.execute(select(Vehicle).where(Vehicle.vin == test_vehicle["vin"]))
    ).scalar_one()
    owner = await db_session.get(User, vehicle.user_id)
    assert owner is not None
    # The test database is shared: the instance default, the owner's country
    # and the vehicle's go back as they were, or every later test resolves
    # this test's countries (the scheduled recall check stops asking NHTSA).
    await keep_rows("default_country")
    owner_country, vehicle_country = owner.country, vehicle.registration_country
    try:
        # Nothing set anywhere: None.
        assert await svc.resolve_country(db_session, vehicle) is None

        # Instance default is the last rung. The row may already be seeded by the
        # app's startup in another test, so upsert rather than insert.
        row = (
            await db_session.execute(select(Setting).where(Setting.key == "default_country"))
        ).scalar_one_or_none()
        if row is None:
            db_session.add(Setting(key="default_country", value="de", category="general"))
        else:
            row.value = "de"
        await db_session.commit()
        assert await svc.resolve_country(db_session, vehicle) == "DE"

        # The owner's country beats the instance.
        owner.country = "FR"
        await db_session.commit()
        assert await svc.resolve_country(db_session, vehicle) == "FR"

        # The vehicle's registration country beats both.
        vehicle.registration_country = "LU"
        await db_session.commit()
        assert await svc.resolve_country(db_session, vehicle) == "LU"
        profile = await svc.profile_for_vehicle(db_session, vehicle)
        assert profile is not None and profile.country == "LU"
    finally:
        await db_session.rollback()
        owner.country = owner_country
        vehicle.registration_country = vehicle_country
        await db_session.commit()


# --- Insurance (#211) ---------------------------------------------------------


def test_every_profile_lists_known_formulas_and_coverages():
    """The profile's order is what the form shows first; every entry has to
    be something the API accepts, and every European coverage has to be
    reachable from the EU baseline."""
    from app.constants.insurance import POLICY_TYPE_VALUES
    from app.utils.insurance_coverages import COVERAGES

    eu_keys = {c.key for c in COVERAGES if "EU" in c.regions}
    for profile_id in svc.available_profile_ids():
        profile = svc.load_profile(profile_id)
        assert profile is not None
        assert set(profile.insurance.policy_types) <= set(POLICY_TYPE_VALUES), profile_id
        assert set(profile.insurance.coverage_keys) <= eu_keys, profile_id
        assert len(profile.insurance.coverage_keys) == len(set(profile.insurance.coverage_keys))
    eu = svc.load_profile("EU")
    assert eu is not None
    assert set(eu.insurance.coverage_keys) == eu_keys
    fr = svc.load_profile("FR")
    assert fr is not None and fr.insurance.no_claims is not None
    assert fr.insurance.no_claims.scheme == "crm"
    assert fr.insurance.policy_types[0] == "Third Party"


def test_a_profile_with_an_unknown_formula_or_coverage_is_refused():
    base = {"country": "ZZ", "sources": []}
    with pytest.raises(ValueError, match="unknown policy types"):
        CountryProfile.model_validate(base | {"insurance": {"policy_types": ["Gold"]}})
    with pytest.raises(ValueError, match="unknown coverage keys"):
        CountryProfile.model_validate(base | {"insurance": {"coverage_keys": ["umbrella"]}})
