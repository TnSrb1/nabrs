"""Symptom of the blocker: an example with a pending delivery_outbox row and WITHOUT a deadline.

The former ``docs/reports/probe_completeness_pending.py`` (a writing probe on the DB - moved
into the tests, so that it runs only on a throwaway PG). The old code wrote "public list:
visible 1 of 1", although on /tenderi by default (deadline > now()) a tender without a deadline is not visible.

The expectation is a literal: by default visible 0 of 1; with the "all dates" filter - 1 of 1.
Requires ``TEST_RLS_DATABASE_URL`` (throwaway PG, NEVER the deploy production).
"""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from src.workers.flow_observability import (
    CompletenessCounts,
    build_completeness_alerts,
    load_completeness_facts,
)

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")
SUPER_URL = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)

pytestmark = pytest.mark.skipif(
    not TEST_URL,
    reason="TEST_RLS_DATABASE_URL не задан — проба симптома блокера пропускается",
)


@pytest.mark.asyncio
async def test_pending_without_deadline_symptom() -> None:
    eng = create_async_engine(SUPER_URL, poolclass=NullPool)
    tid, uid, pid, tnd = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    key = f"probe-{uuid.uuid4().hex[:6]}"
    suid = f"probe-uid-{uuid.uuid4().hex[:6]}"
    async with eng.begin() as c:
        await c.execute(
            text(
                "INSERT INTO tenants (id, country_code, tier, status) VALUES (:id,'RS','lite','trial')"
            ),
            {"id": tid},
        )
        await c.execute(
            text(
                "INSERT INTO users (id, tenant_id, locale, role) VALUES (:id,:t,'ru','admin')"
            ),
            {"id": uid, "t": tid},
        )
        await c.execute(
            text(
                "INSERT INTO profiles (id, tenant_id, country_code, is_active, match_all, delivery_channels, ai_analysis_level) VALUES (:id,:t,'RS',true,true,ARRAY['telegram'],'none')"
            ),
            {"id": pid, "t": tid},
        )
        await c.execute(
            text(
                "INSERT INTO tenders_normalized (id, source_key, source_uid, country_code, status, first_seen_at, deadline_at, title_normalized) VALUES (:id,:k,:u,'RS','active',now(),NULL,'probe')"
            ),
            {"id": tnd, "k": key, "u": suid},
        )
        await c.execute(
            text(
                "INSERT INTO delivery_outbox (profile_id, tender_id, channel, status, requires_ai) VALUES (:p,:t,'telegram','pending',false)"
            ),
            {"p": pid, "t": tnd},
        )
    try:
        counts = CompletenessCounts(
            total=10, no_deadline=5, samples={"deadline": [(suid, "Probe")]}
        )
        async with AsyncSession(eng) as s:
            facts = await load_completeness_facts(s, key, counts)
        body = build_completeness_alerts(key, counts, facts=facts, source_name="Probe")[
            0
        ]
        assert (
            "Публичный список (Сербия): по умолчанию видно 0 из 1; с фильтром „все даты“ — 1 из 1."
            in body
        )
        assert "Лента кабинета: видно 1 из 1." in body
        assert "Уведомление: за 24 ч не ушло ни по одному примеру." in body
    finally:
        async with eng.begin() as c:
            await c.execute(
                text("DELETE FROM delivery_outbox WHERE profile_id=:p"), {"p": pid}
            )
            await c.execute(text("DELETE FROM profiles WHERE id=:p"), {"p": pid})
            await c.execute(
                text("DELETE FROM tenders_normalized WHERE id=:t"), {"t": tnd}
            )
            await c.execute(text("DELETE FROM users WHERE id=:u"), {"u": uid})
            await c.execute(text("DELETE FROM tenants WHERE id=:t"), {"t": tid})
        await eng.dispose()
