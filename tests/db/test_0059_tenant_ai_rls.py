"""RLS regression of migration 0059 (tenants.ai_stepwise / ai_max_files) under tendersrb_app.

* the new columns of existing and new tenants = NULL (production behaviour does not change);
* CHECK rejects garbage (a mode outside off|auto|on, files outside 1..30);
* a tenant under its own GUC reads ITS values and does not see others';
* the admin writes/reads cross-tenant only through SECURITY DEFINER
  ``app_admin_set_tenant_ai`` / ``app_admin_tenant_ai`` (the GUC is another tenant then);
* ``load_tenant_ai`` (the analysis path) under the app role returns its own tenant's settings.

Skipped without TEST_RLS_DATABASE_URL (the gate starts a throwaway PG itself).
"""

from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.ai.stepwise import load_tenant_ai
from src.api.admin import admin_service as admin_svc

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")
SUPERUSER_URL = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)

pytestmark = pytest.mark.skipif(
    not TEST_URL,
    reason="TEST_RLS_DATABASE_URL не задан — RLS-интеграция пропускается",
)


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


@pytest_asyncio.fixture
async def sessionmaker_():
    eng = create_async_engine(TEST_URL, poolclass=NullPool, future=True)
    yield async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    await eng.dispose()


@pytest_asyncio.fixture
async def tenants():
    tid_a, tid_b = uuid.uuid4(), uuid.uuid4()
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        async with sup.begin() as conn:
            for tid in (tid_a, tid_b):
                await conn.execute(
                    text(
                        "INSERT INTO tenants (id, country_code, tier, status) "
                        "VALUES (:id, 'RS', 'lite', 'trial')"
                    ),
                    {"id": tid},
                )
    finally:
        await sup.dispose()
    yield tid_a, tid_b
    sup2 = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        async with sup2.begin() as conn:
            await conn.execute(
                text("DELETE FROM tenants WHERE id IN (:a, :b)"),
                {"a": tid_a, "b": tid_b},
            )
    finally:
        await sup2.dispose()


async def _guc(session, tid):
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": str(tid)},
    )


@pytest.mark.asyncio
async def test_new_columns_default_to_null(tenants):
    tid_a, _ = tenants
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        async with sup.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT ai_stepwise, ai_max_files FROM tenants WHERE id = :t"),
                    {"t": tid_a},
                )
            ).one()
    finally:
        await sup.dispose()
    assert row == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "col,val",
    [("ai_stepwise", "turbo"), ("ai_max_files", 0), ("ai_max_files", 31)],
)
async def test_check_rejects_garbage(tenants, col, val):
    tid_a, _ = tenants
    sup = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
    try:
        with pytest.raises(DBAPIError):
            async with sup.begin() as conn:
                await conn.execute(
                    text(f"UPDATE tenants SET {col} = :v WHERE id = :t"),
                    {"v": val, "t": tid_a},
                )
    finally:
        await sup.dispose()


@pytest.mark.asyncio
async def test_admin_set_and_read_cross_tenant_under_app_role(sessionmaker_, tenants):
    tid_a, tid_b = tenants
    async with sessionmaker_() as session:
        await _guc(session, tid_a)  # GUC = A, edit B and A through DEFINER
        changed = await admin_svc.set_tenant_ai(
            session, admin_uid="t", tenant_ids=[tid_a, tid_b], mode="auto", max_files=7
        )
        assert changed == 2
        got = await admin_svc.get_tenant_ai(session, [tid_a, tid_b])
    assert got[str(tid_a)] == admin_svc.TenantAiRow("auto", 7)
    assert got[str(tid_b)] == admin_svc.TenantAiRow("auto", 7)


@pytest.mark.asyncio
async def test_admin_keep_leaves_other_column_and_none_resets(sessionmaker_, tenants):
    tid_a, tid_b = tenants
    async with sessionmaker_() as session:
        await _guc(session, tid_a)
        await admin_svc.set_tenant_ai(
            session, admin_uid="t", tenant_ids=[tid_a], mode="on", max_files=3
        )
        await admin_svc.set_tenant_ai(
            session, admin_uid="t", tenant_ids=[tid_a], mode=None
        )  # mode → NULL, files KEEP
        got = await admin_svc.get_tenant_ai(session, [tid_a, tid_b])
    assert got[str(tid_a)] == admin_svc.TenantAiRow(None, 3)
    assert got[str(tid_b)] == admin_svc.TenantAiRow(
        None, None
    )  # the other one was not touched


@pytest.mark.asyncio
async def test_tenant_reads_only_own_values_under_guc(sessionmaker_, tenants):
    tid_a, tid_b = tenants
    async with sessionmaker_() as session:
        await _guc(session, tid_a)
        await admin_svc.set_tenant_ai(
            session, admin_uid="t", tenant_ids=[tid_a], mode="on", max_files=2
        )
        await admin_svc.set_tenant_ai(
            session, admin_uid="t", tenant_ids=[tid_b], mode="off", max_files=9
        )
    async with sessionmaker_() as session:
        await _guc(session, tid_a)
        mine = await load_tenant_ai(session, tid_a)
        foreign = await load_tenant_ai(session, tid_b)  # RLS: B's row is not visible
        direct = (
            await session.execute(text("SELECT count(*) FROM tenants"))
        ).scalar_one()
    assert (mine.stepwise, mine.max_files) == ("on", 2)
    assert (foreign.stepwise, foreign.max_files) == (None, None)
    assert direct == 1
