"""The public tender card outside the archive window: the teaser (owner 22.10).

The render is real; the DB - repository stubs. Amounts/descriptions are checked by the ABSENCE
of specific rows in the HTML, not by the presence of a badge.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.api import deps, repo
from src.api.main import app
from src.api.public import routes_tender
from tests.api.conftest import FakeSession

TID = "11111111-1111-4111-8111-111111111111"
NOW = datetime.now(timezone.utc)
LEAK_DESC = "TAJNI-OPIS-ZA-ARHIVU-7731"
LEAK_WINNER = "POBEDNIK-DOO-ARHIVA-5521"
LEAK_AI = "AI-ZAKLJUCAK-ARHIVA-9917"


def _tender(*, deadline, published=None, **kw):
    base = dict(
        id=TID,
        title="Nabavka racunara",
        customer_name="Opstina Test",
        amount_eur=987654.0,
        amount_original=None,
        currency_original=None,
        is_amount_estimated=False,
        deadline_at=deadline,
        published_at=published,
        status="active",
        regions=["RS-00"],
        procedure_type=None,
        description=LEAK_DESC,
        classifications=None,
        source_url="https://jnportal.rs/t/LEAKED-SRC-URL",
        source_key="jnportal",
        canonical_tender_id=None,
        first_seen_at=NOW,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _award():
    return SimpleNamespace(
        winner_name=LEAK_WINNER,
        award_amount_eur=555444.0,
        decision_date=NOW.date(),
        lot_number=None,
        lot_title=None,
    )


def _setup(monkeypatch, tender, *, window=4, own=False, sess=None):
    async def _val(value):
        return value

    def stub(value):
        async def _s(*a, **k):
            return value

        return _s

    monkeypatch.setattr(repo, "get_tender", stub(tender))
    monkeypatch.setattr(repo, "count_canonical_alts", stub(0))
    monkeypatch.setattr(repo, "get_tender_awards", stub([_award()]))
    monkeypatch.setattr(
        repo,
        "get_tender_ai_analysis",
        stub(SimpleNamespace(output={"summary": LEAK_AI})),
    )
    monkeypatch.setattr(repo, "set_tenant", stub(None))
    monkeypatch.setattr(routes_tender, "_related_links", stub([]))
    monkeypatch.setattr(routes_tender, "source_label", stub("Portal"))
    monkeypatch.setattr(routes_tender, "viewer_archive_months", stub(window))
    monkeypatch.setattr(routes_tender, "tender_always_open", stub(own))
    monkeypatch.setattr(
        routes_tender.workflow_service, "get_tender_actions_context", stub(None)
    )
    session = FakeSession(results=[])
    app.dependency_overrides[deps.get_session_factory] = lambda: (lambda: session)
    app.dependency_overrides[deps.get_optional_session] = lambda: sess
    return TestClient(app)


def teardown_function():
    app.dependency_overrides.clear()


def _get(client):
    resp = client.get(f"/tender/{TID}")
    assert resp.status_code == 200  # SEO: the page stays 200
    return resp.text


def _assert_teaser(html):
    assert "Nabavka racunara" in html  # title
    assert "Opstina Test" in html  # customer
    assert "data-archive-teaser" in html
    assert 'href="/plans"' in html
    assert "Dostupno u arhivi" in html
    for secret in (
        "987 654",
        "987654",
        "987,654",
        LEAK_DESC,
        LEAK_WINNER,
        "555 444",
        LEAK_AI,
        "LEAKED-SRC-URL",
    ):
        assert secret not in html, secret


def _assert_full(html):
    assert "data-archive-teaser" not in html
    assert "987 654" in html
    assert LEAK_DESC in html
    assert LEAK_WINNER in html


def test_deadline_older_than_4_months_is_teaser(monkeypatch):
    t = _tender(deadline=NOW - timedelta(days=150))
    _assert_teaser(_get(_setup(monkeypatch, t, window=4)))


def test_fresh_closed_tender_is_full(monkeypatch):
    t = _tender(deadline=NOW - timedelta(days=60))
    _assert_full(_get(_setup(monkeypatch, t, window=4)))


def test_no_deadline_old_published_is_teaser(monkeypatch):
    t = _tender(deadline=None, published=NOW - timedelta(days=900))
    _assert_teaser(_get(_setup(monkeypatch, t, window=4)))


def test_no_deadline_recent_published_is_full(monkeypatch):
    t = _tender(deadline=None, published=NOW - timedelta(days=30))
    _assert_full(_get(_setup(monkeypatch, t, window=4)))


def test_all_dates_null_is_teaser(monkeypatch):
    t = _tender(deadline=None, published=None, first_seen_at=None)
    _assert_teaser(_get(_setup(monkeypatch, t, window=4)))


def test_no_deadline_import_row_uses_first_seen_age(monkeypatch):
    # One-off jnportal import (owner 23.10): no deadline and no publication date, first_seen 5 months ago.
    t = _tender(deadline=None, published=None, first_seen_at=NOW - timedelta(days=150))
    _assert_teaser(_get(_setup(monkeypatch, t, window=4)))
    _assert_full(_get(_setup(monkeypatch, t, window=12)))


def test_pro_window_12_shows_6_month_old_but_not_14(monkeypatch):
    six = _tender(deadline=NOW - timedelta(days=185))
    _assert_full(_get(_setup(monkeypatch, six, window=12)))
    fourteen = _tender(deadline=NOW - timedelta(days=430))
    _assert_teaser(_get(_setup(monkeypatch, fourteen, window=12)))


def test_unlimited_window_never_teaser(monkeypatch):
    t = _tender(deadline=None, published=None)
    _assert_full(_get(_setup(monkeypatch, t, window=None)))


def test_saved_or_delivered_archive_tender_stays_open(monkeypatch):
    t = _tender(deadline=NOW - timedelta(days=500))
    client = _setup(monkeypatch, t, window=4, own=True, sess={"uid": "u", "tid": "t"})
    _assert_full(_get(client))


def test_teaser_hides_amount_from_meta_description(monkeypatch):
    t = _tender(deadline=NOW - timedelta(days=150))
    html = _get(_setup(monkeypatch, t, window=4))
    meta = next(line for line in html.splitlines() if 'name="description"' in line)
    assert "987" not in meta
    assert "Opstina Test" in meta


def test_teaser_text_has_no_cyrillic_in_sr(monkeypatch):
    import re

    t = _tender(deadline=NOW - timedelta(days=150))
    html = _get(_setup(monkeypatch, t, window=4))
    assert not re.search("[А-Яа-яЁё]", html)


def test_ics_for_long_closed_tender_is_404(monkeypatch):
    t = _tender(deadline=NOW - timedelta(days=200))
    client = _setup(monkeypatch, t)
    assert client.get(f"/tender/{TID}.ics").status_code == 404
    recent = _tender(deadline=NOW + timedelta(days=3))
    client = _setup(monkeypatch, recent)
    assert client.get(f"/tender/{TID}.ics").status_code == 200


@pytest.mark.parametrize(
    "lang, cta", [("ru", "Доступно в архиве"), ("en", "Available in the archive")]
)
def test_teaser_cta_localized(monkeypatch, lang, cta):
    t = _tender(deadline=NOW - timedelta(days=150))
    client = _setup(monkeypatch, t)
    resp = client.get(f"/tender/{TID}?lang={lang}")
    assert resp.status_code == 200
    assert cta in resp.text
