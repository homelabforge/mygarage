"""Global search across vehicles, insurance policies and reminders."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.insurance import InsurancePolicy
from app.models.reminder import Reminder
from app.models.user import User
from app.services.auth import accessible_vehicles, require_auth
from app.services.insurance_service import InsuranceService

router = APIRouter(prefix="/api/search", tags=["Search"])


def _folded(text: str | None) -> str:
    """Text the way search compares it: Unicode case-folded, both sides.

    Matching happens here, not in SQL: SQLite's LIKE only folds ASCII, so
    Étoile and étoile never met there, while PostgreSQL's ILIKE did. A % or _
    in the query is just text this way, too.
    """
    return (text or "").casefold()


class SearchHit(BaseModel):
    """A single search result."""

    type: Literal["vehicle", "policy", "reminder"]
    id: str
    title: str
    subtitle: str | None = None
    vin: str | None = None
    href: str


class SearchResponse(BaseModel):
    """Global search response."""

    query: str
    results: list[SearchHit] = Field(default_factory=list)


@router.get("", response_model=SearchResponse)
async def global_search(
    q: str = Query(..., min_length=1, max_length=100, description="Search query"),
    limit: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> SearchResponse:
    """Search vehicles (nickname/VIN/plate/make/model), insurance policies
    (provider/policy number/notes) and pending reminders, in that order."""
    query = q.strip()
    if not query:
        return SearchResponse(query=q, results=[])

    vehicles = await accessible_vehicles(db, current_user)
    vins = [v.vin for v in vehicles]
    vin_lookup = {v.vin: v for v in vehicles}
    needle = _folded(query)

    results: list[SearchHit] = []

    for vehicle in vehicles:
        haystacks = [
            vehicle.nickname or "",
            # A generated key isn't searchable; the serial / HIN is (#226).
            vehicle.vin if vehicle.identifier_type == "vin" else "",
            vehicle.identifier or "",
            vehicle.license_plate or "",
            vehicle.make or "",
            vehicle.model or "",
            f"{vehicle.year or ''} {vehicle.make or ''} {vehicle.model or ''}".strip(),
        ]
        if any(needle in _folded(h) for h in haystacks):
            label = vehicle.nickname or vehicle.identifier or vehicle.vin
            subtitle_parts = [
                str(vehicle.year) if vehicle.year else None,
                vehicle.make,
                vehicle.model,
            ]
            results.append(
                SearchHit(
                    type="vehicle",
                    id=vehicle.vin,
                    title=label,
                    subtitle=" ".join(p for p in subtitle_parts if p) or None,
                    vin=vehicle.vin,
                    href=f"/vehicles/{vehicle.vin}",
                )
            )
        if len(results) >= limit:
            return SearchResponse(query=query, results=results[:limit])

    # Policies go before reminders so a pile of reminder hits can't bury them.
    # Expired ones count too, the Insurance page opens them from the link. No
    # LIMIT here: the read rule runs in Python, so a LIMITed page of policies
    # this caller can't read would hide the one they can. A household has a
    # handful, so they're all read and matched here.
    policy_result = await db.execute(
        select(InsurancePolicy).order_by(InsurancePolicy.end_date.desc(), InsurancePolicy.id.desc())
    )
    policies = [
        policy
        for policy in policy_result.scalars().all()
        if any(
            needle in _folded(text)
            for text in (policy.provider, policy.policy_number, policy.notes)
        )
    ]
    # Access costs a couple of queries, so only pay for it when something matched.
    access = await InsuranceService(db).access_for(current_user) if policies else None
    for policy in policies:
        if access is None or not access.can_read(policy):
            continue
        results.append(
            SearchHit(
                type="policy",
                id=str(policy.id),
                title=policy.provider,
                subtitle=policy.policy_number,
                href=f"/insurance?policy={policy.id}",
            )
        )
        if len(results) >= limit:
            return SearchResponse(query=query, results=results[:limit])

    if vins:
        # Every pending reminder is matched, with no LIMIT first: filtering a
        # LIMITed page meant one outside the newest `limit` rows could never
        # be found, so a real match reported "no results".
        reminder_result = await db.execute(
            select(Reminder)
            .where(Reminder.vin.in_(vins), Reminder.status == "pending")
            .order_by(Reminder.created_at.desc())
        )
        for reminder in reminder_result.scalars().all():
            if not any(needle in _folded(text) for text in (reminder.title, reminder.notes)):
                continue
            vehicle = vin_lookup.get(reminder.vin)
            results.append(
                SearchHit(
                    type="reminder",
                    id=str(reminder.id),
                    title=reminder.title,
                    subtitle=vehicle.nickname if vehicle else reminder.vin,
                    vin=reminder.vin,
                    href=f"/vehicles/{reminder.vin}?tab=reminders",
                )
            )
            if len(results) >= limit:
                break

    return SearchResponse(query=query, results=results[:limit])
