"""Who holds an account email, whatever case its domain was stored in.

Rows go in with their spelling set directly, the way accounts saved before
the domain was normalized still hold them.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.services.user_emails import email_holders
from tests._users import TEST_PASSWORD_HASH

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def made_users(db_session: AsyncSession) -> AsyncIterator[list[int]]:
    """Ids of the users a test stores, deleted afterwards."""
    ids: list[int] = []
    yield ids
    await db_session.rollback()
    await db_session.execute(delete(User).where(User.id.in_(ids)))
    await db_session.commit()


async def _stored_as(db_session: AsyncSession, made_users: list[int], email: str) -> int:
    """A user whose email is stored with exactly this spelling."""
    user = User(
        username=f"holder_{uuid.uuid4().hex[:10]}",
        email=email,
        hashed_password=TEST_PASSWORD_HASH,
        is_active=True,
        is_admin=False,
    )
    db_session.add(user)
    await db_session.commit()
    made_users.append(user.id)
    return user.id


async def test_email_holders(db_session: AsyncSession, made_users: list[int]) -> None:
    """Holders in any domain case, exact spelling first, then by id."""
    tag = uuid.uuid4().hex[:10]
    a = await _stored_as(db_session, made_users, f"eve_{tag}@EXAMPLE.com")
    b = await _stored_as(db_session, made_users, f"eve_{tag}@Example.COM")

    assert await email_holders(db_session, f"eve_{tag}@example.com") == [a, b]
    # The argument is normalized too.
    assert await email_holders(db_session, f"eve_{tag}@EXAMPLE.COM") == [a, b]
    # The part before the @ keeps its case, so this is someone else.
    assert await email_holders(db_session, f"Eve_{tag}@example.com") == []

    c = await _stored_as(db_session, made_users, f"eve_{tag}@example.com")

    assert await email_holders(db_session, f"eve_{tag}@example.com") == [c, a, b]
    assert await email_holders(db_session, f"eve_{tag}@EXAMPLE.COM") == [c, a, b]
    # The exact holder is whoever has the normalized spelling, not the raw argument's.
    assert await email_holders(db_session, f"eve_{tag}@EXAMPLE.com") == [c, a, b]

    # Newest id, but its spelling sorts between a's and b's. Without an ORDER BY,
    # SQLite reads the email index and hands the rows back in spelling order.
    d = await _stored_as(db_session, made_users, f"eve_{tag}@ExAmple.com")

    assert await email_holders(db_session, f"eve_{tag}@example.com") == [c, a, b, d]


async def test_a_stored_value_that_isnt_a_bare_address_holds_nothing(
    db_session: AsyncSession, made_users: list[int]
) -> None:
    """A display name or a lookalike domain would normalize onto the address, but holds nothing."""
    tag = uuid.uuid4().hex[:10]
    await _stored_as(db_session, made_users, f"Eve <eve_{tag}@example.com>")
    await _stored_as(db_session, made_users, f"eve_{tag}@ｅｘａｍｐｌｅ.com")  # fullwidth domain

    assert await email_holders(db_session, f"eve_{tag}@example.com") == []

    # A bare twin stored after them is the only holder.
    bare = await _stored_as(db_session, made_users, f"eve_{tag}@EXAMPLE.com")

    assert await email_holders(db_session, f"eve_{tag}@example.com") == [bare]


@pytest.mark.parametrize(
    ("stored", "typed"),
    [
        # n with a tilde, then an uppercase punycode label for bücher.de
        ("\u00f1_{tag}@XN--BCHER-KVA.de", "\u00f1_{tag}@b\u00fccher.de"),
        # Greek capitals KOS, held by the plain-sigma spelling
        ("x_{tag}@\u039a\u039f\u03a3-1.gr", "x_{tag}@\u03ba\u03bf\u03c3-1.gr"),
    ],
    ids=["punycode", "greek"],
)
async def test_a_punycode_or_greek_spelling_holds_its_address(
    db_session: AsyncSession, made_users: list[int], stored: str, typed: str
) -> None:
    """A stored A-label or uppercase Greek domain holds the address as it's typed."""
    tag = uuid.uuid4().hex[:10]
    holder = await _stored_as(db_session, made_users, stored.format(tag=tag))

    assert await email_holders(db_session, typed.format(tag=tag)) == [holder]
