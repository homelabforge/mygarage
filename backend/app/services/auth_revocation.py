"""The revocation generation, so an SSO sign-in can tell a sweep overtook it.

An SSO sign-in commits its account change, then issues its session in another
transaction, so a sweep that ends SSO sign-ins can run whole in between. Those
sweeps bump this one-row counter right after they lock every user row and
before their first delete, and each SSO route reads it before its first step,
then checks it again after its own write and before each commit. A sign-in that
finds it moved rolls back and answers the refusal a sweep that beat it already
gets; the lock order is user rows, then this row.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth_revocation import AuthRevocationGeneration

#: The one row the counter lives in.
REVOCATION_ROW_ID: Final = 1

_GENERATION = select(AuthRevocationGeneration.generation).where(
    AuthRevocationGeneration.id == REVOCATION_ROW_ID
)


class SignInOvertakenError(Exception):
    """A sweep that ends SSO sign-ins ran since this sign-in started."""


def _on_sqlite(db: AsyncSession) -> bool:
    return db.get_bind().dialect.name == "sqlite"


async def read_revocation_generation(db: AsyncSession) -> int:
    """The current count, a plain read, for a sign-in's snapshot. No row reads as 0."""
    found = await db.execute(_GENERATION)
    return found.scalar_one_or_none() or 0


async def bump_revocation_generation(db: AsyncSession) -> None:
    """Move the count on, in the sweep's own transaction. The caller commits.

    An upsert, so a missing row becomes 1, never the 0 a sign-in read. On
    PostgreSQL the row stays locked to the sweep's commit, so a sign-in's check
    waits for it, or the bump waits for a check that got there first.
    """
    insert = sqlite_insert if _on_sqlite(db) else pg_insert
    statement = insert(AuthRevocationGeneration).values(id=REVOCATION_ROW_ID, generation=1)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=["id"],
            set_={"generation": AuthRevocationGeneration.generation + 1},
        )
    )


async def revocation_generation_unchanged(db: AsyncSession, seen: int) -> bool:
    """Whether the count is still the one this sign-in read, held to its commit.

    It puts the row back first if it's missing, since a share lock on a missing
    row waits for nothing; that insert also waits on a bump in flight. Then it
    reads the count `FOR SHARE` (PostgreSQL), so a sweep's bump waits for this
    sign-in's commit and its deletes see what it committed. On SQLite call it
    after the sign-in's own write, which holds the database write lock already.

    Returns:
        True when no sweep ran since `seen` was read.
    """
    insert = sqlite_insert if _on_sqlite(db) else pg_insert
    await db.execute(
        insert(AuthRevocationGeneration)
        .values(id=REVOCATION_ROW_ID, generation=0)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    found = await db.execute(_GENERATION.with_for_update(read=True))
    return found.scalar_one() == seen
