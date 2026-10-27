"""Search by tender number: ``q`` parsing, the ``/tenderi`` redirect and the field hint.

The pure parsing and the route use mocks (the DB is mocked via dependency_overrides). The SQL
of the ``source_uid = :number`` predicate is proven by ``tests/db/test_search_by_number_sql.py``.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.api import deps, repo
from src.api.main import app
from src.api.public import sources_view
from src.api.public.portal_filters import looks_like_tender_number, parse_filters
from tests.api.conftest import FakeSession

#: A literal from fact (21.10, production): ``source_uid='400246'`` → this tender (jnportal).
TENDER_400246 = "c7672cf9-40ee-48e2-9b21-1868e261faec"


def _client(session: FakeSession) -> TestClient:
    app.dependency_overrides[deps.get_session_factory] = lambda: lambda: session
    app.dependency_overrides[deps.get_optional_session] = lambda: None
    return TestClient(app)


def teardown_function():
    app.dependency_overrides.clear()
    sources_view.clear_cache()


@pytest.mark.parametrize(
    "q",
    ["400246", "705477-2026", "705477/2026", "686245-2026", "124464"],
)
def test_tender_numbers_are_recognized(q):
    assert looks_like_tender_number(q)


@pytest.mark.parametrize(
    "q",
    [
        "razvoja informacionog",  # words
        "abc123",  # letters next to digits — not a number
        "OP00475468",  # worldbank with a prefix — deliberately not a number (REPORT)
        "12",  # fewer than three digits
        "400 246",  # a space — not a single number
        "400246-",  # trailing separator
        "-400246",  # leading separator
    ],
)
def test_words_and_odd_tokens_are_not_numbers(q):
    assert not looks_like_tender_number(q)


def test_parse_sets_number_only_for_number_query():
    assert parse_filters({"q": "400246"}).number == "400246"
    assert parse_filters({"q": "  705477/2026 "}).number == "705477/2026"
    assert parse_filters({"q": "razvoja informacionog"}).number == ""
    assert parse_filters({"q": "abc123"}).number == ""


def test_number_with_one_match_redirects_to_card(monkeypatch):
    seen = []

    async def by_uid(db, f):
        seen.append(f.number)
        return [TENDER_400246]

    monkeypatch.setattr(repo, "tender_ids_by_source_uid", by_uid)
    response = _client(FakeSession()).get("/tenderi?q=400246", follow_redirects=False)
    assert seen == ["400246"]
    assert response.status_code == 303
    assert response.headers["location"] == f"/tender/{TENDER_400246}"


@pytest.mark.parametrize(
    ("query", "location"),
    [
        ("q=400246&lang=en", f"/tender/{TENDER_400246}?lang=en"),
        ("q=400246&lang=ru", f"/tender/{TENDER_400246}?lang=ru"),
        ("q=400246", f"/tender/{TENDER_400246}"),
    ],
)
def test_redirect_keeps_interface_language(monkeypatch, query, location):
    # A literal from the fact (22.10, production): ``?q=400246&lang=en`` went without lang into the Location.
    async def by_uid(db, f):
        return [TENDER_400246]

    monkeypatch.setattr(repo, "tender_ids_by_source_uid", by_uid)
    response = _client(FakeSession()).get(f"/tenderi?{query}", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == location


def test_short_year_like_number_with_one_match_shows_list(monkeypatch):
    # A literal from fact (21.10, production): ``source_uid='2025'`` — one old tender
    # (2020-09-19). A short number must not lead to its card.
    async def by_uid(db, f):
        return ["00000000-0000-0000-0000-000000000002"]

    monkeypatch.setattr(repo, "tender_ids_by_source_uid", by_uid)
    response = _client(FakeSession()).get("/tenderi?q=2025", follow_redirects=False)
    assert response.status_code == 200
    assert "location" not in response.headers


def test_number_with_several_sources_shows_list(monkeypatch):
    async def by_uid(db, f):
        return [TENDER_400246, "00000000-0000-0000-0000-000000000001"]

    monkeypatch.setattr(repo, "tender_ids_by_source_uid", by_uid)
    response = _client(FakeSession()).get("/tenderi?q=400246", follow_redirects=False)
    assert response.status_code == 200


def test_word_query_never_looks_up_number(monkeypatch):
    async def by_uid(db, f):
        raise AssertionError("a word search must not check source_uid")

    monkeypatch.setattr(repo, "tender_ids_by_source_uid", by_uid)
    response = _client(FakeSession()).get("/tenderi?q=razvoja", follow_redirects=False)
    assert response.status_code == 200


def test_placeholder_names_number_search_in_russian():
    # A literal from i18n (ru), not a t() call: otherwise it is a tautology.
    response = _client(FakeSession()).get("/tenderi?lang=ru")
    assert 'placeholder="Название, слова или номер тендера…"' in response.text


def test_cabinet_feed_uses_the_same_number_predicate():
    # The cabinet feed builds filters through feed_filter_sql → filter_clauses(alias="tn.").
    from src.api.cabinet.feed_service import feed_filter_sql

    where, params = feed_filter_sql(parse_filters({"q": "705477/2026"}))
    assert "tn.source_uid = CAST(:number AS text)" in where
    assert params["number"] == "705477/2026"
