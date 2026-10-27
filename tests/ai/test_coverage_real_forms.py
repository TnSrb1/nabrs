"""AI analysis coverage on REAL production data forms (measurement 22.10.2026).

Goes through ``analyze_for_tenant`` (like the three call sites), the expectations are literals
from the fact, not through ``coverage_line``/``t()`` of the code under test.
Forms: BiH (a list record without ``extracted``, no ``###`` blocks in the description - the PDF
notice does not get into the text); jnportal with an empty list but ``###`` blocks;
jnportal with a text longer than 50k (the regular mode cuts it in ``prompts.cap_description``).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.ai import stepwise
from src.ai.client import AnalysisRequest, AnalysisResult
from src.bots.requirements_render import render_coverage

BIH_DOCS = [
    {
        "url": "https://docs.src-ejn.example.invalid/x/00000000.pdf",
        "kind": "notice_pdf",
        "title": "Obavještenje o nabavci",
    }
]
BIH_TEXT = "Predmet nabavke: usluge čišćenja. Rok isporuke 30 dana."


class _Session:
    def __init__(self, tier="pro"):
        self.row = SimpleNamespace(
            ai_stepwise=None, ai_max_files=None, tier=tier, status="active"
        )

    async def execute(self, statement, params=None):
        row = self.row

        class _R:
            def first(self_inner):
                return row

        return _R()


async def _coverage_line(monkeypatch, text, documents, locale="ru"):
    monkeypatch.setenv("AI_STEPWISE", "off")

    async def fake_analyze_tender(client, request, **kw):
        return AnalysisResult({}, "m", 0, 0, 0, 0.0)

    monkeypatch.setattr(stepwise, "analyze_tender", fake_analyze_tender)
    req = AnalysisRequest(level="deep", title="T", description=text)
    res = await stepwise.analyze_for_tenant(
        _Session(), "tid", object(), req, record_spend=None, documents=documents
    )
    rendered = render_coverage(res.output, locale)
    assert rendered.startswith("📎 <i>") and rendered.endswith("</i>")
    return rendered[len("📎 <i>") : -len("</i>")], res.output["coverage"]


def _blocks(n, size):
    return "Uvod.\n\n" + "\n\n".join(
        f"### dok{i}.pdf\n" + "x" * size for i in range(1, n + 1)
    )


@pytest.mark.asyncio
async def test_bih_notice_pdf_is_not_reported_as_read_error(monkeypatch):
    line, _ = await _coverage_line(monkeypatch, BIH_TEXT, BIH_DOCS)
    assert line == (
        "Разбор по карточке тендера: файлы источника (1) в разбор не передаются."
    )


@pytest.mark.asyncio
async def test_empty_listing_with_blocks_counts_blocks(monkeypatch):
    line, cov = await _coverage_line(monkeypatch, _blocks(3, 100), [])
    assert line == "Прочитано 3 из 3 файлов"
    assert cov["total"] == 3 and cov["read"] == 3


@pytest.mark.asyncio
async def test_text_over_50k_counts_whole_blocks_only(monkeypatch):
    docs = [{"name": f"dok{i}.pdf", "extracted": "ok"} for i in range(1, 13)]
    line, cov = await _coverage_line(monkeypatch, _blocks(12, 6000), docs)
    assert cov["read"] == 8 and cov["total"] == 12
    assert line == (
        "Прочитано 8 из 12 файлов; частично: 1; не прочитаны: "
        "dok10.pdf (не поместился в текст разбора), "
        "dok11.pdf (не поместился в текст разбора), "
        "dok12.pdf (не поместился в текст разбора)"
    )
