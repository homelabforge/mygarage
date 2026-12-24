# DEPLOYMENT CONTRACT: This scheduler is process-local (APScheduler).
# It MUST run in exactly one process. The SCHEDULER_ENABLED env var
# gates startup (fail-closed: scheduler won't start unless explicitly
# enabled). If you need horizontal scaling, only one replica should
# set SCHEDULER_ENABLED=true, or move to a dedicated worker process.

"""Scheduled tasks for MyGarage application."""

import asyncio
import logging
import os
from datetime import datetime, timedelta
from decimal import Decimal

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.fuel import has_def_capacity, is_diesel_vehicle
from app.database import AsyncSessionLocal
from app.models import (
    DEFRecord,
    FuelRecord,
    InsurancePolicy,
    OdometerRecord,
    ServiceVisit,
    User,
    Vehicle,
    WarrantyRecord,
)
from app.services.auth_sessions import purge_expired_auth_state
from app.services.notifications.dispatcher import NotificationDispatcher
from app.services.settings_service import SettingsService
from app.tasks.livelink_tasks import (
    check_device_offline_status,
    check_firmware_updates,
    check_session_timeouts,
    finalize_pending_offlines,
    generate_daily_summaries,
    prune_old_telemetry,
)
from app.utils.datetime_utils import to_naive_utc, utc_now
from app.utils.household_time import (
    household_date,
    household_today,
    load_household_zone,
)
from app.utils.logging_utils import sanitize_for_log
from app.utils.notification_cooldown import in_cooldown
from app.utils.render_context import render_context_for_vehicle, render_context_for_vehicle_row
from app.utils.unit_adapters import adapter_for
from app.utils.usage_tracking import tracks_distance
from app.utils.vehicle_key import identifier_text

logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler()


async def _get_setting(db: AsyncSession, key: str, default: str = "") -> str:
    """Get a setting value with a default fallback."""
    setting = await SettingsService.get(db, key)
    return setting.value if setting and setting.value else default


async def reset_daily_limits() -> None:
    """Reset daily API limits for providers (TomTom, Yelp).

    Runs daily at midnight.
    """
    async with AsyncSessionLocal() as db:
        await load_household_zone(db)
        for provider in ["tomtom", "yelp"]:
            try:
                await SettingsService.set(db, f"{provider}_api_usage", "0")
                logger.info("Reset daily usage for provider: %s", provider)
            except Exception as e:
                logger.error("Failed to reset usage for %s: %s", provider, str(e))


async def cleanup_expired_auth_state() -> None:
    """Delete expired auth sessions/challenges and their CSRF rows."""
    async with AsyncSessionLocal() as db:
        try:
            removed = await purge_expired_auth_state(db)
            await db.commit()
            if removed:
                logger.info("Purged %s expired authentication sessions", removed)
        except Exception as exc:  # noqa: BLE001 - one scheduled task must not stop the rest
            await db.rollback()
            logger.error("Failed to purge expired authentication sessions: %s", exc)


async def reset_monthly_limits() -> None:
    """Reset monthly API limits for providers (Google Places, Foursquare).

    Runs on the 1st of each month at midnight.
    """
    async with AsyncSessionLocal() as db:
        await load_household_zone(db)
        for provider in ["google_places", "foursquare"]:
            try:
                await SettingsService.set(db, f"{provider}_api_usage", "0")
                logger.info("Reset monthly usage for provider: %s", provider)
            except Exception as e:
                logger.error("Failed to reset usage for %s: %s", provider, str(e))


async def check_expiring_documents() -> None:
    """Check for expiring insurance and warranties and send notifications.

    Runs daily at 9 AM. Reads notify_insurance_days and notify_warranty_days
    settings. `in_cooldown` keeps it to one notification a day.
    """
    async with AsyncSessionLocal() as db:
        await load_household_zone(db)
        try:
            dispatcher = NotificationDispatcher(db)
            if not await dispatcher._has_any_service_enabled():
                return

            notify_insurance_days = int(await _get_setting(db, "notify_insurance_days", "30"))
            notify_warranty_days = int(await _get_setting(db, "notify_warranty_days", "30"))

            today = household_today()
            now = utc_now()

            # Get all vehicles for name lookup
            vehicles_result = await db.execute(select(Vehicle))
            vehicles_dict = {v.vin: v for v in vehicles_result.scalars().all()}

            # Check insurance policies
            insurance_cutoff = today + timedelta(days=notify_insurance_days)
            insurance_result = await db.execute(
                select(InsurancePolicy).where(
                    InsurancePolicy.end_date >= today,
                    InsurancePolicy.end_date <= insurance_cutoff,
                )
            )
            # A policy that already has a successor (the next term, or a new
            # insurer) has been dealt with: entering the renewal early is how
            # the user tells us to stop asking.
            renewed = set(
                (
                    await db.execute(
                        select(InsurancePolicy.previous_policy_id).where(
                            InsurancePolicy.previous_policy_id.is_not(None)
                        )
                    )
                )
                .scalars()
                .all()
            )
            # ONE notification per policy, however many vehicles it covers.
            for policy in insurance_result.scalars().unique().all():
                if policy.id in renewed:
                    continue
                if in_cooldown(policy.last_notified_at, now):
                    continue

                covered = [vehicles_dict.get(link.vin) for link in policy.vehicle_links]
                # Skip only when the policy covers vehicles and EVERY one of them
                # is archived. A policy with no vehicles (an umbrella policy)
                # still expires and still matters.
                if covered and all(v is not None and v.archived_at is not None for v in covered):
                    continue

                names = [
                    (v.nickname or f"{v.year} {v.make} {v.model}")
                    for v in covered
                    if v is not None and v.archived_at is None
                ]
                days_until = (policy.end_date - today).days

                await dispatcher.notify_insurance_expiring(
                    vehicle_name=", ".join(names) if names else policy.provider,
                    policy_name=f"{policy.provider} #{policy.policy_number}",
                    days_until_expiry=days_until,
                )

                policy.last_notified_at = now

            # Check warranty records
            warranty_cutoff = today + timedelta(days=notify_warranty_days)
            warranty_result = await db.execute(
                select(WarrantyRecord).where(
                    WarrantyRecord.end_date.isnot(None),
                    WarrantyRecord.end_date >= today,
                    WarrantyRecord.end_date <= warranty_cutoff,
                )
            )
            for warranty in warranty_result.scalars().all():
                # Dedup check
                if in_cooldown(warranty.last_notified_at, now):
                    continue

                if not warranty.end_date:
                    continue

                vehicle = vehicles_dict.get(warranty.vin)
                vehicle_name = (
                    vehicle.nickname or f"{vehicle.year} {vehicle.make} {vehicle.model}"
                    if vehicle
                    else "a vehicle"
                )
                days_until = (warranty.end_date - today).days

                await dispatcher.notify_warranty_expiring(
                    vehicle_name=vehicle_name,
                    warranty_name=f"{warranty.warranty_type} Warranty",
                    days_until_expiry=days_until,
                )

                warranty.last_notified_at = now

            await db.commit()
            logger.info("Expiring documents notification check complete")

        except Exception as e:
            logger.error("Expiring documents check failed: %s", str(e))


async def check_odometer_milestones() -> None:
    """Check for odometer milestones and send notifications.

    Runs daily at 10 AM. Skips a vehicle with no odometer (#217). Checks
    each vehicle's latest odometer_km against milestone boundaries: every
    10,000 of the distance unit the vehicle renders in (its own odometer unit,
    else its owner's, else the instance default; #172). Uses
    last_milestone_notified_km on the vehicle to prevent duplicate
    notifications; the comparison stays in canonical km, so a unit change never
    fires a mark twice or goes backwards.
    """
    MILESTONE_STEP = Decimal(10_000)  # noqa: N806 -- 10,000 of the vehicle's own unit

    async with AsyncSessionLocal() as db:
        await load_household_zone(db)
        try:
            dispatcher = NotificationDispatcher(db)
            if not await dispatcher._has_any_service_enabled():
                return

            # Check if milestone notifications are enabled
            if not await SettingsService.get_bool(db, "notify_milestones", default=False):
                return

            # The owner comes WITH the vehicle: `Vehicle.user` is lazy, and
            # reading it inside this AsyncSession would raise MissingGreenlet,
            # which the per-vehicle `except` below would swallow for every
            # vehicle, silently.
            rows = (
                await db.execute(
                    select(Vehicle, User)
                    .outerjoin(User, Vehicle.user_id == User.id)
                    .where(Vehicle.archived_at.is_(None))
                )
            ).all()

            for vehicle, owner in rows:
                # No odometer, no odometer milestones, whatever rows a tire wrote (#217).
                if not tracks_distance(vehicle.usage_unit, vehicle.secondary_usage_enabled):
                    continue
                try:
                    # Get latest odometer_km
                    odo_result = await db.execute(
                        select(OdometerRecord.odometer_km)
                        .where(OdometerRecord.vin == vehicle.vin)
                        .order_by(
                            OdometerRecord.date.desc(),
                            OdometerRecord.odometer_km.desc(),
                            OdometerRecord.id.desc(),
                        )
                        .limit(1)
                    )
                    current_odometer_km = odo_result.scalar_one_or_none()
                    if not current_odometer_km:
                        continue

                    # A scheduled job has no caller, so it renders in the
                    # VEHICLE OWNER's units -- the opposite of a request, which
                    # renders in the caller's -- with the vehicle's own
                    # odometer unit on top. An ownerless vehicle falls back to
                    # the instance default. The step is 10,000 of that unit:
                    # km steps congratulated a miles vehicle on "62,137 mi".
                    ctx = await render_context_for_vehicle_row(db, vehicle, owner)
                    adapter = adapter_for(ctx.units, "distance")
                    # Both adapter directions return `Decimal | None`.
                    shown = adapter.to_display(Decimal(current_odometer_km))
                    if shown is None:
                        continue
                    milestone_shown = (shown // MILESTONE_STEP) * MILESTONE_STEP
                    if milestone_shown <= 0:
                        continue
                    canonical = adapter.to_canonical(milestone_shown)
                    if canonical is None:
                        continue
                    milestone_km = canonical.quantize(Decimal("0.01"))
                    # A Decimal compare: `int()` would truncate 96,560.64 to
                    # 96,560 and announce the same mark every day.
                    last_notified = Decimal(vehicle.last_milestone_notified_km or 0)

                    if milestone_km > last_notified:
                        vehicle_name = (
                            vehicle.nickname or f"{vehicle.year} {vehicle.make} {vehicle.model}"
                        )
                        await dispatcher.notify_odometer_milestone(
                            vehicle_name=vehicle_name,
                            canonical_km=milestone_km,
                            ctx=ctx,
                        )
                        vehicle.last_milestone_notified_km = milestone_km
                        logger.info(
                            "Milestone notification: %s reached %s km",
                            vehicle_name,
                            f"{milestone_km:,}",
                        )

                except Exception as e:
                    logger.error(
                        "Error checking milestones for %s: %s",
                        vehicle.vin,
                        str(e),
                    )

            await db.commit()
            logger.info("Odometer milestone check complete")

        except Exception as e:
            logger.error("Odometer milestone check failed: %s", str(e))


async def _get_def_low_threshold_percent(db: AsyncSession) -> int:
    """Read notify_def_low_threshold_percent, clamped to 1-99.

    Falls back to 25 when the setting is missing, empty, or non-numeric
    ("banana") — a garbage threshold must not brick the whole check.
    """
    raw = await _get_setting(db, "notify_def_low_threshold_percent", "25")
    try:
        value = int(raw)
    except TypeError, ValueError:
        return 25
    return max(1, min(99, value))


async def check_def_levels() -> None:
    """Check DEF (Diesel Exhaust Fluid) levels and send low-level notifications.

    Runs daily at 11 AM. For each non-archived, diesel-capable vehicle
    with a configured DEF tank capacity, reads the latest fill_level (a 0-1
    fraction) and compares it against notify_def_low_threshold_percent.

    Uses crossing-based dedup via Vehicle.def_low_notified_at rather than a
    time cooldown: DEF depletes over weeks, so a 24h cooldown would either
    nag daily or (if long enough) swallow a genuine post-refill depletion.
    Crossing at/under the threshold notifies once and stamps; recovering
    above the threshold clears the stamp so the next dip re-notifies. The
    stamp only lands when at least one notification backend actually
    dispatched — an all-failed attempt (e.g. a transient Discord outage)
    leaves the vehicle unstamped so the next run retries instead of going
    silent until the next refill-and-dip cycle.
    """
    async with AsyncSessionLocal() as db:
        await load_household_zone(db)
        try:
            dispatcher = NotificationDispatcher(db)
            if not await dispatcher._has_any_service_enabled():
                return

            if not await SettingsService.get_bool(db, "notify_def_low", default=False):
                return

            threshold_percent = await _get_def_low_threshold_percent(db)

            vehicles_result = await db.execute(select(Vehicle).where(Vehicle.archived_at.is_(None)))
            vehicles = vehicles_result.scalars().all()

            for vehicle in vehicles:
                try:
                    if not is_diesel_vehicle(vehicle.fuel_type, vehicle.fuel_type_secondary):
                        continue
                    if not has_def_capacity(vehicle.def_tank_capacity_liters):
                        continue

                    def_result = await db.execute(
                        select(DEFRecord.fill_level, DEFRecord.date)
                        .where(DEFRecord.vin == vehicle.vin, DEFRecord.fill_level.is_not(None))
                        .order_by(DEFRecord.date.desc(), DEFRecord.id.desc())
                        .limit(1)
                    )
                    row = def_result.first()
                    if row is None:
                        continue

                    fill_level, record_date = row
                    if fill_level is None:  # the WHERE drops these; this tells pyright
                        continue
                    percent = fill_level * 100

                    if percent <= threshold_percent:
                        if vehicle.def_low_notified_at is None:
                            vehicle_name = (
                                vehicle.nickname or f"{vehicle.year} {vehicle.make} {vehicle.model}"
                            )
                            remaining_liters = fill_level * vehicle.def_tank_capacity_liters
                            # Owner's units again (see check_odometer_milestones):
                            # the forced litres/gallons pair takes its gallon
                            # flavour from this context, not from an
                            # instance-wide setting.
                            ctx = await render_context_for_vehicle(db, vehicle.vin)
                            dispatch_results = await dispatcher.notify_def_low(
                                vehicle_name=vehicle_name,
                                # The VIN, or the serial a tractor has instead;
                                # never a generated key (#226).
                                identifier=identifier_text(vehicle),
                                percent=percent,
                                remaining_liters=remaining_liters,
                                as_of_date=record_date,
                                ctx=ctx,
                            )
                            # Stamp only on at least one successful dispatch
                            # (mirrors TelemetryService.check_thresholds's
                            # cooldown guard) — an all-failed dict (e.g. a
                            # transient Discord outage) must not start the
                            # crossing-based dedup clock, or the alert stays
                            # silent until the tank refills and dips again,
                            # which can be weeks away.
                            if any(dispatch_results.values()):
                                vehicle.def_low_notified_at = utc_now()
                                logger.info(
                                    "DEF low notification: %s at %.1f%%",
                                    vehicle_name,
                                    percent,
                                )
                            else:
                                logger.warning(
                                    "DEF low notification dispatch failed for %s at "
                                    "%.1f%%; will retry next run",
                                    vehicle_name,
                                    percent,
                                )
                    elif vehicle.def_low_notified_at is not None:
                        # Recovery reset — the next dip below threshold re-notifies.
                        vehicle.def_low_notified_at = None

                except Exception as e:
                    logger.error(
                        "Error checking DEF level for %s: %s",
                        vehicle.vin,
                        str(e),
                    )

            await db.commit()
            logger.info("DEF level check complete")

        except Exception as e:
            logger.error("DEF level check failed: %s", str(e))


#: Days between scheduled recall checks when `nhtsa_recall_check_interval`
#: is blank, not a whole number, or outside 1..MAX_RECALL_CHECK_INTERVAL_DAYS.
DEFAULT_RECALL_CHECK_INTERVAL_DAYS = 7

#: Ten years. Without a ceiling, `timedelta(days=n)` overflows above
#: 999,999,999 days and every daily run would fail instead of checking.
MAX_RECALL_CHECK_INTERVAL_DAYS = 3650

#: A daily tick can land a moment short of N whole days after the last
#: check's stamp; this slack makes it due then, not a whole day late.
RECALL_CHECK_SLACK = timedelta(hours=1)


async def _recall_check_interval_days(db: AsyncSession) -> int:
    """Read nhtsa_recall_check_interval as a whole number of days.

    Falls back to DEFAULT_RECALL_CHECK_INTERVAL_DAYS for a blank, non-integer,
    below-1 or above-MAX_RECALL_CHECK_INTERVAL_DAYS value.
    """
    raw = await _get_setting(db, "nhtsa_recall_check_interval")
    try:
        days = int(raw.strip())
    except ValueError:
        return DEFAULT_RECALL_CHECK_INTERVAL_DAYS
    if not 1 <= days <= MAX_RECALL_CHECK_INTERVAL_DAYS:
        return DEFAULT_RECALL_CHECK_INTERVAL_DAYS
    return days


async def _recall_check_due(db: AsyncSession, now: datetime, stamp_key: str) -> bool:
    """Whether the recall source whose last check is `stamp_key` is due at `now`.

    Each source keeps its own stamp (`nhtsa_last_check`,
    `rappelconso_last_check`), so one source's outage keeps only that source
    due. Due when the stamp is blank, doesn't parse as an ISO timestamp
    (naive is read as UTC), falls outside the calendar once converted to UTC
    (an aware stamp at year 1 or 9999), lies more than RECALL_CHECK_SLACK
    after `now` (a wrong clock at one run, or a restored backup), or is at
    least the interval, less RECALL_CHECK_SLACK, before `now`.
    """
    raw = (await _get_setting(db, stamp_key)).strip()
    if not raw:
        return True
    try:
        last = to_naive_utc(datetime.fromisoformat(raw))
    except ValueError, OverflowError:
        logger.warning(
            "%s %s is not a usable timestamp; checking recalls now",
            stamp_key,
            sanitize_for_log(raw),
        )
        return True
    now = to_naive_utc(now)
    if last - now > RECALL_CHECK_SLACK:
        logger.warning(
            "%s %s is in the future; checking recalls now",
            stamp_key,
            sanitize_for_log(raw),
        )
        return True
    interval = timedelta(days=await _recall_check_interval_days(db))
    return now - last >= interval - RECALL_CHECK_SLACK


async def check_recalls_all_vehicles() -> None:
    """Auto-check recalls for all vehicles, each source when its interval is due.

    Runs daily at 2 AM UTC. A source is asked when it is switched on (NHTSA
    needs nhtsa_enabled and nhtsa_auto_check, RappelConso its own switch) and
    nhtsa_recall_check_interval days (less an hour) have passed since its OWN
    last check (nhtsa_last_check, rappelconso_last_check). The pass skips when
    no source is due. Otherwise it asks every due source that covers each
    vehicle's country (NHTSA, RappelConso in France, #211), inserts new
    recalls, and sends notifications for newly discovered ones.
    nhtsa_auto_check is NHTSA's alone (F-4): with it off, RappelConso's
    scheduled checks still run.

    A source's outage for any vehicle leaves its own stamp unchanged, so the
    next daily run asks that source again and not the other; the recalls
    found meanwhile are committed anyway, because they were already
    announced, and the (source, identifier) check keeps the retry from
    storing or announcing them twice. A VIN NHTSA can't resolve to a make,
    model and year counts as checked. A source that wasn't asked, for no
    vehicle it covers or because it wasn't due, keeps its stamp, and so does
    every due source when a vehicle errors before any source answers for it.
    """
    from app.services.recall_service import sync_vehicle_recalls
    from app.services.recalls.base import SOURCE_NHTSA, SOURCE_RAPPELCONSO
    from app.services.recalls.rappelconso import (
        ENABLED_SETTING as RAPPELCONSO_ENABLED_SETTING,
    )
    from app.services.recalls.rappelconso import (
        LAST_CHECK_SETTING as RAPPELCONSO_LAST_CHECK_SETTING,
    )

    async with AsyncSessionLocal() as db:
        await load_household_zone(db)
        try:
            # nhtsa_enabled still keeps NHTSA from being asked: its provider
            # checks it (`NHTSARecallProvider.enabled`). nhtsa_auto_check
            # drops NHTSA from this scheduled pass only (F-4). The pass stops
            # here only when RappelConso (#211) is off too, so a household
            # that switched NHTSA off keeps its French recalls.
            nhtsa_auto = await SettingsService.get_bool(db, "nhtsa_auto_check", True)
            nhtsa_scheduled = nhtsa_auto and await SettingsService.get_bool(
                db, "nhtsa_enabled", True
            )
            rappelconso_scheduled = await SettingsService.get_bool(
                db, RAPPELCONSO_ENABLED_SETTING, True
            )
            if not nhtsa_scheduled and not rappelconso_scheduled:
                logger.info("No recall source is checked on a schedule, skipping")
                return
            now = utc_now()
            # Each source on its own clock: a RappelConso outage keeps
            # RappelConso due without asking NHTSA again early, and the
            # other way round.
            nhtsa_due = nhtsa_scheduled and await _recall_check_due(db, now, "nhtsa_last_check")
            rappelconso_due = rappelconso_scheduled and await _recall_check_due(
                db, now, RAPPELCONSO_LAST_CHECK_SETTING
            )
            if not nhtsa_due and not rappelconso_due:
                logger.debug("No recall source is due yet, skipping")
                return
            skip = frozenset(
                source
                for source, due in (
                    (SOURCE_NHTSA, nhtsa_due),
                    (SOURCE_RAPPELCONSO, rappelconso_due),
                )
                if not due
            )

            dispatcher = NotificationDispatcher(db)

            # Get all active vehicles
            vehicles_result = await db.execute(select(Vehicle).where(Vehicle.archived_at.is_(None)))
            vehicles = vehicles_result.scalars().all()

            total_new = 0
            outage = False
            rappelconso_failed = False
            # The sources some vehicle was actually asked: one that covers no
            # vehicle (RappelConso with no French car) keeps its stamp, so the
            # first vehicle it does cover is asked the next night.
            asked: set[str] = set()
            # A vehicle no source got to (its own error, not a provider's):
            # every due stamp waits, so it's retried the next night.
            incomplete = False

            for vehicle in vehicles:
                try:
                    vehicle_name = (
                        vehicle.nickname or f"{vehicle.year} {vehicle.make} {vehicle.model}"
                    )

                    # Every source that covers the vehicle's country (#211):
                    # NHTSA where no profile says otherwise, RappelConso in
                    # France. Stores what is new and commits.
                    outcome = await sync_vehicle_recalls(db, vehicle, skip=skip)
                    asked.update(outcome.providers)
                    new_count = outcome.new_count
                    # A provider's failure is caught in the sync; an NHTSA
                    # outage still holds nhtsa_last_check back.
                    if outcome.nhtsa_unavailable:
                        outage = True
                    if SOURCE_RAPPELCONSO in outcome.failed:
                        rappelconso_failed = True

                    if new_count > 0:
                        total_new += new_count
                        await dispatcher.notify_recall_detected(
                            vehicle_name=vehicle_name,
                            recall_count=new_count,
                        )
                        logger.info(
                            "Found %d new recall(s) for %s",
                            new_count,
                            vehicle_name,
                        )

                except ValueError as e:
                    logger.warning(
                        "Recalls can't be checked for %s: %s",
                        vehicle.vin,
                        str(e),
                    )
                except Exception as e:
                    incomplete = True
                    logger.error(
                        "Error checking recalls for %s: %s",
                        vehicle.vin,
                        str(e),
                    )

                # Rate limit: 2 seconds between vehicles, whatever NHTSA
                # answered, so an outage isn't sent the fleet back to back.
                # After the handlers rather than in a `finally`, so a
                # cancelled job stops at once.
                await asyncio.sleep(2)

            # The commit always runs: recalls found this pass were announced
            # already. Only a source's stamp waits for a pass it fully
            # answered, and a source this pass didn't ask keeps its stamp.
            if nhtsa_due and SOURCE_NHTSA in asked:
                if outage or incomplete:
                    logger.warning(
                        "NHTSA recall check incomplete; nhtsa_last_check unchanged, "
                        "the next run retries"
                    )
                else:
                    await SettingsService.set(db, "nhtsa_last_check", now.isoformat())
            if rappelconso_due and SOURCE_RAPPELCONSO in asked:
                if rappelconso_failed or incomplete:
                    logger.warning(
                        "RappelConso recall check incomplete; %s unchanged, the next run retries",
                        RAPPELCONSO_LAST_CHECK_SETTING,
                    )
                else:
                    await SettingsService.set(db, RAPPELCONSO_LAST_CHECK_SETTING, now.isoformat())
            await db.commit()

            logger.info(
                "NHTSA recall check complete. Found %d new recall(s) across %d vehicle(s)",
                total_new,
                len(vehicles),
            )

        except Exception as e:
            logger.error("NHTSA recall check failed: %s", str(e))


async def check_reminder_notifications() -> None:
    """Check pending vehicle reminders and send notifications for due items.

    Raises the brake reminders time alone has made due first, so one raised
    today goes out today.
    """
    logger.info("Running reminder notification check...")
    try:
        async with AsyncSessionLocal() as db:
            await load_household_zone(db)
            from app.services.brake_service import BrakeService
            from app.services.reminder_service import check_due_reminders

            try:
                await BrakeService(db).refresh_reminders()
            except Exception as e:
                # The notifications still go out without it.
                await db.rollback()
                logger.error("Brake reminder refresh failed: %s", str(e))
            await check_due_reminders(db)
        logger.info("Reminder notification check completed")
    except Exception as e:
        logger.error("Reminder notification check failed: %s", str(e))


async def sync_inspection_schedules() -> None:
    """Keep every vehicle's periodic inspection reminder in line with its
    country profile (#211): what no write hook saw, once a day."""
    logger.info("Running inspection schedule sync...")
    try:
        async with AsyncSessionLocal() as db:
            await load_household_zone(db)
            from app.services.inspection_schedule_service import sync_all

            counts = await sync_all(db)
        logger.info("Inspection schedule sync completed: %s", counts)
    except Exception as e:
        logger.error("Inspection schedule sync failed: %s", str(e))


async def auto_archive_inactive_vehicles() -> None:
    """Archive vehicles with no recent activity when auto_archive_inactive_days > 0.

    Instance-wide by design: settings in MyGarage are global, not per-user, so the
    single admin-set threshold applies to every owner's vehicles. The settings
    description says so. Archiving is reversible from the archived list.
    """
    from datetime import date as date_cls

    from sqlalchemy import func

    from app.models.hours import HoursRecord
    from app.models.settings import Setting

    try:
        async with AsyncSessionLocal() as db:
            await load_household_zone(db)
            setting = (
                await db.execute(select(Setting).where(Setting.key == "auto_archive_inactive_days"))
            ).scalar_one_or_none()
            try:
                days = int((setting.value if setting and setting.value else "0") or "0")
            except ValueError:
                days = 0
            if days <= 0:
                return

            cutoff_date = household_today() - timedelta(days=days)
            vehicles = (
                (await db.execute(select(Vehicle).where(Vehicle.archived_at.is_(None))))
                .scalars()
                .all()
            )

            # One grouped query per activity table instead of four per vehicle.
            # MAX(date) is the right aggregate here: this asks "when was anything
            # last logged", not "which row is canonical".
            vins = [v.vin for v in vehicles]
            last_activity: dict[str, list[date_cls]] = {}
            if vins:
                for model, date_col in (
                    (ServiceVisit, ServiceVisit.date),
                    (FuelRecord, FuelRecord.date),
                    (OdometerRecord, OdometerRecord.date),
                    (HoursRecord, HoursRecord.date),
                ):
                    rows = await db.execute(
                        select(model.vin, func.max(date_col))
                        .where(model.vin.in_(vins))
                        .group_by(model.vin)
                    )
                    for vin, latest in rows:
                        if latest is not None:
                            last_activity.setdefault(vin, []).append(latest)

            archived: list[str] = []
            for vehicle in vehicles:
                latest_dates: list[date_cls] = list(last_activity.get(vehicle.vin, []))

                for ts in (vehicle.updated_at, vehicle.created_at):
                    if ts is None:
                        continue
                    # Stored naive UTC; the comparison is between calendar
                    # dates, so convert into the household zone first.
                    latest_dates.append(household_date(ts))

                if not latest_dates or max(latest_dates) >= cutoff_date:
                    continue

                vehicle.archived_at = utc_now()
                vehicle.archive_reason = "Other"
                vehicle.archive_notes = f"Auto-archived after {days} days of inactivity"
                vehicle.archived_visible = False
                archived.append(vehicle.vin)

            if archived:
                await db.commit()
                logger.info("Auto-archived %d inactive vehicle(s)", len(archived))
                # #211: pause the inspection engine like the archive routes do. The
                # daily sync skips archived vehicles, so nothing else would. Each
                # pause locks and commits on its own and logs its own failure.
                from app.services.inspection_schedule_service import pause_vehicle_locked

                for vin in archived:
                    await pause_vehicle_locked(db, vin)
    except Exception as e:
        logger.error("Auto-archive inactive vehicles failed: %s", str(e))


def start_scheduler() -> None:
    """Start the scheduled tasks.

    Only starts if SCHEDULER_ENABLED=true (explicit opt-in, fail-closed).

    Schedules (container local time; only the recall check is pinned to UTC):
        - Daily reset at midnight for daily-limited providers
        - Monthly reset on 1st at midnight for monthly-limited providers
        - Maintenance notification check at 8 AM (brake reminders raised first)
        - Document expiration check at 9 AM
        - Odometer milestone check at 10 AM
        - DEF level check at 11 AM
        - NHTSA recall check daily at 2 AM UTC, when its interval is due
        - LiveLink: Session timeout check every minute
        - LiveLink: Device offline check every 5 minutes
        - LiveLink: Pending offline finalization every 15 seconds
        - LiveLink: Daily summary generation at 1 AM
        - LiveLink: Firmware check at 3 AM
        - LiveLink: Telemetry pruning at 4 AM
        - Auto-archive inactive vehicles at 5 AM
    """
    if os.environ.get("SCHEDULER_ENABLED", "").lower() != "true":
        logger.warning(
            "Scheduler disabled (SCHEDULER_ENABLED != 'true'). "
            "Background jobs will not run in this process."
        )
        return

    logger.info("Scheduler enabled — starting background jobs.")

    # Daily reset at midnight
    scheduler.add_job(
        reset_daily_limits,
        "cron",
        hour=0,
        minute=0,
        id="reset_daily_limits",
        replace_existing=True,
    )

    scheduler.add_job(
        cleanup_expired_auth_state,
        "cron",
        hour=3,
        minute=15,
        id="cleanup_expired_auth_state",
        replace_existing=True,
    )

    # Monthly reset on 1st at midnight
    scheduler.add_job(
        reset_monthly_limits,
        "cron",
        day=1,
        hour=0,
        minute=0,
        id="reset_monthly_limits",
        replace_existing=True,
    )

    # Reminder notification check at 8:00 AM
    scheduler.add_job(
        check_reminder_notifications,
        "cron",
        hour=8,
        minute=0,
        id="check_reminder_notifications",
        replace_existing=True,
    )

    # Document expiration check at 9 AM
    scheduler.add_job(
        check_expiring_documents,
        "cron",
        hour=9,
        minute=0,
        id="check_expiring_documents",
        replace_existing=True,
    )

    # Odometer milestone check at 10 AM
    scheduler.add_job(
        check_odometer_milestones,
        "cron",
        hour=10,
        minute=0,
        id="check_odometer_milestones",
        replace_existing=True,
    )

    # DEF level check at 11 AM
    scheduler.add_job(
        check_def_levels,
        "cron",
        hour=11,
        minute=0,
        id="check_def_levels",
        replace_existing=True,
    )

    # NHTSA recall check daily at 2 AM UTC; the job itself decides whether
    # nhtsa_recall_check_interval is due. The only job pinned to UTC: the
    # scheduler has no timezone, so the other jobs run on the container's
    # local zone. The due check's hour of slack assumes 24 hours
    # between ticks, and a local-zone cron puts 23 or 25 between them on DST days.
    scheduler.add_job(
        check_recalls_all_vehicles,
        "cron",
        hour=2,
        minute=0,
        timezone="UTC",
        id="check_recalls_all_vehicles",
        replace_existing=True,
    )

    # LiveLink tasks
    scheduler.add_job(
        check_session_timeouts,
        "interval",
        minutes=1,
        id="check_session_timeouts",
        replace_existing=True,
    )
    scheduler.add_job(
        check_device_offline_status,
        "interval",
        minutes=5,
        id="check_device_offline_status",
        replace_existing=True,
    )
    scheduler.add_job(
        finalize_pending_offlines,
        "interval",
        seconds=15,
        id="finalize_pending_offlines",
        replace_existing=True,
    )
    scheduler.add_job(
        generate_daily_summaries,
        "cron",
        hour=1,
        minute=0,
        id="generate_daily_summaries",
        replace_existing=True,
    )
    scheduler.add_job(
        check_firmware_updates,
        "cron",
        hour=3,
        minute=0,
        id="check_firmware_updates",
        replace_existing=True,
    )
    scheduler.add_job(
        prune_old_telemetry,
        "cron",
        hour=4,
        minute=0,
        id="prune_old_telemetry",
        replace_existing=True,
    )

    # Auto-archive inactive vehicles at 5 AM (no-op when setting is 0)
    scheduler.add_job(
        auto_archive_inactive_vehicles,
        "cron",
        hour=5,
        minute=0,
        id="auto_archive_inactive_vehicles",
        replace_existing=True,
    )

    # Periodic inspection reminders from the country profiles at 6 AM UTC
    # (#211), before the 8 AM reminder notification check reads them.
    scheduler.add_job(
        sync_inspection_schedules,
        "cron",
        hour=6,
        minute=0,
        id="sync_inspection_schedules",
        replace_existing=True,
    )

    scheduler.start()
    logger.info("Scheduled tasks started")


def stop_scheduler() -> None:
    """Stop the scheduled tasks."""
    if scheduler.running:
        scheduler.shutdown()
        logger.info("Scheduled tasks stopped")
