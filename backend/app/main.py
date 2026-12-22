"""Main FastAPI application for MyGarage."""

import logging
import os
import re
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.types import Scope

from app.config import settings
from app.database import get_db_context, init_db
from app.utils.household_time import household_zone_dependency
from app.utils.html_base import inject_base_href, inline_script_hashes


def _configure_logging() -> None:
    """Configure root logging.

    When MYGARAGE_LOG_PRETTY is truthy, use Rich with a layout that matches
    the tidewatch / vulnforge pretty-log look: time-only prefix (Docker adds
    the date in its log driver), colored level, no logger-name column, no
    wrapping. Otherwise fall back to the plain machine-friendly format
    suitable for log aggregators.
    """
    level = logging.DEBUG if settings.debug else logging.INFO
    pretty = os.getenv("MYGARAGE_LOG_PRETTY", "false").lower() in ("true", "1", "yes")

    handlers: list[logging.Handler]
    fmt: str
    if pretty:
        try:
            from rich.console import Console
            from rich.logging import RichHandler

            # Force a wide console so long log lines don't wrap to multiple
            # rows. Docker's log capture reports the terminal width as 80
            # which makes Rich fold messages aggressively.
            console = Console(
                width=240,
                force_terminal=True,
                no_color=False,
                highlight=False,
            )
            handlers = [
                RichHandler(
                    console=console,
                    rich_tracebacks=True,
                    show_path=False,
                    omit_repeated_times=False,
                    markup=False,
                    log_time_format="[%X]",
                )
            ]
            # Rich already shows time + level columns; we deliberately drop
            # the logger name so the output mirrors tidewatch's compact
            # `[HH:MM:SS] LEVEL  message` shape.
            fmt = "%(message)s"
        except ImportError:
            handlers = [logging.StreamHandler()]
            fmt = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    else:
        handlers = [logging.StreamHandler()]
        fmt = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"

    logging.basicConfig(level=level, format=fmt, handlers=handlers, force=True)
    # httpx logs every request's full URL at INFO. Telegram's bot token is in
    # its URL path, and Discord and Slack webhook URLs are themselves secrets.
    logging.getLogger("httpx").setLevel(logging.WARNING)


_configure_logging()
logger = logging.getLogger(__name__)

#: Environment variables the old JWT auth read, and what replaced them.
_REMOVED_AUTH_ENV_VARS: tuple[tuple[str, str], ...] = (
    (
        "MYGARAGE_SECRET_KEY",
        "browser sessions no longer use a JWT signing key; remove it",
    ),
    (
        "MYGARAGE_ACCESS_TOKEN_EXPIRE_MINUTES",
        "use MYGARAGE_SESSION_IDLE_TIMEOUT_MINUTES and "
        "MYGARAGE_SESSION_ABSOLUTE_TIMEOUT_DAYS for browser session lifetimes",
    ),
    (
        "MYGARAGE_JWT_COOKIE_SAMESITE",
        "the session cookie always uses SameSite=Lax",
    ),
    (
        "MYGARAGE_ALGORITHM",
        "browser sessions no longer use JWTs; remove it",
    ),
    (
        "MYGARAGE_JWT_COOKIE_NAME",
        "use MYGARAGE_SESSION_COOKIE_NAME",
    ),
    (
        "MYGARAGE_JWT_COOKIE_HTTPONLY",
        "the session cookie is always HttpOnly; remove it",
    ),
)


def warn_removed_auth_env_vars() -> None:
    """Warn once per removed JWT variable that an operator still has set."""
    for name, replacement in _REMOVED_AUTH_ENV_VARS:
        if os.environ.get(name, "").strip():
            logger.warning("%s is set but is no longer used: %s", name, replacement)


# Match a Granian access log line and capture the request path and status code.
# Granian's default access format is similar to the Apache combined format:
#   <client> [<date>] "<method> <path>[?query] HTTP/x" <status> <bytes>
# Anchoring the path before ? or whitespace prevents `/health` from matching
# `/health-status`, and the status capture lets us still surface failures
# (>=400) when the liveness check is misbehaving.
_ACCESS_LOG_PATTERN = re.compile(
    r'"(?:GET|HEAD|POST|PUT|DELETE|PATCH|OPTIONS)\s+'
    r"(?P<path>[^\s?]+)"
    r'(?:\?[^\s"]*)?\s+[^"]+"\s+'
    r"(?P<status>\d{3})"
)


class HealthCheckLogFilter(logging.Filter):
    """Suppress successful health-check access log lines.

    Docker's healthcheck hits /health every few seconds; logging each line
    buries everything else. Failures (status >= 400) still pass through so a
    flapping liveness check stays visible.
    """

    def __init__(self, paths: tuple[str, ...] = ("/health", "/healthz")) -> None:
        super().__init__()
        self.paths = paths

    def filter(self, record: logging.LogRecord) -> bool:
        match = _ACCESS_LOG_PATTERN.search(record.getMessage())
        if not match:
            return True
        if match.group("path") not in self.paths:
            return True
        try:
            status = int(match.group("status"))
        except ValueError:
            return True
        return status >= 400


logging.getLogger("granian.access").addFilter(HealthCheckLogFilter())


#: How long shutdown waits for post-commit jobs (alerts, the new-device notice).
#: Well inside Docker's default 10 s stop grace.
POST_COMMIT_SHUTDOWN_SECONDS = 5.0


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    logger.info("Starting MyGarage application...")

    # Up here so it shows in maintenance mode too.
    log_proxy_settings()
    warn_removed_auth_env_vars()

    # The data folder comes first: the restore below takes its lock there.
    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
    except PermissionError as e:
        logger.warning("Could not create the data directory (may already exist): %s", e)

    # A staged full restore lands here, before anything opens the database, so this start's
    # migrations bring an older backup up to date. Ahead of the folders below: an empty one
    # made there would block a swap that a killed start left halfway.
    from app.routes.backup import get_backup_service

    restored_from = get_backup_service().apply_pending_restore()
    from app.services.restore_staging import clear_post_restore, post_restore_pending

    post_restore = post_restore_pending(settings.data_dir)
    restore_source = restored_from or (post_restore or {}).get("source_backup")

    # Create data directories with error handling
    try:
        settings.attachments_dir.mkdir(parents=True, exist_ok=True)
        settings.photos_dir.mkdir(parents=True, exist_ok=True)
        settings.documents_dir.mkdir(parents=True, exist_ok=True)
        (settings.data_dir / "backups").mkdir(parents=True, exist_ok=True)
        logger.info("Data directories verified")
    except PermissionError as e:
        logger.warning("Could not create data directories (may already exist): %s", e)
        # Continue anyway - directories might already exist with correct permissions

    # Initialize database
    await init_db()
    logger.info("Database initialized")

    if restored_from or post_restore:
        # A full backup carries the old database's browser logins, challenges
        # and OIDC flows. The cookies in clients may still be present, so the
        # restored snapshot must not make any of them authoritative again.
        from app.services.audit_logger import AuditLogger
        from app.services.auth_sessions import revoke_all_auth_sessions

        async with get_db_context() as db:
            sessions_revoked = await revoke_all_auth_sessions(db)
            await AuditLogger.log_event(
                db,
                action="full_restore_applied",
                user=None,
                resource_type="backup",
                resource_id=restore_source or "unknown",
                details={
                    "source_backup": restore_source,
                    "sessions_revoked": sessions_revoked,
                },
            )
        logger.warning(
            "Full restore applied from %s; %s browser sessions revoked",
            restore_source,
            sessions_revoked,
        )
        try:
            clear_post_restore(settings.data_dir)
        except OSError as exc:
            # Leaving it makes the next start repeat the harmless auth purge.
            logger.warning("Could not clear the post-restore marker: %s", exc)

    # Initialize default settings
    from app.services.settings_init import initialize_default_settings

    async with get_db_context() as db:
        await initialize_default_settings(db)

        # Check for insecure auth_mode='none' and log warning
        from app.services.auth import get_auth_mode

        auth_mode = await get_auth_mode(db)
        if auth_mode == "none":
            logger.warning("=" * 80)
            logger.warning("⚠️  SECURITY WARNING: Authentication is disabled (auth_mode='none')")
            logger.warning("⚠️  All endpoints are accessible without authentication!")
            logger.warning("⚠️  This should NEVER be used in production environments!")
            logger.warning("=" * 80)

    # The PDF reader's process, so the first upload doesn't wait for it to start.
    from app.services import document_images

    document_images.open_pdf_worker()

    try:
        # Start scheduled background tasks (session timeouts, device offline detection, etc.)
        from app.services.telegram_poller import telegram_poller
        from app.tasks.livelink_tasks import start_mqtt_subscriber, stop_mqtt_subscriber
        from app.tasks.scheduled import start_scheduler, stop_scheduler

        if settings.maintenance_mode:
            # Migrations have run; stop here. Neither the scheduler nor the MQTT
            # subscriber may write, because the whole point of the window is that
            # the repair tools see the data exactly as the migration left it. A
            # buffered dongle replays its backlog within seconds of the broker
            # connecting, which is precisely what this prevents.
            logger.warning("=" * 80)
            logger.warning("MAINTENANCE MODE: scheduler and MQTT subscriber not started")
            logger.warning("MAINTENANCE MODE: telemetry ingest will answer 503")
            logger.warning(
                "MAINTENANCE MODE: unset MYGARAGE_MAINTENANCE_MODE and restart when done"
            )
            logger.warning("=" * 80)
            yield
            logger.info("Shutting down MyGarage application (maintenance mode)...")
            return

        from sqlalchemy.exc import SQLAlchemyError

        from app.services import session_repair
        from app.services.settings_secrets import sweep_secret_settings

        # Encrypts leftover plaintext secrets and re-keys old ones. It logs and
        # swallows its own failures; this guard only keeps a bug in it from
        # stopping the start (it is never fatal). Type name and where it was
        # raised only: an exception's text could carry a setting value.
        try:
            async with get_db_context() as db:
                await sweep_secret_settings(db)
        except Exception as exc:
            frames = traceback.extract_tb(exc.__traceback__)
            where = f"{frames[-1].filename}:{frames[-1].lineno}" if frames else "unknown"
            logger.error(
                "The secret settings sweep stopped (%s at %s); the next start tries again",
                type(exc).__name__,
                where,
            )

        # After the maintenance-mode stop, since it writes. A failure keeps the
        # list, so the next start tries again.
        try:
            async with get_db_context() as db:
                await session_repair.recompute_pending_sessions(db)
        except SQLAlchemyError:
            logger.exception("Recomputing older Torque trips failed; the next start tries again")

        start_scheduler()

        await start_mqtt_subscriber()

        # Always started: it watches its own switches (Settings > Notifications > Telegram).
        await telegram_poller.start()

        yield

        await telegram_poller.stop()
        # Stop MQTT subscriber on shutdown
        await stop_mqtt_subscriber()
        stop_scheduler()
        # After ingest stops, so nothing queues behind it: a notification still
        # being sent gets a few seconds to finish instead of dying with the loop.
        from app.services import post_commit

        await post_commit.shutdown(timeout=POST_COMMIT_SHUTDOWN_SECONDS)
        logger.info("Shutting down MyGarage application...")
    finally:
        # However the start or the stop ends, even raising: the reader goes with the app.
        await document_images.shutdown_pdf_worker()


# Create FastAPI app
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Self-hosted vehicle maintenance tracking application",
    lifespan=lifespan,
    root_path=settings.root_path,
    # The household zone is read per request with the request's own session
    # (FastAPI de-duplicates get_db), so every writer of the timezone row is
    # covered without invalidation code.
    dependencies=[Depends(household_zone_dependency)],
)

# Configure rate limiting
limiter = Limiter(key_func=get_remote_address, default_limits=[settings.rate_limit_default])
app.state.limiter = limiter
from app.routes.oidc import rate_limit_exceeded_handler
from app.utils.error_handlers import register_exception_handler

register_exception_handler(app, RateLimitExceeded, rate_limit_exceeded_handler)

# Add security middleware.
#
# Middleware order matters with pure ASGI middleware: the LAST `add_middleware`
# call is the OUTERMOST layer. CSRF short-circuits with a 403 by emitting
# the response directly, so layers added *after* it still see that response
# and can decorate it. We put CSRF innermost so its 403s flow back through
# RequestID (adds X-Request-ID) and SecurityHeaders (adds CSP, X-Frame-Options
# etc.) on the way out. TrustedProxyMiddleware goes on last, so it's outermost:
# every layer and route sees the real client, and only a trusted proxy's
# X-Forwarded-* headers.
#
# NOTE: `SlowAPIMiddleware` deliberately omitted. As of slowapi 0.1.9 it is
# still a `BaseHTTPMiddleware` subclass, which buffers the response body
# through an asyncio queue and stalls streaming responses (proven on backup
# downloads: ~20 KB/s sustained with bursty 2s-on / 20s-off pattern). The
# middleware only enforces the global `default_limits` value; every
# rate-sensitive endpoint (auth, OIDC, exports, uploads, widget) already
# has an explicit `@limiter.limit(...)` decorator that does not depend on
# this middleware, and the Traefik `common-rates` chain provides the global
# floor (60 req/s per source IP).
from app.middleware import (
    CSRFProtectionMiddleware,
    IngestBodySizeLimitMiddleware,
    MaintenanceModeMiddleware,
    RequestIDMiddleware,
    SecurityHeadersMiddleware,
    TrustedProxyMiddleware,
    log_proxy_settings,
)

# The SPA shell (frontend build) is read here, ahead of the middleware, so the
# CSP can allow-list its inline pre-paint script by hash; the static routes
# further down serve this same string. Empty when there is no build to serve.
static_dir = Path(settings.static_dir)
_index_shell = ""
if static_dir.exists():
    _index_shell = inject_base_href(
        (static_dir / "index.html").read_text(encoding="utf-8"), settings.root_path
    )

# Innermost: the ingest body-size guard runs closest to the app, so its 413
# still flows out through RequestID + SecurityHeaders and is fully decorated.
app.add_middleware(IngestBodySizeLimitMiddleware)
# Just outside it: in maintenance mode there is no point measuring a body we
# are about to refuse.
app.add_middleware(MaintenanceModeMiddleware)
app.add_middleware(CSRFProtectionMiddleware)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(SecurityHeadersMiddleware, script_hashes=inline_script_hashes(_index_shell))

# Add error handlers: the secure ones in production, and a numeric overflow
# is a 422 in either mode.
from app.utils.error_handlers import register_error_handlers

register_error_handlers(app, debug=settings.debug)

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,  # Required for cookie-based authentication
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    allow_headers=[
        "Content-Type",
        "Authorization",
        "X-CSRF-Token",
    ],  # Added CSRF token header
    expose_headers=["Set-Cookie"],
    max_age=600,
)
# Keep this the last add_middleware call so it stays outermost (see the ordering note above).
app.add_middleware(TrustedProxyMiddleware)


# Health check endpoint
@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "app": settings.app_name,
        "version": settings.app_version,
    }


@app.get("/api/health")
async def api_health_check(request: Request):
    """API health check endpoint with authenticator detection."""
    # Check for reverse proxy authenticator headers
    auth_headers = [
        "x-forwarded-user",
        "remote-user",
        "x-auth-request-user",
        "x-authentik-username",
        "x-authentik-email",
        "x-authelia-user",
    ]

    authenticator_detected = any(
        header.lower() in [h.lower() for h in request.headers.keys()] for header in auth_headers
    )

    return {
        "status": "healthy",
        "app": settings.app_name,
        "version": settings.app_version,
        "authenticator_detected": authenticator_detected,
    }


# Import and include routers
from app.routes import (
    address_book_fuel_prices_router,
    address_book_router,
    analytics_router,
    attachments_router,
    backup_router,
    brakes_router,
    calendar_router,
    compliance_router,
    country_profiles_router,
    dashboard_router,
    def_router,
    documents_router,
    export_router,
    external_vehicles_router,
    financing_router,
    fuel_prices_router,
    fuel_router,
    garage_assistant_router,
    hours_router,
    import_router,
    insurance_router,
    maintenance_rules_router,
    maintenance_types_router,
    notes_router,
    notifications_router,
    odometer_router,
    photos_router,
    recalls_router,
    registration_certificate_router,
    reminder_packs_router,
    reminders_router,
    reports_router,
    service_descriptions_router,
    service_visits_router,
    settings_router,
    spot_rental_billing_router,
    spot_rental_router,
    supplies_router,
    tax_router,
    tires_router,
    toll_tags_router,
    toll_transactions_router,
    vehicle_insurance_router,
    vehicle_supplies_router,
    vehicles_router,
    vendors_router,
    vin_router,
    warranty_router,
    window_sticker_router,
)
from app.routes.auth import router as auth_router
from app.routes.family import router as family_router
from app.routes.livelink import router as livelink_ingest_router
from app.routes.livelink_admin import router as livelink_admin_router
from app.routes.livelink_vehicle import router as livelink_vehicle_router
from app.routes.oidc import router as oidc_router
from app.routes.poi import router as poi_router
from app.routes.quick_entry import router as quick_entry_router
from app.routes.search import router as search_router
from app.routes.torque import TorqueTokenRedactionFilter
from app.routes.torque import router as torque_router
from app.routes.webhooks import router as webhooks_router
from app.routes.widget import router as widget_router
from app.routes.widget_keys import router as widget_keys_router
from app.routes.widget_v2 import router as widget_v2_router

app.include_router(auth_router)
app.include_router(family_router)
app.include_router(oidc_router)
app.include_router(vin_router)
app.include_router(vehicles_router)
app.include_router(photos_router)
app.include_router(fuel_router)
app.include_router(garage_assistant_router)
app.include_router(def_router)
app.include_router(odometer_router)
app.include_router(hours_router)
app.include_router(documents_router)
app.include_router(notes_router)
app.include_router(dashboard_router)
app.include_router(external_vehicles_router)
app.include_router(export_router)
app.include_router(import_router)
app.include_router(financing_router)
app.include_router(analytics_router)
app.include_router(warranty_router)
app.include_router(insurance_router)
app.include_router(vehicle_insurance_router)
app.include_router(reports_router)
app.include_router(toll_tags_router)
app.include_router(toll_transactions_router)
app.include_router(recalls_router)
app.include_router(fuel_prices_router)
app.include_router(address_book_fuel_prices_router)
app.include_router(settings_router)
app.include_router(backup_router)
app.include_router(attachments_router)
app.include_router(tax_router)
app.include_router(tires_router)
app.include_router(brakes_router)
app.include_router(spot_rental_router)
app.include_router(spot_rental_billing_router)
app.include_router(address_book_router)
app.include_router(calendar_router)
app.include_router(window_sticker_router)
app.include_router(notifications_router)
app.include_router(poi_router)
app.include_router(vendors_router)
app.include_router(service_visits_router)
app.include_router(service_descriptions_router)
app.include_router(reminders_router)
app.include_router(reminder_packs_router)
app.include_router(country_profiles_router)
app.include_router(compliance_router)
app.include_router(registration_certificate_router)
app.include_router(maintenance_types_router)
app.include_router(maintenance_rules_router)
app.include_router(supplies_router)
app.include_router(vehicle_supplies_router)
app.include_router(livelink_ingest_router)
app.include_router(livelink_admin_router)
app.include_router(livelink_vehicle_router)
app.include_router(torque_router)
logging.getLogger("granian.access").addFilter(TorqueTokenRedactionFilter())
app.include_router(quick_entry_router)
app.include_router(widget_router)
app.include_router(widget_keys_router)
app.include_router(widget_v2_router)
app.include_router(webhooks_router)
app.include_router(search_router)

# Publish the 422 bodies the error handlers really send, not FastAPI's own.
from app.utils.openapi_errors import install_error_schemas

install_error_schemas(app)


# Serve static files (frontend build) in production
if static_dir.exists():
    from fastapi.exception_handlers import http_exception_handler
    from fastapi.responses import FileResponse, HTMLResponse

    # Mutable shell files (sw.js, manifest, index.html) must carry an explicit
    # no-cache: with no Cache-Control, Cloudflare edge-caches .js for 4h
    # (max-age=14400), so tunnel clients can run a stale service worker for
    # hours after a deploy. no-cache still allows ETag revalidation (304s).
    _NO_CACHE = {"Cache-Control": "no-cache"}

    # Serve PWA files with correct MIME types
    @app.get("/sw.js", include_in_schema=False)
    async def service_worker():
        return FileResponse(
            static_dir / "sw.js", media_type="application/javascript", headers=_NO_CACHE
        )

    @app.get("/manifest.json", include_in_schema=False)
    async def manifest():
        return FileResponse(
            static_dir / "manifest.json", media_type="application/json", headers=_NO_CACHE
        )

    # Serve icon files with correct MIME type
    @app.get("/icon-192.png", include_in_schema=False)
    async def icon_192():
        return FileResponse(static_dir / "icon-192.png", media_type="image/png")

    @app.get("/icon-512.png", include_in_schema=False)
    async def icon_512():
        return FileResponse(static_dir / "icon-512.png", media_type="image/png")

    # Serve root index.html
    @app.get("/", include_in_schema=False)
    async def root():
        return HTMLResponse(_index_shell, headers=_NO_CACHE)

    # Mount static assets (CSS, JS, images) - must be after route definitions.
    #
    # Vite emits content-hashed filenames under /assets (e.g. main-abc123.js),
    # which are immutable for the life of the build. Telling browsers and CDNs
    # that with `immutable` + a year-long max-age stops them from re-fetching
    # or revalidating these on every navigation, which is where most of the
    # post-deploy reload latency comes from.
    class ImmutableStaticFiles(StaticFiles):
        async def get_response(self, path: str, scope: Scope) -> Response:
            response = await super().get_response(path, scope)
            if response.status_code == 200:
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return response

    app.mount("/assets", ImmutableStaticFiles(directory=str(static_dir / "assets")), name="assets")

    # Mount translation files for non-English languages (loaded lazily by i18next)
    locales_dir = static_dir / "locales"
    if locales_dir.is_dir():
        app.mount("/locales", StaticFiles(directory=str(locales_dir)), name="locales")

    # Custom 404 handler to serve SPA for non-API routes
    @app.exception_handler(404)
    async def custom_404_handler(request: Request, exc: HTTPException):
        # If it's an API route, return the normal 404
        if request.url.path.startswith("/api/"):
            return await http_exception_handler(request, exc)

        # Serve a genuine root-level static file (offline.html, favicon, etc.)
        # before falling back to the SPA shell. Path-traversal guarded.
        rel = request.url.path.lstrip("/")
        if rel:
            candidate = (static_dir / rel).resolve()
            if candidate.is_file() and static_dir.resolve() in candidate.parents:
                return FileResponse(candidate, headers=_NO_CACHE)

        # Otherwise serve the SPA
        return HTMLResponse(_index_shell, headers=_NO_CACHE)


if __name__ == "__main__":
    import subprocess
    import sys

    # Use same server as production (Granian) for consistency
    cmd = [
        "granian",
        "--interface",
        "asgi",
        "--host",
        settings.host,
        "--port",
        str(settings.port),
        "app.main:app",
    ]

    # Enable auto-reload in debug mode
    if settings.debug:
        cmd.append("--reload")

    sys.exit(subprocess.run(cmd).returncode)
