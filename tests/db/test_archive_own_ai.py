"""A "own" tender = also the tenant's own AI analysis (archive-own-ai, owner 22.10 item 4).

A Free tenant opened a fresh tender, generated an analysis (used up the limit), did not save it. After
4 months the tender goes beyond the window → without this branch the analysis would become unavailable. The shared cache
(``profile_id IS NULL``) is NOT counted as "own": otherwise it would open the archive again (blocker #904).

A real PG under ``tendersrb_app`` (RLS); skipped without TEST_RLS_DATABASE_URL.
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.api.archive_access import archive_locked

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")
SUPERUSER_URL = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)

pytestmark = pytest.mark.skipif(
    not TEST_URL, reason="TEST_RLS_DATABASE_URL не задан — tests/db пропускаются"
)


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


@pytest_asyncio.fixture
async def sm():
    eng = create_async_engine(TEST_URL, poolclass=NullPool, future=True)
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


@pytest_asyncio.fixture
async def world():
    """A Free tenant (lite/active → 4-month window), a profile, a tender 14 months ago (archive)."""
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    tid, other_tid = uuid.uuid4(), uuid.uuid4()
    pid, other_pid = uuid.uuid4(), uuid.uuid4()
    tender = uuid.uuid4()
    try:
        async with sup.begin() as c:
            for t in (tid, other_tid):
                await c.execute(
                    text(
                        "INSERT INTO tenants (id, country_code, tier, status, access_until)"
                        " VALUES (:id, 'RS', 'lite', 'active', now() + interval '30 days')"
                    ),
                    {"id": t},
                )
            for p, t in ((pid, tid), (other_pid, other_tid)):
                await c.execute(
                    text(
                        "INSERT INTO profiles (id, tenant_id, name, is_active) "
                        "VALUES (:i, :t, 'p', true)"
                    ),
                    {"i": p, "t": t},
                )
            await c.execute(
                text(
                    "INSERT INTO tenders_normalized (id, source_key, source_uid, "
                    "country_code, status, first_seen_at, deadline_at, published_at, "
                    "title_normalized) VALUES (:id, 'own-ai', :uid, 'RS', 'active', "
                    "now() - interval '14 months', now() - interval '14 months', "
                    "now() - interval '14 months', 'arhiv')"
                ),
                {"id": tender, "uid": tender.hex},
            )
        yield {
            "tid": str(tid),
            "other_tid": str(other_tid),
            "pid": pid,
            "other_pid": other_pid,
            "tender": str(tender),
            "sup": sup,
        }
    finally:
        async with sup.begin() as c:
            await c.execute(
                text("DELETE FROM tender_ai_analyses WHERE tender_id = :d"),
                {"d": tender},
            )
            await c.execute(
                text("DELETE FROM tender_user_status WHERE tender_id = :d"),
                {"d": tender},
            )
            await c.execute(
                text("DELETE FROM tenders_normalized WHERE id = :d"), {"d": tender}
            )
            await c.execute(
                text("DELETE FROM profiles WHERE id IN (:p, :o)"),
                {"p": pid, "o": other_pid},
            )
            await c.execute(
                text("DELETE FROM tenants WHERE id IN (:t, :o)"),
                {"t": tid, "o": other_tid},
            )
        await sup.dispose()


async def _add_analysis(world, profile_id, level="bid") -> None:
    """Analysis of the tender as the superuser (fixture): a profile or the shared cache (NULL)."""
    async with world["sup"].begin() as c:
        await c.execute(
            text(
                "INSERT INTO tender_ai_analyses (tender_id, profile_id, level, model, "
                "output) VALUES (:d, :p, :l, 'test', CAST('{}' AS jsonb))"
            ),
            {"d": world["tender"], "p": profile_id, "l": level},
        )


@pytest.mark.asyncio
async def test_archived_tender_without_own_analysis_is_locked(sm, world):
    """(a) Free, archived tender, no own analysis → closed."""
    async with sm() as db:
        assert await archive_locked(db, {"tid": world["tid"]}, world["tender"]) is True


@pytest.mark.asyncio
async def test_own_analysis_keeps_archived_tender_open(sm, world):
    """(b) Own analysis (the tenant's profile_id) → the tender is open, not closed."""
    await _add_analysis(world, world["pid"], level="bid")
    async with sm() as db:
        assert await archive_locked(db, {"tid": world["tid"]}, world["tender"]) is False


@pytest.mark.asyncio
async def test_shared_cache_null_profile_does_not_open_archive(sm, world):
    """(c) Only the shared cache (profile_id IS NULL, level deep) → closed (blocker #904)."""
    await _add_analysis(world, None, level="deep")
    async with sm() as db:
        assert await archive_locked(db, {"tid": world["tid"]}, world["tender"]) is True


@pytest.mark.asyncio
async def test_other_tenant_analysis_does_not_open_archive(sm, world):
    """(d) The analysis of a FOREIGN tenant's profile does not open the tender (tenant contour)."""
    await _add_analysis(world, world["other_pid"], level="bid")
    async with sm() as db:
        assert await archive_locked(db, {"tid": world["tid"]}, world["tender"]) is True
