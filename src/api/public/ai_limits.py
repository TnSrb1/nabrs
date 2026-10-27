"""AI-analysis figures for the public texts: /help «What the AI reads» and the homepage line.

Numbers come from code, not from translations: file and text limits (mirror of the jnportal
documents_fetch constants), formats, tier limits (src/ai/usage._TIER_LIMITS), trial demo,
prompt and translation caps. The list of sources with document text comes from the
capabilities.documents_text declaration (the same one /izvori shows). Translations hold {ai_*}
placeholders.
"""

from __future__ import annotations

from typing import Any

from src.ai.prompts import PROMPT_DESCRIPTION_MAX_CHARS
from src.ai.translation import _DESC_MAX_INPUT_CHARS
from src.ai.usage import TRIAL_AUTO_DEMO_LIMIT, _TIER_LIMITS
from src.parsers.capabilities import capabilities_by_key
from src.parsers.registry import load_all_adapters

PLACEHOLDER_PREFIX = "{ai_"

# Mirror of the jnportal connector constants. The public module does NOT import the connector:
# the showcase snapshot contains no connectors, and the import would break its build.
# The check against the originals is held by tests/api/test_ai_limits_public.py: a mismatch turns the test red.
_MAX_FILES = 30  # src/parsers/jnportal/documents_fetch.py: _MAX_FILES
_MAX_FILE_BYTES = 15_000_000  # documents_fetch.py: _MAX_FILE_BYTES
_MAX_TOTAL_CHARS = 300_000  # documents_fetch.py: _MAX_TOTAL_CHARS
_READ_FORMATS = (
    ".doc",
    ".docx",
    ".odt",
    ".pdf",
    ".rtf",
    ".txt",
    ".xls",
    ".xlsx",
    ".zip",
)
_NO_DOWNLOAD_FORMATS = (
    ".7z",
    ".rar",
    ".tif",
    ".tiff",
)  # documents_fetch.py: _NO_DOWNLOAD_EXT


def documented_source_keys() -> frozenset[str]:
    """Keys of the sources whose documentation text reaches the AI analysis."""
    return frozenset(
        k for k, caps in capabilities_by_key().items() if caps.documents_text
    )


def _documented_source_names() -> str:
    registry = load_all_adapters()
    return ", ".join(
        registry[key].source_name
        for key in sorted(documented_source_keys())
        if key in registry
    )


def _thousands(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def ai_limits_values() -> dict[str, str]:
    """Values of the ``{ai_*}`` placeholders (strings; substituted as is)."""
    pro = _TIER_LIMITS["pro"]
    business = _TIER_LIMITS["business"]
    return {
        "ai_files": str(_MAX_FILES),
        "ai_file_mb": str(_MAX_FILE_BYTES // 1_000_000),
        "ai_chars": _thousands(_MAX_TOTAL_CHARS),
        "ai_read_formats": ", ".join(_READ_FORMATS),
        "ai_skip_formats": ", ".join(_NO_DOWNLOAD_FORMATS),
        "ai_prompt_chars": _thousands(PROMPT_DESCRIPTION_MAX_CHARS),
        "ai_translate_chars": _thousands(_DESC_MAX_INPUT_CHARS),
        "ai_docs_sources": _documented_source_names(),
        # quick and standard are the same for Pro/Business: show quick (the fast analysis)
        "ai_quick_pro": str(pro["quick"]),
        "ai_deep_pro": str(pro["deep"]),
        "ai_quick_biz": str(business["quick"]),
        "ai_deep_biz": str(business["deep"]),
        "ai_demo": str(TRIAL_AUTO_DEMO_LIMIT),
    }


def fill_ai_limits(obj: Any) -> Any:
    """Substitute ``{ai_*}`` across the whole catalog structure (a copy, like ``fill_trial``)."""
    values = ai_limits_values()

    def _walk(o: Any) -> Any:
        if isinstance(o, str):
            if PLACEHOLDER_PREFIX not in o:
                return o
            for key, value in values.items():
                o = o.replace("{" + key + "}", value)
            return o
        if isinstance(o, dict):
            return {k: _walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [_walk(v) for v in o]
        if isinstance(o, tuple):
            return tuple(_walk(v) for v in o)
        return o

    return _walk(obj)
