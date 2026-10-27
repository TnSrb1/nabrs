"""Archive by plan: public lists ("N more in the archive") and the cabinet gate (owner 22.10)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.api import deps, repo
from src.api.cabinet import routes_tender_ai
from src.api.main import app
from src.api.public import routes_geo
from tests.api.conftest import FakeSession

TID = "22222222-2222-4222-8222-222222222222"
PID = "33333333-3333-4333-8333-333333333333"
SESS = {"uid": "u1", "tid": "t1"}


def teardown_function():
    app.dependency_overrides.clear()


def _stub(value):
    async def _s(*a, **k):
        return value

    return _s


def _hub(monkeypatch, *, window, hidden):
    calls = {"search": [], "count": []}

    async def search(db, f, **kw):
        calls["search"].append(kw)
        return []

    async def count(db, f, **kw):
        calls["count"].append(kw)
        return hidden if kw.get("only_archived") else 0

    monkeypatch.setattr(repo, "search_portal_tenders", search)
    monkeypatch.setattr(repo, "count_portal_tenders", count)
    monkeypatch.setattr(routes_geo, "viewer_archive_months", _stub(window))
    session = FakeSession(results=[])
    app.dependency_overrides[deps.get_session_factory] = lambda: (lambda: session)
    app.dependency_overrides[deps.get_optional_session] = lambda: None
    from src.api.public import geo_cache

    monkeypatch.setattr(geo_cache, "get_cpv_stats", _stub({}))
    monkeypatch.setattr(geo_cache, "get_region_stats", _stub({}))
    monkeypatch.setattr(geo_cache, "get_source_labels", _stub({}))
    return calls, TestClient(app)


def test_hub_passes_window_and_shows_archive_hint(monkeypatch):
    calls, client = _hub(monkeypatch, window=4, hidden=7)
    html = client.get("/tenderi?actual=0&q=racunar").text
    assert calls["search"][0]["archive_months"] == 4
    assert {"archive_months": 4, "only_archived": True} in calls["count"]
    assert 'data-archive-more="7"' in html
    assert "Još 7 u arhivi" in html
    assert 'href="/plans"' in html


def test_hub_no_hint_when_nothing_hidden(monkeypatch):
    calls, client = _hub(monkeypatch, window=None, hidden=0)
    html = client.get("/tenderi?actual=0&q=racunar").text
    assert calls["search"][0]["archive_months"] is None
    assert "data-archive-more" not in html


# --- cabinet --------------------------------------------------------------- #


def _cabinet(monkeypatch, *, locked):
    data = SimpleNamespace(tender_id=TID, deadline_at=None)
    monkeypatch.setattr(routes_tender_ai.svc, "get_tender_analyses", _stub(data))
    monkeypatch.setattr(routes_tender_ai, "archive_locked", _stub(locked))
    session = FakeSession(results=[])
    app.dependency_overrides[deps.get_session_factory] = lambda: (lambda: session)
    app.dependency_overrides[deps.get_optional_session] = lambda: SESS
    return TestClient(app, follow_redirects=False)


@pytest.mark.archive_real
def test_cabinet_detail_locked_redirects_to_public_teaser(monkeypatch):
    client = _cabinet(monkeypatch, locked=True)
    resp = client.get(f"/app/tenders/{TID}?profile_id={PID}")
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/tender/{TID}"


@pytest.mark.archive_real
def test_cabinet_description_and_generate_locked_are_404(monkeypatch):
    client = _cabinet(monkeypatch, locked=True)
    assert (
        client.get(f"/app/tenders/{TID}/description?profile_id={PID}").status_code
        == 404
    )
    resp = client.post(f"/app/tenders/{TID}/generate/deep?profile_id={PID}")
    assert resp.status_code == 404


@pytest.mark.archive_real
def test_cabinet_analytics_csv_locked_is_404(monkeypatch):
    client = _cabinet(monkeypatch, locked=True)
    resp = client.get(
        f"/app/tenders/{TID}/analytics.csv?profile_id={PID}&kind=customer"
    )
    assert resp.status_code == 404


# --- /plans ------------------------------------------------------------------ #


def _plans(lang):
    session = FakeSession(results=[])
    app.dependency_overrides[deps.get_session_factory] = lambda: (lambda: session)
    app.dependency_overrides[deps.get_optional_session] = lambda: None
    return TestClient(app).get(f"/plans?lang={lang}").text


@pytest.mark.parametrize(
    "lang, archive_row, months4, months12, full, addon",
    [
        (
            "sr",
            "Arhiva tendera",
            "4 mes.",
            "12 mes.",
            "ceo arhiv",
            "Arhiva i analitika",
        ),
        (
            "ru",
            "Архив тендеров",
            "4 мес.",
            "12 мес.",
            "весь архив",
            "Архив и аналитика",
        ),
        (
            "en",
            "Tender archive",
            "4 mo.",
            "12 mo.",
            "full archive",
            "Archive &amp; analytics",
        ),
    ],
)
def test_plans_shows_archive_row_and_addon(
    lang, archive_row, months4, months12, full, addon
):
    html = _plans(lang)
    assert archive_row in html
    # showcase: Pro 12 months, Business - the whole archive (there is no Free on the showcase)
    assert months12 in html
    assert full in html
    assert 'data-plan-addon="archive"' in html
    assert addon in html
    # there is no public Free in the cards - the 4-month window is declared as a note, not as a column
    assert months4 not in html
    assert "data-archive-note" in html
    assert "4" in html.split("data-archive-note")[1].split("</p>")[0]


def test_plans_sr_has_no_cyrillic():
    import re

    assert not re.search("[А-Яа-яЁё]", _plans("sr"))
