"""Integration: facts of the completeness alert by example - separately, against a real PG.

Axis (a) "in the public list" - the predicate ``_portal_where(PortalFilters())`` (as /tenderi
by default: ``actual=True`` adds ``deadline_at > now()``, a NULL deadline drops out).
The second figure - ``_portal_where(PortalFilters(actual=False))`` ("with the filter 'all dates'").
Axis (b) "in the cabinet feed" - a ``delivery_outbox`` row in a status from
``FEED_VISIBLE_STATUSES`` (as for the cabinet feed; ``failed``/``ai_rejected`` do not get into the feed).
Axis (c) "the notification went out" - ``status='sent'`` within 24 h.

Scenarios (a cluster of tenders of one source, one per scenario; all of them except
``future`` have ``deadline_at IS NULL`` - this is the "no deadline" selection):
- ``pending``  - RS, deadline NULL, outbox row ``pending`` → by default 0, "all dates" 1;
                 feed yes, sent no;
- ``foreign``  - BA, deadline NULL, outbox row ``sent``    → by default 0, "all dates" 0;
                 feed yes, sent yes;
- ``none``     - RS, deadline NULL, no outbox rows         → by default 0, "all dates" 1;
                 feed no, sent no;
- ``failed``   - RS, deadline NULL, outbox row ``failed``  → feed NO, sent no;
- ``stale``    - RS, deadline NULL, outbox row ``sent`` 30 h ago → feed yes, sent NO (24 h window);
- ``future``   - RS, deadline NOW+10d, outbox row ``pending`` → by default 1, "all dates" 1.

The expectations are literals from the scenarios above, not through ``build_completeness_alerts`` of the same module.

Requires ``TEST_RLS_DATABASE_URL`` (throwaway PG, NEVER the deploy production).
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from src.api.public.portal_filters import PortalFilters
from src.api.repo import search_portal_tenders
from src.workers.flow_observability import (
    CompletenessCounts,
    build_completeness_alerts,
    load_completeness_facts,
)

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")
SUPER_URL = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)

pytestmark = pytest.mark.skipif(
    not TEST_URL,
    reason="TEST_RLS_DATABASE_URL не задан — SQL фактов алерта полноты пропускается",
)

NOW = datetime.now(timezone.utc)

# name -> (country_code, delivery_outbox row statuses)
SPEC = {
    "pending": ("RS", ["pending"]),
    "foreign": ("BA", ["sent"]),
    "none": ("RS", []),
    "failed": ("RS", ["failed"]),
    "stale": ("RS", ["sent_old"]),
    "future": ("RS", ["pending"]),
}
# The deadline is NULL for all scenarios (the "no deadline" selection), except ``future`` - a future deadline.
NO_DEADLINE = {name for name in SPEC if name != "future"}


@pytest_asyncio.fixture
async def world():
    eng = create_async_engine(SUPER_URL, poolclass=NullPool, future=True)
    tid, uid, pid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    sfx = uuid.uuid4().hex[:6]
    key = f"cf-{sfx}"
    ids = {name: uuid.uuid4() for name in SPEC}
    uids = {name: f"cf-{name}-{sfx}" for name in SPEC}
    async with eng.begin() as c:
        await c.execute(
            text(
                "INSERT INTO tenants (id, country_code, tier, status) "
                "VALUES (:id, 'RS', 'lite', 'trial')"
            ),
            {"id": tid},
        )
        await c.execute(
            text(
                "INSERT INTO users (id, tenant_id, locale, role) "
                "VALUES (:id, :tid, 'ru', 'admin')"
            ),
            {"id": uid, "tid": tid},
        )
        await c.execute(
            text(
                "INSERT INTO profiles (id, tenant_id, country_code, is_active, "
                "match_all, delivery_channels, ai_analysis_level) VALUES "
                "(:id, :tid, 'RS', true, true, ARRAY['telegram'], 'none')"
            ),
            {"id": pid, "tid": tid},
        )
        for name, (country, _) in SPEC.items():
            await c.execute(
                text(
                    "INSERT INTO tenders_normalized (id, source_key, source_uid, "
                    "country_code, status, first_seen_at, deadline_at, "
                    "title_normalized) VALUES (:id, :k, :uid, :cc, 'active', now(), "
                    ":dl, 'nabavka')"
                ),
                {
                    "id": ids[name],
                    "k": key,
                    "uid": uids[name],
                    "cc": country,
                    "dl": None if name in NO_DEADLINE else NOW + timedelta(days=10),
                },
            )
            for status in SPEC[name][1]:
                # sent_old - sent 30 h ago: status sent, outside the 24 h window.
                stored = "sent" if status.startswith("sent") else status
                sent_at = {
                    "sent": NOW,
                    "sent_old": NOW - timedelta(hours=30),
                }.get(status)
                await c.execute(
                    text(
                        "INSERT INTO delivery_outbox (profile_id, tender_id, channel, "
                        "status, requires_ai, sent_at) VALUES (:p, :t, 'telegram', "
                        ":s, false, :sa)"
                    ),
                    {"p": pid, "t": ids[name], "s": stored, "sa": sent_at},
                )

    class W:
        engine = eng
        source_key = key
        examples = uids

    w = W()
    try:
        yield w
    finally:
        async with eng.begin() as c:
            await c.execute(
                text("DELETE FROM delivery_outbox WHERE profile_id = :p"), {"p": pid}
            )
            await c.execute(text("DELETE FROM profiles WHERE id = :p"), {"p": pid})
            await c.execute(
                text("DELETE FROM tenders_normalized WHERE id = ANY(:t)"),
                {"t": list(ids.values())},
            )
            await c.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
            await c.execute(text("DELETE FROM tenants WHERE id = :t"), {"t": tid})
        await eng.dispose()


async def _facts(w, names: list[str]):
    """Facts for the sample of examples ``names`` (one completeness alert per scenario)."""
    counts = CompletenessCounts(
        total=10,
        no_deadline=5,
        samples={"deadline": [(w.examples[n], f"Тендер {n}") for n in names]},
    )
    async with AsyncSession(w.engine) as session:
        facts = await load_completeness_facts(session, w.source_key, counts)
    body = build_completeness_alerts(
        w.source_key, counts, facts=facts, source_name="Тест"
    )[0]
    return facts, body


@pytest.mark.asyncio
async def test_pending_row_is_in_feed_but_not_sent(world) -> None:
    facts, body = await _facts(world, ["pending"])
    uid = world.examples["pending"]
    # Deadline NULL: by default it is not visible in the public list, with "all dates" it is visible.
    assert facts.public_by_uid[uid] is False
    assert facts.public_all_by_uid[uid] is True
    assert facts.outbox_by_uid[uid] == 1
    assert facts.feed_by_uid[uid] == 1
    assert facts.sent_by_uid.get(uid, 0) == 0
    assert (
        "Публичный список (Сербия): по умолчанию видно 0 из 1; с фильтром „все даты“ — 1 из 1."
        in body
    )
    assert "Лента кабинета: видно 1 из 1." in body
    assert "Уведомление: за 24 ч не ушло ни по одному примеру." in body
    assert "клиент их пока не видит" not in body


@pytest.mark.asyncio
async def test_future_deadline_is_public_by_default(world) -> None:
    facts, body = await _facts(world, ["future"])
    uid = world.examples["future"]
    assert facts.public_by_uid[uid] is True
    assert facts.public_all_by_uid[uid] is True
    assert (
        "Публичный список (Сербия): по умолчанию видно 1 из 1; с фильтром „все даты“ — 1 из 1."
        in body
    )


@pytest.mark.asyncio
async def test_foreign_tender_is_not_in_public_list(world) -> None:
    facts, body = await _facts(world, ["foreign"])
    uid = world.examples["foreign"]
    assert facts.public_by_uid[uid] is False
    assert facts.public_all_by_uid[uid] is False
    assert facts.feed_by_uid[uid] == 1
    assert facts.sent_by_uid[uid] == 1
    assert (
        "Публичный список (Сербия): по умолчанию видно 0 из 1; с фильтром „все даты“ — 0 из 1."
        in body
    )
    assert "Лента кабинета: видно 1 из 1." in body


@pytest.mark.asyncio
async def test_no_outbox_rows_says_routing_or_no_match(world) -> None:
    facts, body = await _facts(world, ["none"])
    uid = world.examples["none"]
    assert facts.public_by_uid[uid] is False
    assert facts.public_all_by_uid[uid] is True
    assert facts.outbox_by_uid[uid] == 0
    assert facts.feed_by_uid[uid] == 0
    assert (
        "Лента кабинета: строк доставки нет (маршрутизация не дошла или совпадений "
        "с профилями нет)." in body
    )


@pytest.mark.asyncio
async def test_failed_row_is_not_in_feed(world) -> None:
    facts, body = await _facts(world, ["failed"])
    uid = world.examples["failed"]
    assert facts.outbox_by_uid[uid] == 1
    assert facts.feed_by_uid[uid] == 0
    assert facts.sent_by_uid.get(uid, 0) == 0
    assert (
        "Лента кабинета: строки доставки есть у 1 из 1, но в ленту не попадают "
        "(failed/ai_rejected)." in body
    )


@pytest.mark.asyncio
async def test_sent_outside_24h_window_is_not_sent(world) -> None:
    facts, body = await _facts(world, ["stale"])
    uid = world.examples["stale"]
    assert facts.outbox_by_uid[uid] == 1
    assert facts.feed_by_uid[uid] == 1
    assert facts.sent_by_uid.get(uid, 0) == 0
    assert "Уведомление: за 24 ч не ушло ни по одному примеру." in body


@pytest.mark.asyncio
async def test_sent_is_counted_by_tenders_not_rows(world) -> None:
    # foreign - one sent row; pending - without sent. Sent for 1 tender out of 2, not "1 row".
    facts, body = await _facts(world, ["foreign", "pending"])
    assert facts.sent_by_uid[world.examples["foreign"]] == 1
    assert "Уведомление: за 24 ч ушло по 1 из 2 тендерам" in body


@pytest.mark.asyncio
async def test_default_public_is_exactly_what_tenderi_shows(world) -> None:
    """Link to /tenderi: the "default" axis = what the portal search actually returns."""
    f_default = PortalFilters(source=world.source_key)
    f_all = PortalFilters(source=world.source_key, actual=False)
    async with AsyncSession(world.engine) as session:
        shown = {
            str(r.id)
            for r in await search_portal_tenders(session, f_default, offset=0, limit=50)
        }
        shown_all = {
            str(r.id)
            for r in await search_portal_tenders(session, f_all, offset=0, limit=50)
        }
        rows = (
            await session.execute(
                text(
                    "SELECT id::text AS id, source_uid FROM tenders_normalized WHERE source_key = :k"
                ),
                {"k": world.source_key},
            )
        ).all()
    id_by_uid = {r.source_uid: r.id for r in rows}
    facts, _ = await _facts(world, list(SPEC))
    for name, uid in world.examples.items():
        assert facts.public_by_uid[uid] is (id_by_uid[uid] in shown), name
        assert facts.public_all_by_uid[uid] is (id_by_uid[uid] in shown_all), name
    assert shown == {id_by_uid[world.examples["future"]]}
    # "All dates": 5 RS tenders (none, pending, failed, stale, future); the BA foreign one is not included.
    assert len(shown_all) == 5
