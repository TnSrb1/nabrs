"""Integration: search by tender number (``source_uid``) — the REAL portal SQL.

The predicate ``source_uid = :number OR (text AND)`` is built in
:func:`src.api.repo.filter_clauses`; it cannot be checked on mocks — the test runs the
real query :func:`src.api.repo.search_portal_tenders` against a throwaway PG.

Rows: A and B — the same number ``400246`` on two sources (a list, not a redirect);
C — a text tender without the number in its title. The number ``400246`` is NOT in the
titles of A/B/C — otherwise the text branch would find A/B on its own and the mutation (removing the
``source_uid`` branch) would stay green.

Requires ``TEST_RLS_DATABASE_URL`` (a throwaway PG, NEVER the production deploy).
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from src.api import repo
from src.api.public.portal_filters import parse_filters

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")
SUPER_URL = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)

pytestmark = pytest.mark.skipif(
    not TEST_URL,
    reason="TEST_RLS_DATABASE_URL не задан — SQL поиска по номеру пропускается",
)

NUMBER = "400246"


@pytest_asyncio.fixture
async def rows():
    eng = create_async_engine(SUPER_URL, poolclass=NullPool, future=True)
    sfx = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)
    spec = {
        "a": (f"sbn-a-{sfx}", NUMBER, "Nabavka opreme za laboratoriju"),
        "b": (f"sbn-b-{sfx}", NUMBER, "Nabavka računarske opreme"),
        "c": (f"sbn-c-{sfx}", "400247", "Usluge razvoja informacionog sistema"),
    }
    ids = {name: uuid.uuid4() for name in spec}
    async with eng.begin() as c:
        for name, (key, uid, title) in spec.items():
            await c.execute(
                text(
                    "INSERT INTO tenders_normalized (id, country_code, source_key, "
                    "source_uid, title, title_normalized, description_normalized, "
                    "deadline_at, published_at, first_seen_at, language, status) "
                    "VALUES (:id, 'RS', :key, :uid, :title, :norm, '', :dl, :pub, "
                    ":seen, 'sr', 'open')"
                ),
                {
                    "id": ids[name],
                    "key": key,
                    "uid": uid,
                    "title": title,
                    "norm": title.lower(),
                    "dl": now + timedelta(days=30),
                    "pub": now,
                    "seen": now,
                },
            )
    try:
        yield ids
    finally:
        async with eng.begin() as c:
            await c.execute(
                text(
                    "DELETE FROM tenders_normalized WHERE id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": [str(i) for i in ids.values()]},
            )
        await eng.dispose()


async def _found(q: str) -> set[str]:
    eng = create_async_engine(SUPER_URL, poolclass=NullPool, future=True)
    try:
        async with eng.begin() as c:
            pf = parse_filters({"q": q})
            result = await repo.search_portal_tenders(c, pf, offset=0, limit=100)
            return {str(r.id) for r in result}
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_number_matches_every_source_carrying_it(rows):
    found = await _found(NUMBER)
    assert str(rows["a"]) in found
    assert str(rows["b"]) in found
    assert str(rows["c"]) not in found


@pytest.mark.asyncio
async def test_word_query_still_matches_by_text(rows):
    found = await _found("razvoja informacionog")
    assert str(rows["c"]) in found
    assert str(rows["a"]) not in found
    assert str(rows["b"]) not in found


@pytest.mark.asyncio
async def test_non_number_with_digits_is_text_only(rows):
    # "abc123" is not a number: source_uid is not checked, the text search runs on titles.
    found = await _found("abc123")
    assert str(rows["a"]) not in found
    assert str(rows["b"]) not in found
    assert str(rows["c"]) not in found


#: Visibility numbers: foreign (BA, open), expired (RS), ordinary open (RS).
#: Literals - from production 22.10 (bih_enabavke BA 1781456, jnportal RS expired 392515):
#: the test does not depend on production, the numbers here are its own, so as not to match other people's rows.
HIDDEN_FOREIGN = "512001"
HIDDEN_EXPIRED = "512002"
VISIBLE_OPEN = "512003"


@pytest_asyncio.fixture
async def visibility_rows():
    eng = create_async_engine(SUPER_URL, poolclass=NullPool, future=True)
    sfx = uuid.uuid4().hex[:6]
    now = datetime.now(timezone.utc)
    spec = {
        "foreign": ("BA", "bih_enabavke", HIDDEN_FOREIGN, now + timedelta(days=30)),
        "expired": ("RS", "jnportal", HIDDEN_EXPIRED, now - timedelta(days=1)),
        "visible": ("RS", "jnportal", VISIBLE_OPEN, now + timedelta(days=30)),
    }
    ids = {name: uuid.uuid4() for name in spec}
    async with eng.begin() as c:
        for name, (country, key, uid, dl) in spec.items():
            await c.execute(
                text(
                    "INSERT INTO tenders_normalized (id, country_code, source_key, "
                    "source_uid, title, title_normalized, description_normalized, "
                    "deadline_at, published_at, first_seen_at, language, status) "
                    "VALUES (:id, :country, :key, :uid, :title, :norm, '', :dl, :pub, "
                    ":seen, 'sr', 'open')"
                ),
                {
                    "id": ids[name],
                    "country": country,
                    "key": f"vis-{name}-{sfx}",
                    "uid": uid,
                    "title": f"Vidljivost {name} {sfx}",
                    "norm": f"vidljivost {name} {sfx}",
                    "dl": dl,
                    "pub": now,
                    "seen": now,
                },
            )
    try:
        yield ids
    finally:
        async with eng.begin() as c:
            await c.execute(
                text(
                    "DELETE FROM tenders_normalized WHERE id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": [str(i) for i in ids.values()]},
            )
        await eng.dispose()


async def _redirect_ids(query: dict) -> list[str]:
    eng = create_async_engine(SUPER_URL, poolclass=NullPool, future=True)
    try:
        async with eng.begin() as c:
            pf = parse_filters(query)
            return await repo.tender_ids_by_source_uid(c, pf)
    finally:
        await eng.dispose()


@pytest.mark.asyncio
async def test_hidden_foreign_number_does_not_redirect(visibility_rows):
    # A foreign (BA) tender hidden in the list → the card is not returned by number.
    assert await _redirect_ids({"q": HIDDEN_FOREIGN}) == []


@pytest.mark.asyncio
async def test_expired_home_number_redirects_by_default(visibility_rows):
    # Owner decision (22.10): the "current" default is NOT applied to the exact number -
    # an expired HOME tender opens on the card (production: jnportal 392515 → 303).
    ids = await _redirect_ids({"q": HIDDEN_EXPIRED})
    assert ids == [str(visibility_rows["expired"])]


@pytest.mark.asyncio
async def test_expired_home_number_redirects_with_actual_zero(visibility_rows):
    ids = await _redirect_ids({"q": HIDDEN_EXPIRED, "actual": "0"})
    assert ids == [str(visibility_rows["expired"])]


@pytest.mark.asyncio
async def test_visible_open_number_redirects_to_its_card(visibility_rows):
    ids = await _redirect_ids({"q": VISIBLE_OPEN})
    assert ids == [str(visibility_rows["visible"])]
