"""Integration: the dashboard/feed/"my tenders" do not lead to the card of a DELETED profile.

Incident 22.10.2026: the links ``/app/tenders/{id}?profile_id=…`` were built from the deliveries
of a deleted template (``profiles.deleted_at`` set), the card returned 404
"Tender not found". The test runs REAL SQL against a throwaway PostgreSQL.

Fixture (one tenant, one open tender T1 and one tender T2):
  * L1, L2 - live profiles; D - deleted (``deleted_at = now()``);
  * T1 is delivered to all three; the freshest delivery is for D (without the filter it would win);
  * T2 is delivered only to D - it must not appear anywhere;
  * all deliveries ``status='sent'``, the deadline of T1/T2 - in 3 days (burning on the dashboard).

The expectations are literals from the fixture (ids of the live profiles), not through the same SQL.

Requires ``TEST_RLS_DATABASE_URL`` (throwaway PG, NEVER the deploy production).
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.api import repo
from src.api.cabinet import feed_service, tender_ai_service, workflow_service
from src.api.cabinet.routes_profiles import _flow_pulse

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not TEST_URL,
    reason="TEST_RLS_DATABASE_URL не задан — интеграция ссылок на удалённый профиль пропускается",
)


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


@pytest_asyncio.fixture
async def world():
    superuser_url = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)
    sup = create_async_engine(superuser_url, poolclass=NullPool, future=True)
    eng = create_async_engine(TEST_URL, poolclass=NullPool, future=True)
    tid = uuid.uuid4()
    l1, l2, dead = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    t1, t2 = uuid.uuid4(), uuid.uuid4()
    folder = uuid.uuid4()
    now = datetime.now(timezone.utc)
    deadline = now + timedelta(days=3)
    # Insertion order of deliveries (= ascending outbox.id): L1, L2, D. Freshness
    # sent_at: D is the freshest, L1 is the oldest.
    deliveries = [
        (l1, t1, now - timedelta(hours=2)),
        (l2, t1, now - timedelta(hours=1)),
        (dead, t1, now),
        (dead, t2, now),
    ]
    async with sup.begin() as c:
        await c.execute(
            text(
                "INSERT INTO tenants (id, country_code, tier, status) "
                "VALUES (:id, 'RS', 'lite', 'trial')"
            ),
            {"id": tid},
        )
        for pid, name, deleted_at in (
            (l1, "Живой 1", None),
            (l2, "Живой 2", None),
            (dead, "Удалённый", now),
        ):
            await c.execute(
                text(
                    "INSERT INTO profiles (id, tenant_id, country_code, is_active, "
                    "match_all, delivery_channels, ai_analysis_level, name, deleted_at) "
                    "VALUES (:id, :tid, 'RS', true, true, ARRAY['telegram'], 'none', "
                    ":name, :da)"
                ),
                {"id": pid, "tid": tid, "name": name, "da": deleted_at},
            )
        for tender_id in (t1, t2):
            await c.execute(
                text(
                    "INSERT INTO tenders_normalized (id, source_key, source_uid, "
                    "country_code, status, first_seen_at, title_normalized, title, "
                    "deadline_at) VALUES (:id, 'dash-deleted-test', :uid, 'RS', "
                    "'active', now(), 'x', 'Тендер', :dl)"
                ),
                {"id": tender_id, "uid": tender_id.hex, "dl": deadline},
            )
        for profile_id, tender_id, sent_at in deliveries:
            await c.execute(
                text(
                    "INSERT INTO delivery_outbox (profile_id, tender_id, channel, "
                    "status, requires_ai, sent_at) VALUES (:p, :t, 'telegram', 'sent', "
                    "false, :s)"
                ),
                {"p": profile_id, "t": tender_id, "s": sent_at},
            )
        await c.execute(
            text(
                "INSERT INTO tender_folders (id, tenant_id, name) VALUES (:f, :tid, 'Папка')"
            ),
            {"f": folder, "tid": tid},
        )
        await c.execute(
            text(
                "INSERT INTO folder_items (folder_id, tender_id, tenant_id) "
                "VALUES (:f, :t, :tid)"
            ),
            [
                {"f": folder, "t": t1, "tid": tid},
                {"f": folder, "t": t2, "tid": tid},
            ],
        )

    try:
        yield {
            "tid": str(tid),
            "t1": str(t1),
            "t2": str(t2),
            "l1": str(l1),
            "l2": str(l2),
            "dead": str(dead),
            "eng": eng,
        }
    finally:
        async with sup.begin() as c:
            await c.execute(
                text("DELETE FROM folder_items WHERE folder_id = :f"), {"f": folder}
            )
            await c.execute(
                text("DELETE FROM tender_folders WHERE id = :f"), {"f": folder}
            )
            await c.execute(
                text("DELETE FROM delivery_outbox WHERE tender_id = ANY(:t)"),
                {"t": [t1, t2]},
            )
            await c.execute(
                text("DELETE FROM tenders_normalized WHERE id = ANY(:t)"),
                {"t": [t1, t2]},
            )
            await c.execute(
                text("DELETE FROM profiles WHERE tenant_id = :tid"), {"tid": tid}
            )
            await c.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tid})
        await eng.dispose()
        await sup.dispose()


@pytest.fixture
def sessionmaker_(world):
    return async_sessionmaker(world["eng"], class_=AsyncSession, expire_on_commit=False)


@pytest.mark.asyncio
async def test_feed_teaser_lists_only_live_profiles(sessionmaker_, world):
    """Dashboard teaser (/app/feed): T1 - via two live profiles, T2 (only the deleted one) - not."""
    async with sessionmaker_() as db:
        items = await feed_service.get_feed_page(
            db, world["tid"], page=1, page_size=10, actual_only=True
        )
    assert sorted((it.tender_id, it.profile_id) for it in items) == sorted(
        [(world["t1"], world["l1"]), (world["t1"], world["l2"])]
    )


@pytest.mark.asyncio
async def test_feed_count_mirrors_live_profiles(sessionmaker_, world):
    """The archive COUNT - the same predicate: 2 rows (T1 × two live ones), not 3 and not 4."""
    async with sessionmaker_() as db:
        total = await feed_service.count_feed_total(db, world["tid"], actual_only=True)
    assert total == 2


@pytest.mark.asyncio
async def test_hot_deadlines_pick_live_profile_deterministically(sessionmaker_, world):
    """ "Nearest deadlines": T1 once, the profile - live and stable (the last delivery is L2).

    Without the filter the deleted D would win (the freshest delivery); DISTINCT ON without a
    tie-breaker would pick the profile at random - we check two runs in a row.
    """
    picks = []
    for _ in range(2):
        async with sessionmaker_() as db:
            rows = await feed_service.get_hot_deadlines(db, world["tid"], limit=10)
        picks.append([(r.tender_id, r.profile_id) for r in rows])
    assert picks[0] == picks[1] == [(world["t1"], world["l2"])]


@pytest.mark.asyncio
async def test_urgent_count_mirrors_hot_deadlines(sessionmaker_, world):
    """The "Nearest deadlines" tile = the number of list rows: one tender T1."""
    async with sessionmaker_() as db:
        n = await feed_service.count_urgent_deadlines(db, world["tid"], [])
    assert n == 1


@pytest.mark.asyncio
async def test_flow_pulse_counts_live_profiles_only(sessionmaker_, world):
    """The "N received" pulse = feed rows: (T1,L1), (T1,L2) - 2; T2 is not counted for the deleted one."""
    async with sessionmaker_() as db:
        await repo.set_tenant(db, world["tid"])
        n = await _flow_pulse(db, world["tid"])
    assert n == 2


@pytest.mark.asyncio
async def test_my_tenders_resolve_live_profile(sessionmaker_, world):
    """ "My tenders": the profile for the title translation is live (L2), not the deleted D."""
    async with sessionmaker_() as db:
        await repo.set_tenant(db, world["tid"])
        rows = (
            await db.execute(
                workflow_service._FOLDER_TENDERS_SQL, {"tid": world["tid"]}
            )
        ).all()
    by_tender = {r.tender_id: r.profile_id for r in rows}
    assert by_tender == {world["t1"]: world["l2"], world["t2"]: None}


@pytest.mark.asyncio
async def test_card_opens_for_live_profile_from_link(sessionmaker_, world):
    """A link with a live profile_id gives the card (200 from the route ⇔ not None here)."""
    async with sessionmaker_() as db:
        live = await tender_ai_service.get_tender_analyses(
            db, tid=world["tid"], tender_id=world["t1"], profile_id=world["l2"]
        )
    assert live is not None


@pytest.mark.asyncio
async def test_card_404_for_deleted_profile(sessionmaker_, world):
    """The card of a deleted profile - still 404 (neither weaken nor change it)."""
    async with sessionmaker_() as db:
        gone = await tender_ai_service.get_tender_analyses(
            db, tid=world["tid"], tender_id=world["t1"], profile_id=world["dead"]
        )
    assert gone is None
