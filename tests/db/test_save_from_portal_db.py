"""Saving a tender from the portal, NOT from the feed - through the route under ``tendersrb_app``.

save-from-portal (owner complaint 22.10): a tender found on the public card can be
saved by a POST to ``/app/tenders/{id}/watch`` - WITHOUT a profile and without the feed. Here
we check on a live PG (FORCE RLS) that such a tender:
  (a) is saved and comes back in the card's action block;
  (b) is visible in "My tenders" (/app/my) and in the CSV export;
  (c) the "My tenders" row without a profile and without a link is text, without a link to a 404.

Skipped without ``TEST_RLS_DATABASE_URL`` (throwaway PG, NEVER the deploy production).
The expectations are literals from the fact. Run - docs/reports/TESTING_save-from-portal.md.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from src.api import deps, security
from src.api.config import CabinetSettings, get_cabinet_settings
from src.api.main import app

TEST_URL = os.getenv("TEST_RLS_DATABASE_URL", "")
SUPER_URL = os.getenv("TEST_SUPERUSER_DATABASE_URL", TEST_URL)

pytestmark = pytest.mark.skipif(
    not TEST_URL, reason="TEST_RLS_DATABASE_URL не задан — сохранение пропускается"
)

# The same key as the templates (_auth_context reads get_cabinet_settings): otherwise
# the public card sees the logged-in user in the route, but not in the template.
SECRET = get_cabinet_settings().cabinet_secret_key
TITLE = "Nabavka sa portala bez profila"


def _seed() -> dict:
    async def go():
        tid, uid = str(uuid.uuid4()), str(uuid.uuid4())
        su = create_async_engine(SUPER_URL, poolclass=NullPool, future=True)
        async with su.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO tenants (id, country_code, tier, status, display_name) "
                    "VALUES (CAST(:t AS uuid), 'RS', 'lite', 'trial', 'Firma save')"
                ),
                {"t": tid},
            )
            await c.execute(
                text(
                    "INSERT INTO users (id, tenant_id, email, locale, role) "
                    "VALUES (CAST(:u AS uuid), CAST(:t AS uuid), 'save@example.com', "
                    "'ru', 'admin')"
                ),
                {"u": uid, "t": tid},
            )
            # A tender WITHOUT source_url: the "My tenders" link must not go to nowhere.
            tender = (
                await c.execute(
                    text(
                        "INSERT INTO tenders_normalized (title, deadline_at) "
                        "VALUES (:ti, now() + interval '20 days') RETURNING id::text"
                    ),
                    {"ti": TITLE},
                )
            ).scalar_one()
        await su.dispose()
        return {"tid": tid, "uid": uid, "tender": tender}

    return asyncio.run(go())


def _cleanup(w: dict) -> None:
    async def go():
        su = create_async_engine(SUPER_URL, poolclass=NullPool, future=True)
        async with su.begin() as c:
            t = {"t": w["tid"], "u": w["uid"], "td": w["tender"]}
            await c.execute(
                text(
                    "DELETE FROM tender_user_status WHERE tenant_id = CAST(:t AS uuid)"
                ),
                t,
            )
            await c.execute(
                text("DELETE FROM users WHERE tenant_id = CAST(:t AS uuid)"), t
            )
            await c.execute(text("DELETE FROM tenants WHERE id = CAST(:t AS uuid)"), t)
            await c.execute(
                text("DELETE FROM tenders_normalized WHERE id = CAST(:td AS uuid)"), t
            )
        await su.dispose()

    asyncio.run(go())


@pytest.fixture
def world():
    w = _seed()
    yield w
    _cleanup(w)


@pytest.fixture
def client():
    eng = create_async_engine(TEST_URL, poolclass=NullPool, future=True)
    maker = async_sessionmaker(eng, expire_on_commit=False)
    settings = CabinetSettings(
        CABINET_BASE_URL="https://nab.rs", CABINET_SECRET_KEY=SECRET
    )
    app.dependency_overrides[deps.get_session_factory] = lambda: maker
    app.dependency_overrides[deps.get_settings] = lambda: settings
    yield TestClient(app, follow_redirects=False, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _cookies(w: dict) -> dict:
    return {
        deps.SESSION_COOKIE: security.sign_session(
            w["uid"], w["tid"], SECRET, locale="ru"
        )
    }


def _save(client, w: dict):
    """Saving from the card: the same POST that the "Follow" button sends."""
    return client.post(
        f"/app/tenders/{w['tender']}/watch",
        data={"watch": "on"},
        cookies=_cookies(w),
        headers={"HX-Request": "true"},
    )


def test_save_without_profile_returns_actions_in_watching_state(client, world):
    """(a) POST /watch without a profile → the action block in the "following" state (watch=off)."""
    resp = _save(client, world)
    assert resp.status_code == 200, resp.text
    assert f'id="actions-{world["tender"]}"' in resp.text
    assert 'hx-vals=\'{"watch": "off"}\'' in resp.text


def test_saved_tender_is_on_my_tenders_page(client, world):
    """(b) a tender saved from the card is visible on /app/my, although there was no feed."""
    _save(client, world)
    resp = client.get("/app/my", cookies=_cookies(world))
    assert resp.status_code == 200
    assert TITLE in resp.text


def test_saved_tender_is_in_csv_export(client, world):
    """(b) and in the CSV export of "My tenders" - the same set as on the page."""
    _save(client, world)
    resp = client.get("/app/my/export.csv", cookies=_cookies(world))
    assert resp.status_code == 200
    assert TITLE in resp.text
    # the funnel status in the export - the label from the common catalog (ru)
    assert "Изучаю" in resp.text


def test_my_tenders_row_without_profile_links_to_public_card(client, world):
    """(c) the "My tenders" row without a profile leads to the public card
    /tender/<id> (#881), not to the cabinet 404 and not to text. By this link -
    200 for the logged-in owner of the save.
    """
    _save(client, world)
    resp = client.get("/app/my", cookies=_cookies(world))
    assert resp.status_code == 200
    assert (
        f'<a href="/tender/{world["tender"]}" class="fn-row__title">{TITLE}</a>'
        in resp.text
    )
    assert f'href="/app/tenders/{world["tender"]}?profile_id=' not in resp.text

    card = client.get(f"/tender/{world['tender']}?lang=ru", cookies=_cookies(world))
    assert card.status_code == 200


def test_public_card_shows_saved_state_for_owner(client, world):
    """The card /tender/<id> of a logged-in user shows the already saved state."""
    _save(client, world)
    resp = client.get(f"/tender/{world['tender']}?lang=ru", cookies=_cookies(world))
    assert resp.status_code == 200
    assert 'hx-vals=\'{"watch": "off"}\'' in resp.text
