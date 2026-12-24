"""OIDC authentication routes.

Provides endpoints for OIDC/OpenID Connect authentication flow:
- /api/auth/oidc/config - Get OIDC configuration (public)
- /api/auth/oidc/login - Initiate OIDC flow (redirects to provider)
- /api/auth/oidc/callback - Handle OIDC callback
- /api/auth/oidc/test - Test OIDC connection (admin only when sign-in is on)
"""

import json
import logging
from typing import Any, NoReturn

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from joserfc.errors import JoseError
from pydantic import BaseModel, Field
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.constants.oidc import SSO_ACCOUNT_DISABLED, SSOError
from app.database import get_db
from app.exceptions import (
    OIDCLinkTwoFactorRequiredError,
    OIDCLoginRefusedError,
    PendingLinkRequiredError,
    SSRFProtectionError,
)
from app.models.audit_log import USER_AGENT_MAX_LENGTH, AuditLog
from app.models.user import User
from app.services import oidc as oidc_service
from app.services.auth import get_current_admin_user
from app.services.auth_revocation import (
    SignInOvertakenError,
    read_revocation_generation,
    revocation_generation_unchanged,
)
from app.services.auth_sessions import issue_authenticated_session
from app.services.auth_settings import (
    AuthSettingsConflictError,
    ensure_local_mode_usable,
    ensure_sso_mode_usable,
    lock_auth_settings,
    revoke_sso_sessions_if_needed,
)
from app.services.oidc.config import (
    OIDC_CLIENT_SECRET_KEY,
    checked_redirect_uri,
    effective_oidc_value,
)
from app.services.oidc.linking import LINK_EXPIRED
from app.services.settings_service import SettingsService, parse_bool, reenter_message
from app.services.two_factor import (
    TwoFactorError,
    TwoFactorLocked,
    TwoFactorNotEnabled,
    TwoFactorUnavailable,
    lockout_error,
)
from app.services.user_lock import lock_user_row, take_sqlite_write_lock
from app.utils.auth_cookies import set_session_cookie
from app.utils.datetime_utils import utc_now
from app.utils.logging_utils import sanitize_for_log
from app.utils.request_scheme import get_external_base_url

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/oidc", tags=["oidc"])


def _external_base(request: Request) -> str:
    """Scheme+host+prefix for URLs the browser/IdP will hit (#107).

    Thin alias over the shared helper, which the LiveLink/Torque ingest URLs
    also use — the resolution rule lives in one place.
    """
    return get_external_base_url(request)


def _frontend_base(request: Request) -> str:
    """Scheme+host+prefix for frontend redirects (#107)."""
    return _external_base(request)


def _to_login(request: Request, code: SSOError) -> RedirectResponse:
    """Send the browser back to the login page with why SSO didn't sign it in.

    The login start and the callback are full-page navigations, so this is what
    the person sees instead of a page of JSON. Only the code goes in the URL,
    and no cookie is set.
    """
    return RedirectResponse(
        f"{_frontend_base(request)}/login?sso_error={code.value}",
        status_code=status.HTTP_302_FOUND,
    )


# The IdP's error text is free-form and goes to the log, so it's cut short.
_IDP_ERROR_LOG_LENGTH = 200

# One shot per process, module-level so tests can reset it. No await between
# the check and the set, so one event loop can't log it twice.
_warned_blank_redirect_uri = False


def _warn_if_redirect_uri_blank(config: dict[str, str]) -> None:
    """Warn once when SSO's callback URL is coming from the request (A-15).

    With ``oidc_redirect_uri`` blank, the login route builds the base URL from
    X-Forwarded-Host or Host (``_external_base``) and ``create_authorization_url``
    only appends the callback path, so a forged header becomes the redirect_uri
    the IdP is asked to send the code to. Only an IdP that skips exact matching
    accepts that, so it's a nudge to pin the setting, not a refusal.
    """
    global _warned_blank_redirect_uri
    if _warned_blank_redirect_uri or config.get("redirect_uri", "").strip():
        return
    _warned_blank_redirect_uri = True
    logger.warning(
        "oidc_redirect_uri is blank, so SSO builds its callback URL from each request's "
        "X-Forwarded-Host or Host header. Set it in Settings > System > Configure OIDC > "
        "Callback URL to your public callback URL and register exactly that URL at your "
        "identity provider, never a wildcard (see SECURITY.md). Logged once."
    )


# Initialize rate limiter for auth endpoints
limiter = Limiter(key_func=get_remote_address)


def _request_origin(request: Request) -> tuple[str | None, str]:
    """The request's client IP and user agent, as the audit rows record them.

    The user agent is cut to the audit column's length, since PostgreSQL refuses
    a longer one and that would fail the commit it rides in.
    """
    ip_address = request.client.host if request.client else None
    return ip_address, request.headers.get("user-agent", "")[:USER_AGENT_MAX_LENGTH]


async def _audit_login_refused(
    db: AsyncSession,
    request: Request,
    reason: str,
    username: str | None,
    *,
    details: dict[str, Any] | None = None,
) -> None:
    """Record a refused SSO login and commit it.

    The caller refuses the login right after, with a redirect or a 403, and
    ``get_db`` rolls back on the 403's exception, so the row only survives
    because it's committed here. Anything the refused step left uncommitted is
    rolled back first, so this commit carries the audit row and nothing else.

    Args:
        db: Database session
        request: The request, for the IP and user agent
        reason: Why the login was refused (the refusal's message)
        username: The matched account's username, or None if none matched
        details: The refusal's extra keys for the row; ``reason`` always wins
    """
    await db.rollback()
    ip_address, user_agent = _request_origin(request)
    db.add(
        AuditLog(
            user_id=None,
            username=username,
            action="oidc_login_refused",
            details={**(details or {}), "reason": reason},
            success=0,
            ip_address=ip_address,
            user_agent=user_agent,
            timestamp=utc_now(),
        )
    )
    await db.commit()


class OIDCConfigResponse(BaseModel):
    """OIDC configuration response (safe for frontend)."""

    enabled: bool
    provider_name: str
    issuer_url: str
    client_id: str
    scopes: str


class OIDCAdminConfig(BaseModel):
    """Full admin OIDC configuration (canonical homelab OIDC settings contract).

    `client_secret` follows the §5.4(3) wire convention:
      - GET returns the literal "********" placeholder when stored, "" otherwise.
      - PUT with empty string OR the placeholder preserves the stored value.

    `redirect_uri` pins the SSO callback URL; "" builds it from each request.
    PUT leaves it alone when the field is left out.
    """

    enabled: bool = False
    provider_name: str = ""
    issuer_url: str = ""
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = ""
    scopes: str = "openid profile email"
    auto_create_users: bool = True
    admin_group: str = ""
    username_claim: str = "preferred_username"
    email_claim: str = "email"
    full_name_claim: str = "name"


class OIDCAdminConfigResponse(OIDCAdminConfig):
    """The admin GET's shape: the PUT body plus what only a read can report.

    A separate model, so the PUT body doesn't accept `client_secret_unreadable`.
    """

    client_secret_unreadable: bool = Field(
        default=False,
        description=(
            "True when a client secret is stored but can't be decrypted with the "
            "current settings key. `client_secret` still shows the placeholder; "
            "saving it keeps the stored value. Re-enter the secret to replace it."
        ),
    )


class OIDCTestRequest(BaseModel):
    """OIDC connection test request."""

    issuer_url: str
    client_id: str
    client_secret: str


class OIDCTestResult(BaseModel):
    """Canonical OIDC test result per plan §5.4(4)."""

    ok: bool
    error: str | None = None
    detail: str | None = None
    issuer: str | None = None
    algorithms_supported: list[str] | None = None


class LinkOIDCAccountRequest(BaseModel):
    """The pending-link token, the account's password and a factor code if needed.

    The code is a TOTP or recovery code, needed only when the account has a
    confirmed factor.
    """

    token: str
    password: str
    two_factor_code: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "A current TOTP or recovery code, needed only when the account has a confirmed "
            'factor. A right password without it then answers `{"requires_two_factor": true}`.'
        ),
    )


@router.get("/config", response_model=OIDCConfigResponse)
async def get_oidc_config(db: AsyncSession = Depends(get_db)):
    """Get OIDC configuration (safe for frontend, no secrets).

    Returns:
        OIDC configuration without sensitive data
    """
    config = await oidc_service.get_oidc_config(db)

    return OIDCConfigResponse(
        enabled=parse_bool(config.get("enabled"), default=False),
        provider_name=config.get("provider_name", ""),
        issuer_url=config.get("issuer_url", ""),
        client_id=config.get("client_id", ""),
        scopes=effective_oidc_value(config, "scopes"),
    )


def _checked_redirect_uri(raw: str) -> str:
    """The callback URL to store, per ``checked_redirect_uri``, or a 422.

    Raises:
        HTTPException 422: If it's neither blank nor an absolute http(s) URL
    """
    try:
        return checked_redirect_uri(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="redirect_uri must be an absolute http(s) URL with no #fragment"
        ) from exc


@router.get("/config/admin", response_model=OIDCAdminConfigResponse)
async def get_oidc_admin_config(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Get the full admin OIDC configuration (admin-only).

    Returns the canonical shape per plan §5.4; client_secret is masked with the
    literal "********" placeholder when stored.
    """
    # current_user is None only when auth_mode == "none" (auth disabled), which
    # this endpoint allows — same as every other admin surface. Gating it instead
    # deadlocks bootstrap: Settings -> System PUTs this endpoint before the batch
    # that carries auth_mode, so enabling auth would require auth. Nothing leaks
    # either way — the secret is masked here, and GET /api/settings is already
    # open in that mode.
    config = await oidc_service.get_oidc_config(db)
    # Login reads the decrypted secret, where unreadable is "" (unset). Here a
    # stored secret that can't be decrypted is still configured (D3a), so the
    # row itself says so.
    secret_row = await SettingsService.get(db, OIDC_CLIENT_SECRET_KEY)
    secret_unreadable = secret_row is not None and secret_row.unreadable
    return OIDCAdminConfigResponse(
        enabled=parse_bool(config.get("enabled"), default=False),
        provider_name=config.get("provider_name", ""),
        issuer_url=config.get("issuer_url", ""),
        client_id=config.get("client_id", ""),
        client_secret=(
            oidc_service.MASKED_SECRET_PLACEHOLDER
            if secret_unreadable
            else oidc_service.display_mask_secret(config.get("client_secret", ""))
        ),
        client_secret_unreadable=secret_unreadable,
        redirect_uri=config.get("redirect_uri", ""),
        scopes=effective_oidc_value(config, "scopes"),
        # Missing falls back to "true", so on; blank is off (R4), as at login.
        auto_create_users=parse_bool(config.get("auto_create_users", "true"), default=False),
        admin_group=config.get("admin_group", ""),
        username_claim=effective_oidc_value(config, "username_claim"),
        email_claim=effective_oidc_value(config, "email_claim"),
        full_name_claim=effective_oidc_value(config, "full_name_claim"),
    )


@router.put("/config/admin")
async def put_oidc_admin_config(
    request: Request,
    payload: OIDCAdminConfig,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Update the admin OIDC configuration (admin-only).

    Enforces the §5.4 wire contract:
      - empty `client_secret` (or the masked placeholder) preserves the stored value
      - issuer_url has trailing slash + whitespace stripped before persisting
      - `redirect_uri` left out preserves the stored value; sent, it's stripped and
        must be an absolute http(s) URL or blank, else a 422 and nothing is written
      - client_id is stripped before persisting
      - 409, and nothing written, when sign-in is set to SSO and this would turn SSO
        off or blank its issuer URL or client ID; also in local sign-in, when SSO is
        on with both set, this would turn it off or blank either, and no active admin
        has a password
    """
    # current_user is None only when auth_mode == "none" (auth disabled), which
    # this endpoint allows — see the GET above for why gating it deadlocks bootstrap.
    await lock_auth_settings(db)

    # Left out, the stored pin stays, so an older client can't wipe it. Checked
    # here, not on the model: the GET builds that model from what's stored.
    redirect_update: dict[str, str] = {}
    if "redirect_uri" in payload.model_fields_set:
        redirect_update["redirect_uri"] = _checked_redirect_uri(payload.redirect_uri)

    # §5.4(2): empty or the placeholder preserves the stored secret. Left out of
    # the write, so the row isn't touched: writing back the decrypted copy would
    # blank a secret that can't be decrypted (D3a).
    secret_update: dict[str, str] = {}
    if payload.client_secret and not oidc_service.is_masked_secret(payload.client_secret):
        secret_update["client_secret"] = payload.client_secret

    # §5.4(1): normalize issuer URL.
    issuer_url = payload.issuer_url.strip().rstrip("/")
    client_id = payload.client_id.strip()
    enabled = "true" if payload.enabled else "false"

    # Checked against exactly what's written, under the lock taken above.
    new_sso: dict[str, str | None] = {
        "oidc_enabled": enabled,
        "oidc_issuer_url": issuer_url,
        "oidc_client_id": client_id,
    }
    try:
        await ensure_sso_mode_usable(db, new_sso)
        await ensure_local_mode_usable(db, new_sso)
    except AuthSettingsConflictError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc

    before_config = await oidc_service.get_oidc_config(db)
    await oidc_service.write_oidc_config(
        db,
        {
            "enabled": enabled,
            "provider_name": payload.provider_name,
            "issuer_url": issuer_url,
            "client_id": client_id,
            **secret_update,
            "scopes": payload.scopes.strip(),
            "auto_create_users": "true" if payload.auto_create_users else "false",
            "admin_group": payload.admin_group,
            "username_claim": payload.username_claim.strip(),
            "email_claim": payload.email_claim.strip(),
            "full_name_claim": payload.full_name_claim.strip(),
            **redirect_update,
        },
        commit=False,
    )
    # The admin saving this keeps their session, so a typo can still be fixed.
    acting = getattr(request.state, "auth_session", None)
    await revoke_sso_sessions_if_needed(
        db,
        {
            "oidc_enabled": before_config.get("enabled"),
            "oidc_issuer_url": before_config.get("issuer_url"),
            "oidc_client_id": before_config.get("client_id"),
        },
        new_sso,
        except_session_id=acting.id if acting is not None else None,
    )
    await db.commit()

    logger.info(
        "OIDC admin configuration updated by user %s",
        sanitize_for_log(current_user.username) if current_user else "<auth disabled>",
    )
    return {"message": "OIDC configuration updated successfully"}


@router.get("/login")
@limiter.limit(settings.rate_limit_auth)
async def oidc_login(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Initiate OIDC authentication flow.

    Redirects user to OIDC provider for authentication. The browser gets here by
    full-page navigation, so a failure redirects to the login page with
    ``?sso_error=failed`` instead of answering with JSON.

    Query Parameters:
        redirect_to: Optional URL to redirect to after successful login

    Returns:
        Redirect to OIDC provider authorization endpoint, or to the login page
    """
    # Read before the config, so a sweep that runs from here on refuses this login's state row.
    seen = await read_revocation_generation(db)

    # Get OIDC configuration
    config = await oidc_service.get_oidc_config(db)

    # Check if OIDC is enabled
    if not parse_bool(config.get("enabled"), default=False):
        logger.warning("OIDC login started while OIDC authentication is not enabled")
        return _to_login(request, SSOError.FAILED)

    # Validate configuration
    issuer_url = config.get("issuer_url", "").strip()
    client_id = config.get("client_id", "").strip()

    if not issuer_url or not client_id:
        logger.warning("OIDC login started but OIDC is missing its issuer_url or client_id")
        return _to_login(request, SSOError.FAILED)

    # Fetch provider metadata. Either failure is already logged by the service.
    try:
        metadata = await oidc_service.get_provider_metadata(issuer_url)
    except SSRFProtectionError:
        return _to_login(request, SSOError.FAILED)
    if not metadata:
        return _to_login(request, SSOError.FAILED)

    # Determine base URL for redirect URI (scheme/host/prefix, #107)
    base_url = _external_base(request)

    # Create authorization URL
    try:
        auth_url, state = await oidc_service.create_authorization_url(
            db, config, metadata, base_url, generation=seen
        )
    except SignInOvertakenError:
        # A sweep ran since the read. FAILED is what a login after a disable gets,
        # and a retry starts clean.
        return _to_login(request, SSOError.FAILED)
    except httpx.TimeoutException:
        logger.error("OIDC provider timeout creating authorization URL")
        return _to_login(request, SSOError.FAILED)
    except httpx.ConnectError:
        logger.error("Cannot connect to OIDC provider")
        return _to_login(request, SSOError.FAILED)
    except JoseError as e:
        logger.error("OIDC JWT error creating authorization URL: %s", sanitize_for_log(e))
        return _to_login(request, SSOError.FAILED)
    except (ValueError, KeyError) as e:
        logger.error("OIDC configuration error: %s", sanitize_for_log(e))
        return _to_login(request, SSOError.FAILED)

    _warn_if_redirect_uri_blank(config)
    logger.info("Redirecting to OIDC provider for authentication (state: %s...)", state[:16])
    return RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)


@router.get("/callback")
@limiter.limit(settings.rate_limit_auth)
async def oidc_callback(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Handle OIDC callback from provider.

    Anything that doesn't sign the person in redirects to the login page with
    ``?sso_error=<code>`` (an ``SSOError`` value) and sets no cookie. A refusal
    is audited first.

    Query Parameters:
        code: Authorization code from provider
        state: State parameter for CSRF protection
        error: The provider's error, when it sends one instead of a code

    Returns:
        Redirect to the frontend: the OIDC success page with the auth cookie set,
        the link account page, or the login page
    """
    # The state is a live login secret, so only its prefix goes in. A cancel can come with no state.
    logger.info(
        "Received OIDC callback (state: %s)",
        f"{sanitize_for_log(state[:16])}..." if state else None,
    )

    # The IdP sends ?error= and no code when the person cancels or it refuses.
    if error or not code or not state:
        if state:
            # Spend it, so a sign-in that ends here doesn't leave it live for 10 minutes.
            await oidc_service.validate_and_consume_state(db, state)
        if error:
            description = request.query_params.get("error_description", "")
            logger.warning(
                "OIDC provider returned an error: %s (%s)",
                sanitize_for_log(error[:_IDP_ERROR_LOG_LENGTH]),
                sanitize_for_log(description[:_IDP_ERROR_LOG_LENGTH]),
            )
        else:
            logger.warning("OIDC callback is missing its code or state")
        cancelled = error == "access_denied"
        return _to_login(request, SSOError.CANCELLED if cancelled else SSOError.FAILED)

    # Read before anything else, so a sweep that runs from here on refuses this sign-in.
    seen = await read_revocation_generation(db)

    # Validate and consume state from database. state.py logs a bad one.
    state_data = await oidc_service.validate_and_consume_state(db, state)
    if not state_data:
        return _to_login(request, SSOError.EXPIRED)

    # Get OIDC configuration
    config = await oidc_service.get_oidc_config(db)
    issuer_url = config.get("issuer_url", "").strip()

    # Fetch provider metadata. Each provider step below logs its own failure.
    try:
        metadata = await oidc_service.get_provider_metadata(issuer_url)
    except SSRFProtectionError:
        return _to_login(request, SSOError.FAILED)
    if not metadata:
        return _to_login(request, SSOError.FAILED)

    # Exchange code for tokens (with PKCE verifier from stored state)
    redirect_uri = state_data["redirect_uri"]
    code_verifier = state_data.get("code_verifier")
    tokens = await oidc_service.exchange_code_for_tokens(
        code, config, metadata, redirect_uri, code_verifier=code_verifier
    )
    if not tokens:
        return _to_login(request, SSOError.FAILED)

    # Verify ID token
    id_token = tokens.get("id_token")
    if not id_token:
        logger.error("OIDC provider did not return an ID token")
        return _to_login(request, SSOError.FAILED)

    nonce = state_data["nonce"]
    claims = await oidc_service.verify_id_token(id_token, config, metadata, nonce)
    if not claims:
        return _to_login(request, SSOError.FAILED)
    subject = claims.get("sub")

    # Fetch userinfo (optional, provides additional claims)
    access_token = tokens.get("access_token")
    userinfo = None
    if access_token:
        userinfo = await oidc_service.get_userinfo(access_token, metadata)

    # Create or update user from OIDC claims. Anything other than these two
    # exceptions propagates untouched. The origin goes along for the audit row
    # an armed relink writes.
    ip_address, user_agent = _request_origin(request)
    try:
        user = await oidc_service.create_or_update_user_from_oidc(
            db,
            claims,
            userinfo,
            config,
            ip_address=ip_address,
            user_agent=user_agent,
            generation=seen,
        )
    except SignInOvertakenError:
        return _to_login(request, SSOError.EXPIRED)
    except PendingLinkRequiredError as e:
        # Email or username matched a password account, so confirm it with that password first
        logger.info("Pending link required for username: %s", sanitize_for_log(e.username))

        # Create pending link token
        try:
            pending_token = await oidc_service.create_pending_link_token(
                db,
                e.username,
                e.claims,
                e.userinfo,
                e.config,
                generation=seen,
            )
        except SignInOvertakenError:
            return _to_login(request, SSOError.EXPIRED)

        # Redirect to link account page with token (#107: prefix-aware). The token
        # rides in the fragment, which a browser never sends to a server, so proxy
        # and access logs never see it.
        frontend_url = _frontend_base(request)
        redirect_url = f"{frontend_url}/auth/link-account#token={pending_token}"
        return RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)
    except OIDCLoginRefusedError as e:
        await _audit_login_refused(db, request, e.message, e.username, details=e.details)
        return _to_login(request, e.code)

    # None means no subject, or no linked account and no usable email or username,
    # or the account the email matched changed mid-login. The service logged which.
    if not user:
        return _to_login(request, SSOError.FAILED)

    user_id = user.id
    # The service committed and let the row go, so take it back before issuing.
    await take_sqlite_write_lock(db)
    user = await lock_user_row(db, user_id)
    if user is None:
        # Deleted in the gap. Let the fence go now, not when the session closes.
        await db.rollback()
        return _to_login(request, SSOError.FAILED)
    if user.oidc_subject != subject:
        # Relinked to someone else since this sign-in proved who it is.
        await db.rollback()
        logger.warning(
            "SSO sign-in for user %s refused, the account changed subject mid-login", user_id
        )
        return _to_login(request, SSOError.FAILED)

    # Backstop: the service refuses a disabled account itself, so this only
    # fires when an admin disables it while the login is in flight.
    if not user.is_active:
        await _audit_login_refused(db, request, SSO_ACCOUNT_DISABLED, user.username)
        return _to_login(request, SSOError.ACCOUNT_DISABLED)

    issued = await issue_authenticated_session(db, user, auth_method="oidc")
    # A sweep that ran since this sign-in started has to win. Checked after the insert,
    # so a sweep still in flight either waits for this commit or makes this wait.
    if not await revocation_generation_unchanged(db, seen):
        await db.rollback()
        logger.warning("SSO sign-in for user %s refused, a sign-in sweep ran mid-login", user_id)
        return _to_login(request, SSOError.EXPIRED)
    await db.commit()
    csrf_token_value = issued.csrf_token

    logger.info("OIDC login successful for user: %s", sanitize_for_log(user.username))

    # Set httpOnly cookie and redirect with CSRF token (Security Enhancement v2.10.0)
    # Frontend needs CSRF token for state-changing requests (#107: prefix-aware).
    # Fragment, not query, for the same reason as the link token above.
    frontend_url = _frontend_base(request)
    redirect_url = f"{frontend_url}/auth/oidc/success#csrf_token={csrf_token_value}"

    redirect_response = RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)
    set_session_cookie(redirect_response, request, issued.token, auth_method="oidc")

    return redirect_response


#: The JSON 429's ``detail``, true for every limit, whatever its window.
RATE_LIMITED_DETAIL = "Too many requests. Try again later."

#: The JSON 429's ``code``. Pages match on it, not on the sentence: the
#: two-factor lock answers 429 too, with its own detail and no code.
RATE_LIMITED_CODE = "rate_limited"


def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded) -> Response:
    """Answer a request that went over its rate limit.

    The SSO start and the callback are full-page navigations, so a limited one
    goes back to the login page with ``?sso_error=rate_limited``, like every
    other SSO failure. Every other route gets slowapi's JSON 429 with a
    ``detail`` and a ``code`` added, and a ``Retry-After`` of the limit's
    window; its ``error`` stays for older clients.

    Args:
        request: The limited request
        exc: slowapi's exception for the limit it hit

    Returns:
        A redirect to the login page, or the JSON 429
    """
    # Match on the route's endpoint, not the path. Behind a subpath the path
    # carries the prefix, but the endpoint is the same function either way.
    endpoint = request.scope.get("endpoint")
    if endpoint is oidc_login or endpoint is oidc_callback:
        return _to_login(request, SSOError.RATE_LIMITED)
    limited = _rate_limit_exceeded_handler(request, exc)
    # slowapi only sends "error", and pages read "detail".
    body = {
        **json.loads(bytes(limited.body)),
        "detail": RATE_LIMITED_DETAIL,
        "code": RATE_LIMITED_CODE,
    }
    response = JSONResponse(body, status_code=status.HTTP_429_TOO_MANY_REQUESTS)
    # slowapi's own headers are off, so say when to come back. A fixed window
    # resets within its length, so the whole window is always long enough.
    if exc.limit is not None:
        response.headers["Retry-After"] = str(exc.limit.limit.get_expiry())
    return response


@router.post("/test", response_model=OIDCTestResult)
async def test_oidc_connection(
    test_request: OIDCTestRequest,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
):
    """Test OIDC provider connection (admin only when sign-in is on).

    Returns the canonical `{ok, error, detail, issuer, algorithms_supported}` envelope
    per plan §5.4(4).
    """
    # current_user is None only when auth_mode == "none", same as the config GET
    # and PUT above. In that mode anyone can already PUT the admin config and
    # auth_mode, so there's nothing left to protect, and the issuer fetch still goes
    # through the trusted-host guard (test_test_connection_blocked_issuer pins that).

    # §5.4(2): empty/placeholder secret falls back to the stored value so admins can test before saving.
    client_secret = test_request.client_secret
    if not client_secret or oidc_service.is_masked_secret(client_secret):
        stored = await SettingsService.get(db, OIDC_CLIENT_SECRET_KEY)
        # One decrypt for both questions: can it be read, and what is it.
        read = stored.decrypted() if stored is not None else None
        if read is not None and read.unreadable:
            # Testing with "" would report a provider failure for what is a
            # local one; answer in the §5.4(4) envelope instead (R2-1).
            return OIDCTestResult(
                ok=False,
                error="secret_unreadable",
                detail=reenter_message("OIDC client secret"),
            )
        client_secret = (read.plaintext if read is not None else None) or ""

    issuer_url = test_request.issuer_url.strip().rstrip("/")

    config = {
        "issuer_url": issuer_url,
        "client_id": test_request.client_id,
        "client_secret": client_secret,
    }

    raw = await oidc_service.test_oidc_connection(config)

    if raw.get("success"):
        metadata = raw.get("metadata") or {}
        return OIDCTestResult(
            ok=True,
            issuer=metadata.get("issuer") or issuer_url,
            algorithms_supported=metadata.get("id_token_signing_alg_values_supported") or [],
        )

    if not raw.get("provider_reachable"):
        error_code = "unreachable"
    elif not raw.get("metadata_valid"):
        error_code = "invalid_metadata"
    elif not raw.get("endpoints_found"):
        error_code = "missing_endpoints"
    else:
        error_code = "discovery_failed"

    errors = raw.get("errors") or []
    return OIDCTestResult(
        ok=False,
        error=error_code,
        detail="; ".join(errors) if errors else None,
    )


async def _link_failed(
    db: AsyncSession, ip_address: str | None, user_agent: str, reason: str | None
) -> NoReturn:
    """Commit the `oidc_link_failed` audit row, then raise the link's 401 with `reason`.

    The caller rolls back first anything the refusal shouldn't commit.
    """
    db.add(
        AuditLog(
            user_id=None,
            action="oidc_link_failed",
            details={"reason": reason},
            ip_address=ip_address,
            user_agent=user_agent,
            timestamp=utc_now(),
        )
    )
    await db.commit()
    logger.warning("OIDC link failed: %s", reason)
    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=reason)


@router.post("/link-account")
@limiter.limit(settings.rate_limit_auth)
async def link_oidc_account(
    request: Request,
    response: Response,
    link_request: LinkOIDCAccountRequest,
    db: AsyncSession = Depends(get_db),
):
    """Link an OIDC login to an existing local account once that account is proved.

    This endpoint is called after an OIDC login whose email or username matches
    an existing account that has a password and no OIDC link. The user enters
    that account's password, then a TOTP or recovery code when the account has
    a confirmed local factor.

    A right password sent without a code, on an account with a factor, answers
    `{"requires_two_factor": true}`; the pending token stays live for the code
    step. A link proved with a factor signs out every session the account
    already had.

    Security:
    - Rate limited (5/minute via settings.rate_limit_auth)
    - Wrong passwords and wrong codes count against one per-token limit
      (oidc_link_max_password_attempts, default 3); the last one ends the link
    - Token expires after oidc_link_token_expire_minutes (default 5)
    - A disabled account is refused before the password is checked
    - Audited: a link (its row commits with it), a 401 and a disabled-account 403;
      the code prompt and the 429, 503 and 400 factor failures write no row
    - CSRF-exempt: no session exists yet, so the one-time token is the proof

    Args:
        link_request: Token, password and, when the account has a factor, a code
        request: FastAPI request for audit logging
        response: FastAPI response for setting cookies
        db: Database session

    Returns:
        `{"requires_two_factor": true}` while a code is still needed; on success
        `{"csrf_token", "redirect_url"}`, with the session cookie set

    Raises:
        HTTPException: 401 for an invalid or expired token, or an account already
            linked to another OIDC identity
        HTTPException: 401 when a sign-in sweep ran mid-link, or the account went
            or changed subject before its session was issued
        HTTPException: 401 for a wrong password or a wrong code; the detail says
            how many attempts remain, or that none do
        HTTPException: 403 if user account is disabled
        HTTPException: 429 while the factor is locked
        HTTPException: 503 when the factor can't be verified for a server-side reason
        HTTPException: 400 only when the factor vanishes or fails mid-link
    """
    # Read before anything else, so a sweep that runs from here on refuses this link.
    seen = await read_revocation_generation(db)
    linked_subject = await oidc_service.pending_link_subject(db, link_request.token)

    # Validate and consume pending link token. A link writes its own audit row.
    ip_address, user_agent = _request_origin(request)
    try:
        user, error_message = await oidc_service.validate_and_consume_pending_link(
            db,
            link_request.token,
            link_request.password,
            two_factor_code=link_request.two_factor_code,
            ip_address=ip_address,
            user_agent=user_agent,
        )
    except OIDCLinkTwoFactorRequiredError:
        # The password was right, but the account has a confirmed local factor.
        # The pending token stays live for the code step.
        return {"requires_two_factor": True}
    except OIDCLoginRefusedError as e:
        # A disabled target, refused before its password was checked
        await _audit_login_refused(db, request, e.message, e.username, details=e.details)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=e.message)
    except TwoFactorLocked as exc:
        raise lockout_error(exc) from exc
    except TwoFactorUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Two-factor verification is temporarily unavailable. "
                "Use a recovery code or contact an administrator."
            ),
        ) from exc
    except TwoFactorNotEnabled as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Two-factor authentication is not enabled",
        ) from exc
    except TwoFactorError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Two-factor authentication failed",
        ) from exc

    if user is None:
        await _link_failed(db, ip_address, user_agent, error_message)

    user_id = user.id
    # The link committed and let the row go, so take it back before issuing.
    await take_sqlite_write_lock(db)
    user = await lock_user_row(db, user_id)
    if user is None:
        # Deleted in the gap. Let the fence go before the audit row, as the callback does.
        await db.rollback()
        await _link_failed(db, ip_address, user_agent, LINK_EXPIRED)
    if user.oidc_subject != linked_subject:
        # Relinked to someone else since this link went in.
        await db.rollback()
        logger.warning(
            "SSO sign-in for user %s refused, the account changed subject mid-login", user_id
        )
        await _link_failed(db, ip_address, user_agent, LINK_EXPIRED)

    # Backstop: the link step refuses a disabled account up front, so this only
    # fires when an admin disables it while the link is being committed. The link
    # and its audit row are already in, so this just refuses the login.
    if not user.is_active:
        logger.warning("OIDC link attempt for inactive user: %s", sanitize_for_log(user.username))
        await _audit_login_refused(db, request, SSO_ACCOUNT_DISABLED, user.username)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=SSO_ACCOUNT_DISABLED)

    issued = await issue_authenticated_session(db, user, auth_method="oidc")
    # A sweep that ran since this link started has to win, as in the callback.
    if not await revocation_generation_unchanged(db, seen):
        await db.rollback()
        logger.warning("SSO sign-in for user %s refused, a sign-in sweep ran mid-login", user_id)
        await _link_failed(db, ip_address, user_agent, LINK_EXPIRED)
    await db.commit()
    csrf_token_value = issued.csrf_token

    logger.info("OIDC account linked successfully for user: %s", sanitize_for_log(user.username))

    # Set httpOnly cookie
    set_session_cookie(response, request, issued.token, auth_method="oidc")

    # Return CSRF token and redirect URL
    return {
        "csrf_token": csrf_token_value,
        "redirect_url": "/",
    }
