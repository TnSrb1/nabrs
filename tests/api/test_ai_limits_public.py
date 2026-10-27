"""Public honesty about AI analysis (owner 21.10.2026): /help "What the AI reads" and the home page numbers.

The showcase text is assembled by substitution from code constants. The expectations here are LITERALS
from fact (production 21.10.2026, ``_MAX_FILES`` and ``_TIER_LIMITS``): if a limit changes,
the test turns red and the showcase must be updated together with the code — that is the point.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.api import deps
from src.api.main import app
from src.api.public import routes_public
from src.api.public.sources_view import SourcesView
from tests.api.conftest import FakeSession


def teardown_function():
    app.dependency_overrides.clear()


def _client(monkeypatch) -> TestClient:
    async def fake_view(_db):
        return SourcesView()

    monkeypatch.setattr(routes_public, "get_sources_view", fake_view)
    app.dependency_overrides[deps.get_session_factory] = lambda: FakeSession
    app.dependency_overrides[deps.get_optional_session] = lambda: None
    return TestClient(app, follow_redirects=False)


def _ai_reads_section(html: str) -> str:
    start = html.index('id="ai-reads"')
    return html[start : html.index("</section>", start)]


# --------------------------------------------------------------------------- #
#  /help → "What the AI reads"
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "lang,literal",
    [
        # "12" as a bare number will not do: it also matches "12 000" (the translation limit)
        ("sr", "Čitamo do 30 fajlova po tenderu"),
        ("ru", "Читаем до 30 файлов на тендер"),
        ("en", "We read up to 30 files per tender"),
    ],
)
def test_help_ai_reads_states_file_limit_and_skipped_formats(
    monkeypatch, lang, literal
):
    section = _ai_reads_section(_client(monkeypatch).get(f"/help?lang={lang}").text)
    # _MAX_FILES = 30 (src/parsers/jnportal/documents_fetch.py:55)
    assert literal in section
    # _NO_DOWNLOAD_EXT: archives and tif scans are not downloaded
    assert ".rar" in section
    assert ".tif" in section


@pytest.mark.parametrize("lang", ["sr", "ru", "en"])
def test_help_ai_reads_has_no_placeholder_leak(monkeypatch, lang):
    html = _client(monkeypatch).get(f"/help?lang={lang}").text
    assert "{ai_" not in html


# --------------------------------------------------------------------------- #
#  Home page: separate limits for quick and deep analyses
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "lang,literal",
    [
        # Pro: quick 400 / deep 10; Business: quick 1500 / deep 50 (src/ai/usage.py _TIER_LIMITS)
        ("sr", "Uključeno u Pro: 400 brzih AI-analiza mesečno i 10 dubinskih"),
        ("ru", "Входит в Pro: 400 быстрых AI-разборов в месяц и 10 глубоких"),
        ("en", "Included in Pro: 400 quick AI reviews a month and 10 deep ones"),
    ],
)
def test_landing_ai_included_names_quick_and_deep_limits(monkeypatch, lang, literal):
    html = _client(monkeypatch).get(f"/?lang={lang}").text
    assert literal in html
    assert "{ai_" not in html
