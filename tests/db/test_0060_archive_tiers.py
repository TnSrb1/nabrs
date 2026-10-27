"""The tender archive by plan (migration 0060, owner 22.10): SQL of the windows, index, add-on, "own".

A real PG under ``tendersrb_app``; skipped without TEST_RLS_DATABASE_URL (the gate raises a
throwaway PG itself). Tenders are dated from the DB ``now()`` - the Python clock does not take part.
"""

from __future__ import annotations

import os
import uuid
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.api import repo
from src.api.admin import admin_service as admin_svc
from src.api.archive_access import archive_locked, viewer_archive_months
from src.api.public.portal_filters import PortalFilters

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")
SUPERUSER_URL = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)

pytestmark = pytest.mark.skipif(
    not TEST_URL, reason="TEST_RLS_DATABASE_URL не задан — tests/db пропускаются"
)

# Age = (deadline_at, published_at, first_seen_at) in "months ago"; None = NULL;
# "now" = first_seen_at equal to the DB now() (fresh).
# A,B,C - with a deadline; D,E - without a deadline, with a publication; F - all three dates NULL;
# G - deadline in the future; H - one-off import: no deadline and no publication, first_seen 5 months ago.
_AGES = {
    "A": (2, None, "now"),
    "B": (6, None, "now"),
    "C": (14, None, "now"),
    "D": (None, 3, "now"),
    "E": (None, 20, "now"),
    "F": (None, None, None),
    "G": ("future", None, "now"),
    "H": (None, None, 5),
}
# The expectations are literals from the condition (4 months: A,D,G visible; 12 months: A,B,D,G,H; all: all 8).
_VISIBLE = {4: {"A", "D", "G"}, 12: {"A", "B", "D", "G", "H"}, None: set("ABCDEFGH")}
_HIDDEN = {4: {"B", "C", "E", "F", "H"}, 12: {"C", "E", "F"}, None: set()}


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


@pytest_asyncio.fixture
async def sm():
    eng = create_async_engine(TEST_URL, poolclass=NullPool, future=True)
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


@pytest_asyncio.fixture
async def seeded():
    """Eight tenders of one source; returns (source_key, {letter: id})."""
    key = f"arch-{uuid.uuid4().hex[:8]}"
    ids = {name: uuid.uuid4() for name in _AGES}
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        async with sup.begin() as c:
            for name, (dl, pub, fs) in _AGES.items():
                dl_sql = (
                    "now() + interval '10 days'"
                    if dl == "future"
                    else "NULL" if dl is None else f"now() - interval '{dl} months'"
                )
                pub_sql = "NULL" if pub is None else f"now() - interval '{pub} months'"
                fs_sql = (
                    "NULL"
                    if fs is None
                    else "now()" if fs == "now" else f"now() - interval '{fs} months'"
                )
                await c.execute(
                    text(
                        "INSERT INTO tenders_normalized (id, source_key, source_uid, "
                        "country_code, status, first_seen_at, deadline_at, published_at,"
                        " title_normalized) VALUES (:id, :k, :uid, 'RS', 'active', "
                        f"{fs_sql}, {dl_sql}, {pub_sql}, 'arhiv')"
                    ),
                    {"id": ids[name], "k": key, "uid": ids[name].hex},
                )
        yield key, ids
        async with sup.begin() as c:
            await c.execute(
                text("DELETE FROM tenders_normalized WHERE source_key = :k"),
                {"k": key},
            )
    finally:
        await sup.dispose()


def _filters(key: str, *, actual: bool = False) -> PortalFilters:
    return PortalFilters(source=key, actual=actual)


async def _list_ids(sm, key, months):
    async with sm() as db:
        rows = await repo.search_portal_tenders(
            db, _filters(key), offset=0, limit=50, archive_months=months
        )
        return {str(r.id) for r in rows}


@pytest.mark.asyncio
@pytest.mark.parametrize("months", [4, 12, None])
async def test_portal_list_and_count_respect_window(sm, seeded, months):
    key, ids = seeded
    want = {str(ids[n]) for n in _VISIBLE[months]}
    assert await _list_ids(sm, key, months) == want
    async with sm() as db:
        assert await repo.count_portal_tenders(
            db, _filters(key), archive_months=months
        ) == len(want)
        # "N more in the archive" = exactly those hidden by the window
        assert await repo.count_portal_tenders(
            db, _filters(key), archive_months=months, only_archived=True
        ) == len(_HIDDEN[months])


@pytest.mark.asyncio
async def test_actual_only_list_is_not_filtered_and_has_no_hint(sm, seeded):
    key, ids = seeded
    async with sm() as db:
        f = _filters(key, actual=True)
        rows = await repo.search_portal_tenders(
            db, f, offset=0, limit=50, archive_months=4
        )
        assert {str(r.id) for r in rows} == {str(ids["G"])}
        assert (
            await repo.count_portal_tenders(db, f, archive_months=4, only_archived=True)
            == 0
        )


@pytest.mark.asyncio
async def test_number_lookup_ignores_window(sm, seeded):
    """Search by number also finds an archived tender: the card itself will show the teaser."""
    key, ids = seeded
    f = PortalFilters(source=key, number=ids["C"].hex, actual=True)
    async with sm() as db:
        assert await repo.tender_ids_by_source_uid(db, f) == [str(ids["C"])]


@pytest.mark.asyncio
async def test_sql_matches_python_mirror(sm, seeded):
    """The SQL predicate and is_archived give one verdict on each row."""
    from src.domain.archive import is_archived, sql_is_archived

    key, ids = seeded
    async with sm() as db:
        now = (await db.execute(text("SELECT now()"))).scalar_one()
        rows = (
            await db.execute(
                text(
                    "SELECT id, deadline_at, published_at, first_seen_at "
                    "FROM tenders_normalized WHERE source_key = :k"
                ),
                {"k": key},
            )
        ).all()
        for months in (4, 12):
            archived_sql = {
                str(r.id)
                for r in (
                    await db.execute(
                        text(
                            "SELECT id FROM tenders_normalized WHERE source_key = :k"
                            f" AND {sql_is_archived(months)}"
                        ),
                        {"k": key},
                    )
                ).all()
            }
            archived_py = {
                str(r.id)
                for r in rows
                if is_archived(
                    r.deadline_at, r.published_at, r.first_seen_at, now, months
                )
            }
            assert archived_sql == archived_py


@pytest.mark.asyncio
async def test_closed_lists_respect_window(sm, seeded):
    key, ids = seeded
    # The seed has no CPV classifications → we check the region version via regions.
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        async with sup.begin() as c:
            await c.execute(
                text(
                    "UPDATE tenders_normalized SET regions = ARRAY['RS-ZZ'] "
                    "WHERE source_key = :k"
                ),
                {"k": key},
            )
    finally:
        await sup.dispose()
    async with sm() as db:
        got4 = {
            str(r.id)
            for r in await repo.list_closed_tenders_by_region(
                db, "RS-ZZ", 50, archive_months=4
            )
        }
        got_all = {
            str(r.id) for r in await repo.list_closed_tenders_by_region(db, "RS-ZZ", 50)
        }
    # closed = deadline in the past: A,B,C. 4 months → only A (D/E without a deadline are not among the closed ones)
    assert got4 == {str(ids["A"])}
    assert got_all == {str(ids[n]) for n in "ABC"}


@pytest.mark.asyncio
async def test_index_is_usable_for_archive_predicate(seeded):
    """The age expression in the predicate matches the ix_tn_age index (EXPLAIN)."""
    from src.domain.archive import sql_not_archived

    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        async with sup.begin() as c:
            await c.execute(text("SET LOCAL enable_seqscan = off"))
            plan = "\n".join(
                r[0]
                for r in await c.execute(
                    text(
                        "EXPLAIN SELECT id FROM tenders_normalized WHERE "
                        + sql_not_archived(4)
                    )
                )
            )
    finally:
        await sup.dispose()
    assert "ix_tn_age" in plan, plan


# --- add-on: column, admin functions, viewer window ------------------- #


@pytest_asyncio.fixture
async def tenant():
    tid = uuid.uuid4()
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        async with sup.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO tenants (id, country_code, tier, status, access_until)"
                    " VALUES (:id, 'RS', 'lite', 'active', now() + interval '30 days')"
                ),
                {"id": tid},
            )
        yield tid
        async with sup.begin() as c:
            await c.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tid})
    finally:
        await sup.dispose()


async def _set_tier(tid, tier, status="active"):
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        async with sup.begin() as c:
            await c.execute(
                text("UPDATE tenants SET tier = :t, status = :s WHERE id = :id"),
                {"t": tier, "s": status, "id": tid},
            )
    finally:
        await sup.dispose()


@pytest.mark.asyncio
async def test_addon_defaults_false_and_admin_toggle(sm, tenant):
    async with sm() as db:
        assert await admin_svc.get_archive_addon(db, tenant) is False
        assert (
            await admin_svc.set_archive_addon(
                db, admin_uid="t", tenant_id=tenant, on=True
            )
            is True
        )
    async with sm() as db:
        assert await admin_svc.get_archive_addon(db, tenant) is True
        await admin_svc.set_archive_addon(db, admin_uid="t", tenant_id=tenant, on=False)
    async with sm() as db:
        assert await admin_svc.get_archive_addon(db, tenant) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tier, status, expected",
    [
        ("lite", "active", 4),
        ("pro", "active", 12),
        ("lite", "trial", 12),
        ("business", "active", None),
        ("enterprise", "active", None),
    ],
)
async def test_viewer_window_by_tenant_row(sm, tenant, tier, status, expected):
    await _set_tier(tenant, tier, status)
    async with sm() as db:
        assert await viewer_archive_months(db, {"tid": str(tenant)}) == expected


@pytest.mark.asyncio
async def test_viewer_window_with_addon_is_unlimited(sm, tenant):
    async with sm() as db:
        await admin_svc.set_archive_addon(db, admin_uid="t", tenant_id=tenant, on=True)
    async with sm() as db:
        assert await viewer_archive_months(db, {"tid": str(tenant)}) is None


@pytest.mark.asyncio
async def test_viewer_anonymous_gets_free_window(sm):
    async with sm() as db:
        assert await viewer_archive_months(db, None) == 4


@pytest.mark.asyncio
async def test_saved_or_delivered_tender_is_never_locked(sm, seeded, tenant):
    """An archived tender is locked for the tenant until they save/receive it."""
    key, ids = seeded
    session = {"tid": str(tenant)}
    c_id = str(ids["C"])  # 14 months - beyond the window of Free and Pro
    async with sm() as db:
        assert await archive_locked(db, session, c_id) is True
        assert await archive_locked(db, session, str(ids["A"])) is False  # fresh

    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        # 1) funnel status
        async with sup.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO tender_user_status (tenant_id, tender_id, status) "
                    "VALUES (:t, :d, 'active')"
                ),
                {"t": tenant, "d": ids["C"]},
            )
        async with sm() as db:
            assert await archive_locked(db, session, c_id) is False
        async with sup.begin() as c:
            await c.execute(
                text("DELETE FROM tender_user_status WHERE tenant_id = :t"),
                {"t": tenant},
            )
        async with sm() as db:
            assert await archive_locked(db, session, c_id) is True
        # 2) delivery to the tenant's profile
        pid = uuid.uuid4()
        async with sup.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO profiles (id, tenant_id, name, is_active) "
                    "VALUES (:i, :t, 'p', true)"
                ),
                {"i": pid, "t": tenant},
            )
            await c.execute(
                text(
                    "INSERT INTO delivery_outbox (profile_id, tender_id, channel, "
                    "status, sent_at) VALUES (:p, :d, 'email', 'sent', now())"
                ),
                {"p": pid, "d": ids["C"]},
            )
        async with sm() as db:
            assert await archive_locked(db, session, c_id) is False
            # a foreign archived tender (E) is still locked
            assert await archive_locked(db, session, str(ids["E"])) is True
        async with sup.begin() as c:
            await c.execute(
                text("DELETE FROM delivery_outbox WHERE profile_id = :p"), {"p": pid}
            )
            await c.execute(text("DELETE FROM profiles WHERE id = :p"), {"p": pid})
    finally:
        await sup.dispose()


@pytest.mark.asyncio
async def test_frozen_tenant_keeps_own_tier_window(sm, tenant):
    """A freeze (access_until yesterday) does not lower the window to Free (owner 23.10)."""
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        for tier, addon, expected in [
            ("pro", False, 12),
            ("lite", False, 4),
            ("business", False, None),
            ("pro", True, None),
        ]:
            async with sup.begin() as c:
                await c.execute(
                    text(
                        "UPDATE tenants SET tier = :t, status = 'active', "
                        "access_until = now() - interval '1 day', archive_addon = :a "
                        "WHERE id = :id"
                    ),
                    {"t": tier, "a": addon, "id": tenant},
                )
            async with sm() as db:
                got = await viewer_archive_months(db, {"tid": str(tenant)})
                assert got == expected, (tier, addon)
    finally:
        await sup.dispose()


@pytest.mark.asyncio
async def test_no_date_import_row_visible_to_pro_hidden_from_free(sm, seeded, tenant):
    """H: no deadline and no publication, first_seen 5 months → Pro sees it, Free does not (owner 23.10)."""
    key, ids = seeded
    async with sm() as db:
        assert await archive_locked(db, {"tid": str(tenant)}, str(ids["H"])) is True
    await _set_tier(tenant, "pro")
    async with sm() as db:
        assert await archive_locked(db, {"tid": str(tenant)}, str(ids["H"])) is False


@pytest.mark.asyncio
async def test_business_tenant_never_locked(sm, seeded, tenant):
    key, ids = seeded
    await _set_tier(tenant, "business")
    async with sm() as db:
        assert await archive_locked(db, {"tid": str(tenant)}, str(ids["F"])) is False
