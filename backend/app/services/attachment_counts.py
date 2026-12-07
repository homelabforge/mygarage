"""How many attachments each record has, for the paperclips on a list."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.attachment import Attachment


async def attachment_counts(
    db: AsyncSession, record_type: str, ids: Collection[int]
) -> dict[int, int]:
    """Attachment count per record id, in one grouped query. A record with none is left out."""
    if not ids:
        return {}
    rows = await db.execute(
        select(Attachment.record_id, func.count())
        .where(Attachment.record_type == record_type, Attachment.record_id.in_(ids))
        .group_by(Attachment.record_id)
    )
    return {record_id: count for record_id, count in rows.all()}
