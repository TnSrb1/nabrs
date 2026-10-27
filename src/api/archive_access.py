"""Archive window for the viewer of the public site and cabinet (src/domain/archive.py).

Details are in the comment below.

Anonymous → Free window. Logged in → window by the status/plan/freeze/add-on of their
tenant; to read the ``tenants`` row, ``app.current_tenant_id`` is set (RLS).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text

from src.db.session import set_current_tenant
from src.domain.archive import (
    anonymous_window_months,
    archive_window_months,
    is_archived,
)

_TENANT_ARCHIVE_SQL = text("""
    SELECT tier, status, access_until, archive_addon
    FROM tenants
    WHERE id = CAST(:tid AS uuid)
""")


async def viewer_archive_months(db, session: dict | None) -> int | None:
    """Viewer's archive window in months; ``None`` - the whole archive."""
    if session is None:
        return anonymous_window_months()
    tid = str(session["tid"])
    await set_current_tenant(db, tid)
    row = (await db.execute(_TENANT_ARCHIVE_SQL, {"tid": tid})).first()
    if row is None:
        return anonymous_window_months()
    return archive_window_months(
        row.status,
        row.tier,
        row.access_until,
        bool(row.archive_addon),
        datetime.now(timezone.utc),
    )


_OWN_TENDER_SQL = text("""
    SELECT (
        EXISTS (
            SELECT 1 FROM tender_user_status s
             WHERE s.tenant_id = CAST(:tid AS uuid)
               AND s.tender_id = CAST(:tender AS uuid)
        )
        OR EXISTS (
            SELECT 1 FROM folder_items fi
             WHERE fi.tenant_id = CAST(:tid AS uuid)
               AND fi.tender_id = CAST(:tender AS uuid)
        )
        OR EXISTS (
            SELECT 1 FROM delivery_outbox o
              JOIN profiles p ON p.id = o.profile_id
             WHERE p.tenant_id = CAST(:tid AS uuid)
               AND o.tender_id = CAST(:tender AS uuid)
        )
        -- Свой AI-разбор: только уровни с profile_id тенанта. profile_id IS NULL
        -- (общий кеш deep, tender-wide) сюда НЕ входит — иначе он открыл бы архив всем.
        OR EXISTS (
            SELECT 1 FROM tender_ai_analyses a
              JOIN profiles p ON p.id = a.profile_id
             WHERE p.tenant_id = CAST(:tid AS uuid)
               AND a.tender_id = CAST(:tender AS uuid)
        )
    ) AS own
""")


async def tender_always_open(db, tid: str, tender_id: str) -> bool:
    """Tender saved (status/folder), delivered or analysed by the tenant itself → always open.

    An exception to the archive window (owner 22.10, item 4 of the brief): a subscriber does not lose what
    is already in their "My tenders" and feed.
    """
    await set_current_tenant(db, str(tid))
    row = await db.execute(_OWN_TENDER_SQL, {"tid": str(tid), "tender": str(tender_id)})
    return bool(row.scalar())


_TENDER_AGE_SQL = text("""
    SELECT deadline_at, published_at, first_seen_at FROM tenders_normalized
    WHERE id = CAST(:tender AS uuid)
""")


async def archive_locked(db, session: dict, tender_id: str) -> bool:
    """A tender outside the tenant's archive window and NOT theirs (not saved/not delivered) → closed.

    One verdict for all cabinet pages where a tender card is opened (detail, description, export,
    AI generation). No tender → ``False``: the 404 is returned by the caller in its own way.
    """
    tid = str(session["tid"])
    months = await viewer_archive_months(db, session)
    if months is None:
        return False
    row = (await db.execute(_TENDER_AGE_SQL, {"tender": str(tender_id)})).first()
    if row is None:
        return False
    if not is_archived(
        row.deadline_at,
        row.published_at,
        row.first_seen_at,
        datetime.now(timezone.utc),
        months,
    ):
        return False
    return not await tender_always_open(db, tid, tender_id)
