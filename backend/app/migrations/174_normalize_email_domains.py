"""Store account emails normalized, so domain case no longer splits an address.

A typed-in email goes through EmailStr, which lowercases the domain, but an
SSO auto-created account kept whatever case the provider sent, so a row can
hold ``bob@Example.COM``. Lookups now compare
``app.utils.emails.normalize_email`` spellings; this stores each row in that
spelling once, so an exact match finds it again.

- Only ``users.email`` is read; address-book emails are left alone.
- A row that isn't a bare address (``app.utils.emails.is_bare_address``:
  padded, ``Name <addr>``, or a lookalike like a fullwidth domain) is left as
  it is, with a warning, and sits out the twin rule. Only a malformed SSO claim
  could store one, and folding it would hand that account someone else's address.
- Twins, rows that normalize to the same address: if one already holds the
  normal spelling nothing changes, otherwise the lowest id takes it and the
  rest keep theirs. ``users.email`` is unique, so two can't both get it.
  Either way a warning names their ids, so an admin can sort them out.

Logs name user ids, never addresses. Not FATAL: lookups compare normalized
spellings whether or not this ran, so the app works without it and it retries
next boot. ``upgrade(conn)``: the work and the stamp commit together. A second
run writes nothing, since every row already holds its normal spelling, sits in
a twin group that has a holder, or isn't a bare address.
"""

from __future__ import annotations

import logging

from sqlalchemy import Connection, Integer, String, column, inspect, select, table, update

from app.utils.emails import is_bare_address, normalize_email

logger = logging.getLogger(__name__)

FATAL = False

_users = table("users", column("id", Integer), column("email", String))


def upgrade(conn: Connection) -> None:
    """Give every bare account email its normalized spelling, one holder per address."""
    if not inspect(conn).has_table("users"):
        logger.info("174: no users table, nothing to normalize")
        return

    rows = conn.execute(select(_users.c.id, _users.c.email).order_by(_users.c.id)).all()

    # Group everything before writing anything, so each twin group is whole.
    # Rows come in id order, so every list below is sorted already.
    groups: dict[str, list[tuple[int, str]]] = {}
    not_bare: list[int] = []
    for user_id, stored in rows:
        if not is_bare_address(stored):
            not_bare.append(user_id)
            continue
        groups.setdefault(normalize_email(stored), []).append((user_id, stored))

    if not_bare:
        logger.warning(
            "174: users %s have an email that isn't a bare address, left as they are",
            not_bare,
        )

    changed: list[int] = []
    for address, members in groups.items():
        ids = [user_id for user_id, _stored in members]
        holder = next((user_id for user_id, stored in members if stored == address), None)
        if len(members) > 1 and holder is not None:
            logger.warning(
                "174: users %s hold one address in different spellings; "
                "user %d already has the normal one, so none changed",
                ids,
                holder,
            )
            continue
        if holder is not None:
            continue
        # A lone row, or twins with no holder: the lowest id takes the address.
        taker = ids[0]
        conn.execute(update(_users).where(_users.c.id == taker).values(email=address))
        changed.append(taker)
        if len(members) > 1:
            logger.warning(
                "174: users %s hold one address in different spellings; "
                "user %d took the normal one, the others keep theirs",
                ids,
                taker,
            )

    logger.info("174: normalized %d account emails, user ids %s", len(changed), changed)
