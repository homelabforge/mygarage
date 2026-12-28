"""The audit log line can't be forged by a value that came from a request."""

import logging

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_log import AuditLog
from app.services.audit_logger import AuditLogger

_FORGED = "7\n2026-12-28 04:00:00 - app.services.auth - INFO - Audit log: user_login by admin"


@pytest.mark.integration
async def test_a_newline_in_the_resource_id_stays_on_one_log_line(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """A resource id carrying a newline is escaped in the log, and the row keeps it as given."""
    caplog.set_level(logging.INFO, logger="app.services.audit_logger")
    entry = await AuditLogger.log_event(
        db_session, action="test_audit_sanitize", resource_type="user", resource_id=_FORGED
    )
    try:
        lines = [r.getMessage() for r in caplog.records if "test_audit_sanitize" in r.getMessage()]
        assert lines == [
            "Audit log: test_audit_sanitize by system (success=True, resource=user:"
            "7\\n2026-12-28 04:00:00 - app.services.auth - INFO - Audit log: user_login by admin)"
        ]
        assert entry.resource_id == _FORGED
    finally:
        await db_session.execute(delete(AuditLog).where(AuditLog.id == entry.id))
        await db_session.commit()
