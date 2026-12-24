"""The revocation generation's helpers on their own.

The generation is one row a sweep bumps and an SSO sign-in checks. A missing
row reads as 0, and both the bump and the check put it back, so the check
always has a row to lock. The wait on a bump in flight is a PostgreSQL row
lock, so that test skips on SQLite.
"""

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.auth_revocation import AuthRevocationGeneration
from app.services.auth_revocation import (
    REVOCATION_ROW_ID,
    bump_revocation_generation,
    read_revocation_generation,
    revocation_generation_unchanged,
)
from tests._lock_waits import gave_up_waiting

# The helpers take a bare session, so nothing else here asks for the schema.
pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.usefixtures("init_test_db")]

type Sessions = async_sessionmaker[AsyncSession]


async def test_generation_from_a_missing_row(test_sessionmaker: Sessions) -> None:
    # Both dialects.
    async with test_sessionmaker() as s:
        await s.execute(delete(AuthRevocationGeneration))
        await s.commit()
        assert await read_revocation_generation(s) == 0
        for expected in (1, 2):
            await bump_revocation_generation(s)
            await s.commit()
            assert await read_revocation_generation(s) == expected
        assert await revocation_generation_unchanged(s, 0) is False
        assert await revocation_generation_unchanged(s, 2) is True
        await s.rollback()


@pytest.mark.parametrize("row", ["missing", "present"])
async def test_check_waits_for_a_bump_in_flight(
    pg_only: None, test_sessionmaker: Sessions, impatient: Sessions, row: str
) -> None:
    async with test_sessionmaker() as s:
        await s.execute(delete(AuthRevocationGeneration))
        if row == "present":
            s.add(AuthRevocationGeneration(id=REVOCATION_ROW_ID, generation=0))
        await s.commit()
    async with test_sessionmaker() as holder:
        await bump_revocation_generation(holder)  # uncommitted: an insert, or an update
        async with impatient() as s:
            with pytest.raises(DBAPIError) as caught:
                await revocation_generation_unchanged(s, 0)
            # Missing: only the check's insert-or-nothing waits on the holder's insert.
            assert gave_up_waiting(caught.value)
        await holder.rollback()
