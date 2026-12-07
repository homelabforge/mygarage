"""What the household has typed on service lines before, offered again in the form (#320)."""

import datetime as dt
import logging
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.service_vocab import is_service_category
from app.database import get_db
from app.models.service_line_item import ServiceLineItem
from app.models.service_visit import ServiceVisit
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.service_visit import ServiceDescriptionsResponse
from app.services.auth import require_auth, visible_vehicles_filter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/service-descriptions", tags=["Service Visits"])

#: How many a category offers. The list scrolls, so this only bounds the payload.
REMEMBERED_PER_CATEGORY = 100

# The line item schemas' max_length. An old backup can hold longer text, and
# offering it would only fail the save.
_SAVEABLE_LENGTH = 200


def fold(text: str) -> str:
    """The key two spellings merge on. LineItemEditor's matchKey is the same fold,
    so the form never shows two rows the list here counts as one: NFKC (a PDF's
    ligatures, a decomposed accent), spacing collapsed, lowercased, ß as ss.
    """
    return _collapsed(unicodedata.normalize("NFKC", text)).lower().replace("ß", "ss")


def _collapsed(text: str) -> str:
    """Runs of spacing as one space. A zero-width no-break space counts, as in the
    browser's \\s: a PDF can leave one where the word break was."""
    return " ".join(text.replace("\ufeff", " ").split())


@dataclass
class _Entry:
    uses: int
    latest: tuple[dt.date, int]
    text: str


def rank_descriptions(
    rows: Iterable[tuple[int, str | None, str, str | None, dt.date]],
) -> dict[str, list[str]]:
    """Fold (line id, line category, description, visit category, visit date) rows
    into each category's list.

    Variants that fold the same are one entry. It's spelled the way the newest
    line had it (visit date, then line id, from the same row), and that row
    also dates it for the ranking: most uses first, then most recent.
    """
    entries: dict[tuple[str, str], _Entry] = {}
    for line_id, line_category, description, visit_category, day in rows:
        if is_service_category(line_category):
            category = line_category
        elif is_service_category(visit_category):
            category = visit_category
        else:
            continue
        text = _collapsed(description)
        if not text or len(text) > _SAVEABLE_LENGTH:
            continue
        key = (category, fold(text))
        latest = (day, line_id)
        entry = entries.get(key)
        if entry is None:
            entries[key] = _Entry(uses=1, latest=latest, text=text)
            continue
        entry.uses += 1
        if latest > entry.latest:
            entry.latest, entry.text = latest, text

    per_category: dict[str, list[_Entry]] = {}
    for (category, _), entry in entries.items():
        per_category.setdefault(category, []).append(entry)
    return {
        category: [
            e.text
            for e in sorted(found, key=lambda e: (e.uses, e.latest), reverse=True)[
                :REMEMBERED_PER_CATEGORY
            ]
        ]
        for category, found in per_category.items()
    }


@router.get("", response_model=ServiceDescriptionsResponse)
async def list_service_descriptions(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(require_auth),
) -> ServiceDescriptionsResponse:
    """Descriptions from every visit the caller can read, archived vehicles too.

    Global rather than per vehicle: what you typed for one car is offered on
    the next. A line with no usable category of its own takes its visit's.
    """
    query = (
        select(
            ServiceLineItem.id,
            ServiceLineItem.category,
            ServiceLineItem.description,
            ServiceVisit.service_category,
            ServiceVisit.date,
        )
        .join(ServiceVisit, ServiceVisit.id == ServiceLineItem.visit_id)
        .join(Vehicle, Vehicle.vin == ServiceVisit.vin)
    )
    scope = visible_vehicles_filter(current_user)
    if scope is not None:
        query = query.where(scope)
    rows = (await db.execute(query)).all()
    return ServiceDescriptionsResponse(by_category=rank_descriptions(rows))
