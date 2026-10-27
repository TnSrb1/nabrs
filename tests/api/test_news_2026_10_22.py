"""Three news items from 22.10.2026 (search by number, "Save", "What the AI reads").

The expectations are LITERALS from the fact (slug, date, link), not through ``NEWS``.
The limit numbers are checked against the connector constants: the text must not diverge from the code.
"""

from datetime import date

from src.api.public.ai_limits import ai_limits_values
from src.api.public.news import NEWS, NEWS_BY_SLUG

_NEW = ("pretraga-po-broju", "sacuvaj-sa-portala", "sta-cita-ai")


def test_three_items_of_22_10_head_the_list_with_literal_slugs():
    assert [n.slug for n in NEWS[2:5]] == [
        "pretraga-po-broju",
        "sacuvaj-sa-portala",
        "sta-cita-ai",
    ]


def test_new_items_are_dated_2026_10_22_and_link_as_expected():
    assert NEWS_BY_SLUG["pretraga-po-broju"].link == "/tenderi"
    assert NEWS_BY_SLUG["sacuvaj-sa-portala"].link == "/tenderi"
    assert NEWS_BY_SLUG["sta-cita-ai"].link == "/help#ai-reads"
    for slug in _NEW:
        assert NEWS_BY_SLUG[slug].published == date(2026, 10, 22), slug


def test_new_items_have_all_languages_and_two_paragraphs():
    for slug in _NEW:
        item = NEWS_BY_SLUG[slug]
        for lang in ("sr", "en", "ru"):
            assert item.title[lang].strip(), (slug, lang)
            assert item.link_label[lang].strip(), (slug, lang)
            assert len(item.body[lang]) == 2, (slug, lang)
            assert all(p.strip() for p in item.body[lang]), (slug, lang)


def test_text_rules_no_em_dash_in_en_and_sr_is_latin():
    for slug in _NEW:
        item = NEWS_BY_SLUG[slug]
        for p in item.body["en"] + (item.title["en"],):
            assert "—" not in p, (slug, p)
        for p in item.body["sr"] + (item.title["sr"],):
            assert not any("Ѐ" <= ch <= "ӿ" for ch in p), (slug, p)


def test_ai_limits_text_matches_code_constants():
    # The numbers - from the public mirror of the connector constants (tests/parsers/test_jnportal_ai_limits_mirror.py
    # it keeps the mirror equal to documents_fetch). The connector is not imported here: it is outside the showcase snapshot.
    values = ai_limits_values()
    body = " ".join(NEWS_BY_SLUG["sta-cita-ai"].body["en"])
    assert values["ai_files"] in body
    assert values["ai_file_mb"] in body
    assert values["ai_chars"] in body
