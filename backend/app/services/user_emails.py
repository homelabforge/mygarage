"""Who holds an account email.

Accounts saved before the domain was normalized can hold the same address in
another domain case, so an exact SQL match misses them. A household has a
handful of accounts, so this reads them all and compares normalized spellings.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.utils.emails import is_bare_address, normalize_email


async def email_holders(db: AsyncSession, email: str) -> list[int]:
    """Ids of the accounts whose stored email normalizes to ``normalize_email(email)``.

    The exact holder comes first: the account stored as the normalized
    spelling, not the raw argument's (``users.email`` is unique, so at most
    one). The rest follow by ascending id. Nobody holding it gives ``[]``.
    A stored value that isn't a bare address holds nothing, the same rule
    the SSO claim and migration 174 follow.
    """
    address = normalize_email(email)
    rows = await db.execute(select(User.id, User.email).order_by(User.id))
    exact: list[int] = []
    twins: list[int] = []
    for user_id, stored in rows.all():
        if not is_bare_address(stored):
            continue
        if stored == address:
            exact.append(user_id)
        elif normalize_email(stored) == address:
            twins.append(user_id)
    return exact + twins
