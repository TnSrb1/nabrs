"""Bypassing the archive through a write (owner 22.10): "Save", folder, watching - outside the window → 404.

A real PG under ``tendersrb_app`` (RLS) and the real ``archive_locked`` gate: the routes
are called through TestClient, only the cookie session and the session factory are substituted (a new
engine per request - TestClient runs the routes in its own event loop). Skipped without
TEST_RLS_DATABASE_URL (the gate raises a throwaway PG itself).
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.api import deps, security
from src.api.config import get_cabinet_settings
from src.api.main import app

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")
SUPERUSER_URL = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)

pytestmark = pytest.mark.skipif(
    not TEST_URL, reason="TEST_RLS_DATABASE_URL не задан — tests/db пропускаются"
)


def _su(sql: str, **params):
    """Runs SQL as the superuser (fixtures); returns the rows, if there are any."""

    async def run():
        eng = create_async_engine(SUPERUSER_URL, poolclass=NullPool, future=True)
        try:
            async with eng.begin() as c:
                res = await c.execute(text(sql), params)
                return res.all() if res.returns_rows else None
        finally:
            await eng.dispose()

    return asyncio.run(run())


def _session() -> AsyncSession:
    eng = create_async_engine(TEST_URL, poolclass=NullPool, future=True)
    return async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)()


@pytest.fixture
def world():
    """A Free tenant + a tender dated 14 months ago (outside the 4-month window) + a folder."""
    tid, uid, tender = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    _su(
        "INSERT INTO tenants (id, country_code, tier, status, access_until) "
        "VALUES (CAST(:id AS uuid), 'RS', 'lite', 'active', now() + interval '30 days')",
        id=tid,
    )
    _su(
        "INSERT INTO users (id, tenant_id, email) "
        "VALUES (CAST(:id AS uuid), CAST(:t AS uuid), 'guard@example.com')",
        id=uid,
        t=tid,
    )
    _su(
        "INSERT INTO tenders_normalized (id, source_key, source_uid, country_code, status, "
        "first_seen_at, deadline_at, published_at, title_normalized) VALUES "
        "(CAST(:id AS uuid), 'arch-guard', :uid, 'RS', 'active', "
        "now() - interval '14 months', now() - interval '14 months', "
        "now() - interval '14 months', 'arhiv')",
        id=tender,
        uid=tender,
    )
    folder = _su(
        "INSERT INTO tender_folders (tenant_id, name) VALUES (CAST(:t AS uuid), 'F') "
        "RETURNING id::text",
        t=tid,
    )[0][0]
    yield {"tid": tid, "uid": uid, "tender": tender, "folder": folder}
    _su("DELETE FROM folder_items WHERE tenant_id = CAST(:t AS uuid)", t=tid)
    _su("DELETE FROM tender_user_status WHERE tenant_id = CAST(:t AS uuid)", t=tid)
    _su("DELETE FROM tender_folders WHERE tenant_id = CAST(:t AS uuid)", t=tid)
    _su("DELETE FROM tender_notes WHERE tenant_id = CAST(:t AS uuid)", t=tid)
    _su("DELETE FROM tenders_normalized WHERE id = CAST(:id AS uuid)", id=tender)
    _su("DELETE FROM users WHERE tenant_id = CAST(:t AS uuid)", t=tid)
    _su("DELETE FROM tenants WHERE id = CAST(:t AS uuid)", t=tid)


@pytest.fixture
def client(world):
    app.dependency_overrides[deps.get_optional_session] = lambda: {
        "uid": world["uid"],
        "tid": world["tid"],
    }
    app.dependency_overrides[deps.get_session_factory] = lambda: _session
    test_client = TestClient(app)
    # The template context (templating.py) reads authed from the cookie, not from the dependency
    # and overrides with it the context passed in - without the signed cookie the page is anonymous.
    token = security.sign_session(
        world["uid"], world["tid"], get_cabinet_settings().cabinet_secret_key
    )
    test_client.cookies.set(deps.SESSION_COOKIE, token)
    yield test_client
    app.dependency_overrides.clear()


def _status_rows(world) -> list:
    return _su(
        "SELECT status FROM tender_user_status "
        "WHERE tenant_id = CAST(:t AS uuid) AND tender_id = CAST(:d AS uuid)",
        t=world["tid"],
        d=world["tender"],
    )


def _folder_rows(world) -> list:
    return _su(
        "SELECT 1 FROM folder_items "
        "WHERE tenant_id = CAST(:t AS uuid) AND tender_id = CAST(:d AS uuid)",
        t=world["tid"],
        d=world["tender"],
    )


def _set_tier(world, tier: str) -> None:
    _su(
        "UPDATE tenants SET tier = :tier WHERE id = CAST(:t AS uuid)",
        tier=tier,
        t=world["tid"],
    )


def test_teaser_for_archived_tender_has_no_action_forms(client, world):
    """(a) Free, archived foreign tender: the teaser 200 and there are no funnel/folder forms in the HTML."""
    resp = client.get(f"/tender/{world['tender']}")
    assert resp.status_code == 200
    assert "data-archive-teaser" in resp.text
    assert f"/app/tenders/{world['tender']}/status" not in resp.text
    assert f"/app/tenders/{world['tender']}/folders/" not in resp.text
    assert f"/app/tenders/{world['tender']}/watch" not in resp.text


def test_free_cannot_set_status_on_archived_tender(client, world):
    """(b) POST status → 404 and there is no row in tender_user_status."""
    resp = client.post(
        f"/app/tenders/{world['tender']}/status", data={"status": "active"}
    )
    assert resp.status_code == 404
    assert _status_rows(world) == []


def test_free_cannot_add_archived_tender_to_folder(client, world):
    """(c) POST folders/add → 404 and there is no row in folder_items."""
    resp = client.post(f"/app/tenders/{world['tender']}/folders/{world['folder']}/add")
    assert resp.status_code == 404
    assert _folder_rows(world) == []


def test_free_cannot_watch_archived_tender(client, world):
    """(e) POST watch=on → 404 and there is no row in tender_user_status."""
    resp = client.post(f"/app/tenders/{world['tender']}/watch", data={"watch": "on"})
    assert resp.status_code == 404
    assert _status_rows(world) == []


def test_tender_saved_before_archive_stays_writable(client, world):
    """(d) Saved BEFORE the archive (the row already exists) → POST status 200, the stage is written."""
    _su(
        "INSERT INTO tender_user_status (tenant_id, tender_id, status) "
        "VALUES (CAST(:t AS uuid), CAST(:d AS uuid), 'active')",
        t=world["tid"],
        d=world["tender"],
    )
    resp = client.post(f"/app/tenders/{world['tender']}/status", data={"status": "won"})
    assert resp.status_code == 200
    assert _status_rows(world) == [("won",)]


def test_business_can_set_status_on_archived_tender(client, world):
    """(f) Business - the archive without a window → POST status 200, the row is created."""
    _set_tier(world, "business")
    resp = client.post(
        f"/app/tenders/{world['tender']}/status", data={"status": "active"}
    )
    assert resp.status_code == 200
    assert _status_rows(world) == [("active",)]


ARCHIVE_LEAK_MARKER = "ARCHIVE-LEAK-MARKER-7f3a9c"


@pytest.fixture
def ai_world(world):
    """The own profile of a Free tenant + the SHARED analysis of the tender (profile_id IS NULL) with a marker."""
    profile = str(uuid.uuid4())
    _su(
        "INSERT INTO profiles (id, tenant_id, name, is_active) "
        "VALUES (CAST(:p AS uuid), CAST(:t AS uuid), 'P', true)",
        p=profile,
        t=world["tid"],
    )
    _su(
        "INSERT INTO tender_ai_analyses (tender_id, profile_id, level, output) "
        "VALUES (CAST(:d AS uuid), NULL, 'deep', CAST(:out AS jsonb))",
        d=world["tender"],
        out=f'{{"summary": "{ARCHIVE_LEAK_MARKER}", "stepwise": true}}',
    )
    yield {"profile": profile}
    _su(
        "DELETE FROM tender_ai_analyses WHERE tender_id = CAST(:d AS uuid)",
        d=world["tender"],
    )
    _su("DELETE FROM profiles WHERE tenant_id = CAST(:t AS uuid)", t=world["tid"])


def test_free_cannot_read_shared_analysis_of_archived_tender(client, world, ai_world):
    """(g) Free, archived foreign tender: GET /status/deep → 404, the shared analysis is not returned."""
    resp = client.get(
        f"/app/tenders/{world['tender']}/status/deep",
        params={"profile_id": ai_world["profile"]},
    )
    assert resp.status_code == 404
    assert ARCHIVE_LEAK_MARKER not in resp.text


def test_saved_archived_tender_status_still_shows_shared_analysis(
    client, world, ai_world
):
    """(h) Control: the tender is saved (own status row) → the same request 200 with the analysis."""
    _su(
        "INSERT INTO tender_user_status (tenant_id, tender_id, status) "
        "VALUES (CAST(:t AS uuid), CAST(:d AS uuid), 'active')",
        t=world["tid"],
        d=world["tender"],
    )
    resp = client.get(
        f"/app/tenders/{world['tender']}/status/deep",
        params={"profile_id": ai_world["profile"]},
    )
    assert resp.status_code == 200
    assert ARCHIVE_LEAK_MARKER in resp.text


TITLE_LEAK_MARKER = "ARCHIVE-TITLE-MARKER-b81d02"


def _notes(world) -> list:
    return _su(
        "SELECT body FROM tender_notes "
        "WHERE tenant_id = CAST(:t AS uuid) AND tender_id = CAST(:d AS uuid)",
        t=world["tid"],
        d=world["tender"],
    )


def test_free_cannot_read_title_of_archived_tender(client, world, ai_world):
    """(i) Free, archived foreign tender: GET /title → 404, there is no title in the response."""
    _su(
        "UPDATE tenders_normalized SET title = :m WHERE id = CAST(:d AS uuid)",
        m=TITLE_LEAK_MARKER,
        d=world["tender"],
    )
    resp = client.get(
        f"/app/tenders/{world['tender']}/title",
        params={"profile_id": ai_world["profile"]},
    )
    assert resp.status_code == 404
    assert TITLE_LEAK_MARKER not in resp.text


def test_saved_archived_tender_title_is_shown(client, world, ai_world):
    """(j) Control: the tender is saved → GET /title 200 with the title."""
    _su(
        "UPDATE tenders_normalized SET title = :m WHERE id = CAST(:d AS uuid)",
        m=TITLE_LEAK_MARKER,
        d=world["tender"],
    )
    _su(
        "INSERT INTO tender_user_status (tenant_id, tender_id, status) "
        "VALUES (CAST(:t AS uuid), CAST(:d AS uuid), 'active')",
        t=world["tid"],
        d=world["tender"],
    )
    resp = client.get(
        f"/app/tenders/{world['tender']}/title",
        params={"profile_id": ai_world["profile"]},
    )
    assert resp.status_code == 200
    assert TITLE_LEAK_MARKER in resp.text


def test_free_cannot_save_note_on_archived_tender(client, world):
    """(k) POST note → 404 and there is no row in tender_notes."""
    resp = client.post(
        f"/app/tenders/{world['tender']}/note", data={"body": "заметка за архивом"}
    )
    assert resp.status_code == 404
    assert _notes(world) == []
