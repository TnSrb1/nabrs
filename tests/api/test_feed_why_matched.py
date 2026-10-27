"""The line "Matched: gips · CPV 45421000" on the card of the web feed /app/feed.

The reason is computed by THE SAME functions as for Telegram/e-mail, so here
the expectations are literals from the fact (template word ``gips``, tender CPV ``45421000``),
not through ``t()``/``why_matched_value``: otherwise the test is tautological.

We check:
- (a) profile word + tender CPV → ``gips · CPV 45421000``;
- (b) profile without words and CPV → ``None``, there is no line on the card;
- (c) English tender: a word only in the description does not count (title only);
- (d) card render: the line with the label is present with a reason and absent with ``None``;
- assembly of the selection rows (``_rows_to_items``): the reason gets into FeedItem.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.api.cabinet import feed_service
from src.i18n_common import COMMON
from tests.api.test_also_on_cabinet import _item, _render

_PROFILE_CPV = {"include": [{"system_code": "CPV", "code": "45*"}]}
_TENDER_CPV = [{"scheme": "CPV", "code": "45421000", "label": "Радови на столарији"}]
_SENT = datetime(2026, 10, 26, 9, 0, tzinfo=timezone.utc)


def _profile(**over):
    """A row of the feed selection (serves both the profile and source_key)."""
    base = dict(
        profile_keywords_include=[{"all_of": ["gips"]}],
        profile_keywords_exclude=None,
        profile_keyword_dict=False,
        profile_classifications=_PROFILE_CPV,
        source_key="jnportal",
    )
    base.update(over)
    return _feed_row(**base)


def _tender(**over):
    base = dict(
        title_normalized="gips radovi na stolariji",
        description_normalized="",
        language="sr",
        classifications=_TENDER_CPV,
    )
    base.update(over)
    return SimpleNamespace(**base)


# (a) template word + tender CPV --------------------------------------------


def test_why_matched_keyword_and_cpv():
    value = feed_service._why_matched_of(_profile(), _tender())
    assert value == "gips · CPV 45421000"


# (b) neither words nor CPV (match_all) ----------------------------------------


def test_why_matched_none_without_keywords_or_cpv():
    value = feed_service._why_matched_of(
        _profile(profile_keywords_include=None, profile_classifications=None),
        _tender(),
    )
    assert value is None


def test_why_matched_none_when_tender_row_missing():
    assert feed_service._why_matched_of(_profile(), None) is None


# (c) English tender: the description does not take part ------------------------------


def test_english_tender_matches_title_only():
    # a word only in the description - not matched
    only_description = _tender(
        language="en",
        title_normalized="construction works",
        description_normalized="gips panels for the facade",
        classifications=None,
    )
    row = _profile(profile_classifications=None)
    assert feed_service._why_matched_of(row, only_description) is None
    # the same word in the title - matched
    in_title = _tender(
        language="en",
        title_normalized="gips panels supply",
        description_normalized="",
        classifications=None,
    )
    assert feed_service._why_matched_of(row, in_title) == "gips"


# (d) card render --------------------------------------------------------


@pytest.mark.parametrize(
    ("lang", "label"),
    [("ru", "Совпало"), ("sr", "Podudaranje"), ("en", "Matched")],
)
def test_card_shows_why_matched_line(lang, label):
    html = _render(
        "_feed_card.html",
        _item(why_matched="gips · CPV 45421000", sent_at=_SENT),
        lang,
    )
    assert f'<p class="fd-card__customer">{label}: gips · CPV 45421000</p>' in html


def test_card_has_no_why_line_without_reason():
    html = _render("_feed_card.html", _item(why_matched=None, sent_at=_SENT), "ru")
    assert "Совпало:" not in html
    assert 'fd-card__customer">Совпало' not in html


def test_card_label_comes_from_common_catalog(monkeypatch):
    # The label - a key of the SHARED catalog (CARD_LABEL_KEYS), not a cabinet duplicate:
    # an edit of the shared line must reach the web card without a second edit.
    monkeypatch.setitem(COMMON["ru"], "why_matched", "ПРОВЕРКА-МЕТКИ")
    html = _render("_feed_card.html", _item(why_matched="gips", sent_at=_SENT), "ru")
    assert "ПРОВЕРКА-МЕТКИ: gips" in html


def test_card_escapes_why_matched_value():
    # A word from the profile is user input: it is escaped, there is no raw tag.
    html = _render(
        "_feed_card.html",
        _item(why_matched="<script>x</script>", sent_at=_SENT),
        "ru",
    )
    assert "&lt;script&gt;x&lt;/script&gt;" in html
    assert "<script>x" not in html


# assembly of the selection ------------------------------------------------------------


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _TextDB:
    """Session fake: on a tender-text query it returns the prepared rows."""

    def __init__(self, text_rows):
        self._text_rows = text_rows
        self.statements = []

    async def execute(self, statement, params=None):
        self.statements.append(str(statement))
        return _Result(self._text_rows)


def _feed_row(**over):
    base = dict(
        tender_id="11111111-1111-1111-1111-111111111111",
        profile_id="22222222-2222-2222-2222-222222222222",
        sent_at=_SENT,
        title="Набавка гипса",
        customer_name=None,
        deadline_at=None,
        source_key="jnportal",
        tender_url=None,
        source_label=None,
        profile_name="Гипс",
        ai_level=None,
        delivered_ai_level=None,
        has_bid_verdict=False,
        has_checklist=False,
        has_draft=False,
        outbox_id=1,
        amount_eur=None,
        published_at=None,
        canonical_confidence=None,
        also_on_n=0,
        capped=False,
        web_only=False,
        profile_keywords_include=[{"all_of": ["gips"]}],
        profile_keywords_exclude=None,
        profile_keyword_dict=False,
        profile_classifications=_PROFILE_CPV,
    )
    base.update(over)
    return SimpleNamespace(**base)


@pytest.mark.asyncio
async def test_rows_to_items_fills_why_matched_from_page_texts():
    row = _feed_row()
    db = _TextDB(
        [
            SimpleNamespace(
                tender_id=row.tender_id,
                title_normalized="gips radovi na stolariji",
                description_normalized="",
                language="sr",
                classifications=_TENDER_CPV,
            )
        ]
    )
    items = await feed_service._rows_to_items(db, [row])
    assert items[0].why_matched == "gips · CPV 45421000"
    # The description is pulled by a separate query, not in the general feed selection.
    assert "description_normalized" not in feed_service._FEED_SELECT_BODY
    assert "description_normalized" in db.statements[0]


@pytest.mark.asyncio
async def test_rows_to_items_without_texts_leaves_none():
    db = _TextDB([])
    items = await feed_service._rows_to_items(db, [_feed_row()])
    assert items[0].why_matched is None


@pytest.mark.asyncio
async def test_rows_to_items_empty_page_skips_text_query():
    db = _TextDB([])
    assert await feed_service._rows_to_items(db, []) == []
    assert db.statements == []
