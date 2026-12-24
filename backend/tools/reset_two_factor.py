"""Clear a user's local two-factor authentication and all browser sessions.

This is the break-glass path for the only administrator who lost both their
authenticator and their recovery codes. A signed-in administrator can reset
another account from the UI; this tool does the same for an operator at the
server. It does not bypass an admin policy: the next password sign-in puts the
account through enrollment again.

Run it inside the container:

    docker exec -w /app mygarage python tools/reset_two_factor.py --username X
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import Connection, delete, insert, select
from sqlalchemy.exc import DBAPIError

sys.path.insert(0, ".")

from app.database import Base  # noqa: E402
from app.models.audit_log import AuditLog  # noqa: E402
from app.models.auth_challenge import AuthChallenge  # noqa: E402
from app.models.auth_session import AuthSession  # noqa: E402
from app.models.csrf_token import CSRFToken  # noqa: E402
from app.models.two_factor import UserRecoveryCode, UserTwoFactor  # noqa: E402
from app.models.user import User  # noqa: E402
from app.utils.datetime_utils import utc_now  # noqa: E402
from tools._tool_db import create_tool_engine  # noqa: E402

_USERS = Base.metadata.tables[User.__tablename__]
_SESSIONS = Base.metadata.tables[AuthSession.__tablename__]
_CHALLENGES = Base.metadata.tables[AuthChallenge.__tablename__]
_CSRF = Base.metadata.tables[CSRFToken.__tablename__]
_FACTORS = Base.metadata.tables[UserTwoFactor.__tablename__]
_RECOVERY = Base.metadata.tables[UserRecoveryCode.__tablename__]
_AUDIT = Base.metadata.tables[AuditLog.__tablename__]


def reset_two_factor(conn: Connection, username: str) -> bool:
    """Clear the account's factor, recovery codes, and sessions. Returns whether it had a factor.

    The caller owns the transaction, so the deletion and its audit row commit
    together. Raises LookupError when no account has this username.
    """
    # The user's row before any auth row, like every other writer of them, so
    # this waits out a self-service change instead of deadlocking with it.
    user_id = conn.execute(
        select(_USERS.c.id).where(_USERS.c.username == username).with_for_update(key_share=True)
    ).scalar_one_or_none()
    if user_id is None:
        raise LookupError(f"No user named {username!r}.")

    conn.execute(delete(_RECOVERY).where(_RECOVERY.c.user_id == user_id))
    # Read the factor after the first delete: on SQLite that's what takes the
    # write lock, so a confirm or disable can't land between this read and its delete.
    had_factor = (
        conn.execute(
            select(_FACTORS.c.user_id).where(
                _FACTORS.c.user_id == user_id,
                _FACTORS.c.confirmed_at.is_not(None),
            )
        ).scalar_one_or_none()
        is not None
    )
    conn.execute(delete(_FACTORS).where(_FACTORS.c.user_id == user_id))
    # Sessions before their CSRF rows, the order housekeeping's cascade takes them in.
    conn.execute(delete(_SESSIONS).where(_SESSIONS.c.user_id == user_id))
    conn.execute(delete(_CHALLENGES).where(_CHALLENGES.c.user_id == user_id))
    # SQLite opens tools without foreign keys, so the AuthSession cascade
    # doesn't run: delete the session-bound CSRF rows explicitly.
    conn.execute(delete(_CSRF).where(_CSRF.c.user_id == user_id))
    conn.execute(
        insert(_AUDIT).values(
            timestamp=utc_now(),
            user_id=None,
            username="system",
            action="two_factor_reset",
            resource_type="user",
            resource_id=str(user_id),
            details={"username": username, "was_enabled": had_factor, "via": "cli"},
            success=1,
        )
    )
    return had_factor


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--username", required=True, help="The MyGarage account to reset.")
    parser.add_argument(
        "--db",
        help=(
            "Database to operate on: a path to mygarage.db or a full SQLAlchemy URL. "
            "Omit to use the instance's configured database."
        ),
    )
    return parser.parse_args(argv)


def _first_line(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return lines[0] if lines else type(exc).__name__


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        engine = create_tool_engine(args.db)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    except DBAPIError as exc:
        print(f"Database error: {_first_line(exc.orig or exc)}", file=sys.stderr)
        return 1
    try:
        with engine.begin() as conn:
            had_factor = reset_two_factor(conn, args.username)
    except LookupError as exc:
        print(exc, file=sys.stderr)
        return 1
    except DBAPIError as exc:
        print(f"Database error: {_first_line(exc.orig or exc)}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    state = "Two-factor authentication and all sessions" if had_factor else "All sessions"
    print(f"{state} cleared for {args.username}. They sign in again with their password.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
