"""AI analysis coverage: "Read K of M files; unread: …" (cabinet and bot)."""

from __future__ import annotations

import pytest

from src.ai.coverage import build_coverage, coverage_line
from src.ai.stepwise import limit_files
from src.api.cabinet.i18n import cabinet_context_for_lang
from src.api.templating import templates
from src.bots.requirements_render import render_coverage


def _text(docs, limit=None):
    """Concatenated text: a ``###`` block for each readable (ok) file; limit - as limit_files."""
    ok = [d["name"] for d in docs if d.get("extracted") == "ok"]
    full = "Uvod.\n\n" + "\n\n".join(f"### {n}\nSadrzaj {n}" for n in ok)
    return full, limit_files(full, limit)


def _cov(docs, limit):
    full, sent = _text(docs, limit)
    return build_coverage(docs, limit, full, sent)


DOCS = [
    {"name": "a.pdf", "extracted": "ok"},
    {"name": "b.pdf", "extracted": "ok"},
    {"name": "scan.tif", "extracted": "needs_ocr"},
    {"name": "x.exe", "extracted": "unsupported"},
]


def test_build_coverage_statuses():
    cov = _cov(DOCS, None)
    assert cov["total"] == 4 and cov["read"] == 2
    assert cov["unread"] == [
        {"name": "scan.tif", "status": "needs_ocr"},
        {"name": "x.exe", "status": "unsupported"},
    ]


def test_build_coverage_file_limit():
    cov = _cov(DOCS, 1)
    assert cov["read"] == 1
    assert cov["unread"][0] == {"name": "b.pdf", "status": "limit"}


def test_build_coverage_no_documents():
    assert build_coverage(None, 12, "Samo kartica.", "Samo kartica.")["total"] == 0
    assert build_coverage([], 12, "", "")["total"] == 0


def test_unread_list_is_capped():
    docs = [{"name": f"f{i}", "extracted": "error"} for i in range(8)]
    cov = build_coverage(docs, None, "", "")
    assert len(cov["unread"]) == 5 and cov["unread_more"] == 3


def _ru(key):
    return {
        "line": "Прочитано {read} из {total} файлов",
        "unread": "не прочитаны: {names}",
        "none": "нет документации",
        "more": "и ещё {n}",
        "st_needs_ocr": "скан",
        "st_unsupported": "формат",
        "st_limit": "лимит",
        "st_error": "ошибка",
    }[key]


def test_coverage_line_literal():
    line = coverage_line(_cov(DOCS, None), _ru)
    assert (
        line == "Прочитано 2 из 4 файлов; не прочитаны: scan.tif (скан), x.exe (формат)"
    )


def test_coverage_line_none_and_missing():
    assert coverage_line(build_coverage([], None, "", ""), _ru) == "нет документации"
    assert coverage_line(None, _ru) is None  # cache record before coverage


def test_bot_render_all_locales():
    out = {"coverage": _cov(DOCS, None)}
    assert "Прочитано 2 из 4 файлов" in render_coverage(out, "ru")
    assert "Pročitano 2 od 4 fajlova" in render_coverage(out, "sr")
    assert "Read 2 of 4 files" in render_coverage(out, "en")
    assert "scan.tif (scan without text)" in render_coverage(out, "en")
    assert render_coverage({}, "ru") is None


def test_bot_render_no_docs_message():
    out = {"coverage": build_coverage(None, 12, "Samo kartica.", "Samo kartica.")}
    assert "документации у источника нет" in render_coverage(out, "ru")


_TEMPLATE = (
    '{% from "_ai_artifact.html" import render with context %}'
    "{{ render(level, output) }}"
)
_CHECKLIST = {
    "documents": [{"title": "Doc", "mandatory": True}],
    "deadlines": [],
    "disqualification_risks": [],
    "summary": "",
}


def _web(lang, coverage):
    t = cabinet_context_for_lang(lang)["t"]
    out = dict(_CHECKLIST, **({"coverage": coverage} if coverage else {}))
    return templates.env.from_string(_TEMPLATE).render(
        level="checklist", output=out, t=t, lang=lang
    )


@pytest.mark.parametrize(
    "lang,expected",
    [
        ("sr", "Pročitano 2 od 4 fajlova"),
        ("ru", "Прочитано 2 из 4 файлов"),
        ("en", "Read 2 of 4 files"),
    ],
)
def test_cabinet_render_all_locales(lang, expected):
    html = _web(lang, _cov(DOCS, None))
    assert expected in html and "scan.tif" in html
    assert html.count("data-ai-coverage") == 1


def test_cabinet_no_documents_message_and_old_cache():
    assert "документации у источника нет" in _web(
        "ru", build_coverage(None, 12, "Samo kartica.", "Samo kartica.")
    )
    assert "data-ai-coverage" not in _web("ru", None)  # cache without coverage
