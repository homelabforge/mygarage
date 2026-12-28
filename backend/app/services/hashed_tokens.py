"""Tokens the browser holds and the database only keeps a digest of.

CSRF tokens, pending SSO links and 2FA recovery codes are handed out once in
plaintext and stored as their SHA-256 hex digest, so someone who can read the
database (a backup, a stray copy of the file) can't replay what's in it. Every
lookup hashes what it was given and compares digests.

CSRF tokens and SSO links come from ``secrets.token_urlsafe(48)``, 384 random
bits; recovery codes are 80 random bits (``two_factor._new_recovery_code``).
None of them is a password a person picked, so a plain SHA-256 is enough. A
slow password hash buys nothing against a space nobody can search (same
reasoning as ``widget_auth``).
"""

import hashlib
import secrets
from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.csrf_token import CSRFToken
from app.utils.datetime_utils import utc_now

#: Random bytes per token; 48 bytes is 64 URL-safe characters.
TOKEN_BYTES = 48


def hash_token(token: str) -> str:
    """Return the SHA-256 hex digest of a random token, the form the database keeps."""
    # codeql[py/weak-sensitive-data-hashing] - random token (80 to 384 bits), not a password; see module docstring.
    return hashlib.sha256(token.encode()).hexdigest()


async def issue_csrf_token(
    db: AsyncSession,
    user_id: int,
    session_id: int,
    expires_at: datetime,
) -> str:
    """Store a new CSRF token for this auth session and return the plaintext.

    The token belongs to one browser session: the CSRF middleware requires the
    request's session cookie to match ``session_id``. Clears that session's
    expired tokens first. Doesn't commit: the caller's commit carries it.
    """
    await db.execute(
        delete(CSRFToken).where(
            CSRFToken.session_id == session_id,
            CSRFToken.expires_at <= utc_now(),
        )
    )
    token = secrets.token_urlsafe(TOKEN_BYTES)
    db.add(
        CSRFToken(
            token=hash_token(token),
            user_id=user_id,
            session_id=session_id,
            expires_at=expires_at,
        )
    )
    return token
