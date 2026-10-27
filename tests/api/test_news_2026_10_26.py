"""Two news items from 26.10.2026 ("Matched" on the card, the tender archive by plan).

The expectations are LITERALS from the fact: slug, date, link, the label from the catalog
(``src/i18n_common.py`` COMMON[*]["why_matched"]), the archive windows from the plan catalog
(``src/plans/catalog.py``, field ``archive_months``).
"""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from src.api import deps
from src.api.main import app
from src.api.public.news import NEWS, NEWS_BY_SLUG
from src.plans.catalog import get_plan
from tests.api.conftest import FakeSession, make_session_factory

_NEW = ("zasto-je-stiglo", "arhiv-tendera")


def test_two_items_of_26_10_head_the_list_with_literal_slugs():
    assert [n.slug for n in NEWS[:2]] == ["zasto-je-stiglo", "arhiv-tendera"]


def test_new_items_are_dated_2026_10_26_and_link_as_expected():
    assert NEWS_BY_SLUG["zasto-je-stiglo"].link == "/app/feed"
    assert NEWS_BY_SLUG["arhiv-tendera"].link == "/plans"
    for slug in _NEW:
        assert NEWS_BY_SLUG[slug].published == date(2026, 10, 26), slug


def test_new_items_have_all_languages_and_two_paragraphs():
    for slug in _NEW:
        item = NEWS_BY_SLUG[slug]
        for lang in ("sr", "en", "ru"):
            assert item.title[lang].strip(), (slug, lang)
            assert item.link_label[lang].strip(), (slug, lang)
            assert len(item.body[lang]) == 2, (slug, lang)
            assert all(p.strip() for p in item.body[lang]), (slug, lang)


def test_why_matched_item_quotes_the_catalog_label_exactly():
    # The labels are the exact words of the card catalog (COMMON[lang]["why_matched"]).
    body = NEWS_BY_SLUG["zasto-je-stiglo"].body
    assert any("Podudaranje" in p for p in body["sr"])
    assert any("Matched" in p for p in body["en"])
    assert any("Совпало" in p for p in body["ru"])


def test_archive_item_windows_match_the_plan_catalog():
    # The windows - from the plan catalog: Free 4 months, Pro (and trial) 12 months, Business/Enterprise - the whole archive.
    assert get_plan("free").archive_months == 4
    assert get_plan("pro").archive_months == 12
    assert get_plan("business").archive_months is None
    assert get_plan("enterprise").archive_months is None
    body = NEWS_BY_SLUG["arhiv-tendera"].body
    assert any("4 месяца" in p for p in body["ru"])
    assert any("12 месяцев" in p for p in body["ru"])
    assert any("4 meseca" in p for p in body["sr"])
    assert any("12 meseci" in p for p in body["sr"])


# --- render: /novosti and the cards return 200, the news of 26.10 on top ------------

_TITLES = {
    "zasto-je-stiglo": {
        "sr": "Zašto je tender stigao",
        "en": "Why a tender reached you",
        "ru": "Почему тендер попал в ленту",
    },
    "arhiv-tendera": {
        "sr": "Arhiv zatvorenih tendera po planu",
        "en": "Archive of closed tenders by plan",
        "ru": "Архив закрытых тендеров по тарифу",
    },
}


@pytest.fixture
def public_client():
    fs = FakeSession(results=[])
    app.dependency_overrides[deps.get_session_factory] = lambda: make_session_factory(
        fs
    )
    app.dependency_overrides[deps.get_optional_session] = lambda: None
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("lang", ["sr", "en", "ru"])
def test_list_renders_new_items_on_top(public_client, lang):
    r = public_client.get(f"/novosti?lang={lang}")
    assert r.status_code == 200
    z = r.text.index('href="/novosti/zasto-je-stiglo"')
    a = r.text.index('href="/novosti/arhiv-tendera"')
    p = r.text.index('href="/novosti/pretraga-po-broju"')
    assert z < a < p


@pytest.mark.parametrize("slug", ["zasto-je-stiglo", "arhiv-tendera"])
@pytest.mark.parametrize("lang", ["sr", "en", "ru"])
def test_detail_renders_title_in_each_language(public_client, slug, lang):
    r = public_client.get(f"/novosti/{slug}?lang={lang}")
    assert r.status_code == 200
    assert _TITLES[slug][lang] in r.text
