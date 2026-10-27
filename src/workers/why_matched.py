"""Right-hand part of the "Matched" line: one shared place for the web feed, Telegram and e-mail.

The first docstring line gets into docs/CODE_MAP.md, and the showcase snapshot translates
the Russian in it (TM, issue #819) - that is why the summary is in English here.

A pure function over :class:`src.workers.matching.MatchReason`: no DB and no i18n.
The label ("Matched" / "Podudaranje" / "Matched") is added by the calling layer according to the
recipient's language; here only a value of the form ``gips, beton · CPV 45421000``.

It lives SEPARATELY from ``adapters/base.py``, so that the web feed imports the logic
without dragging the delivery channels along (letter i18n, parsers, time zones).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.workers.matching import MatchReason

# Limits of the “Why this tender is for you” row: beyond them — “+N”, the card does not bloat.
WHY_MAX_WORDS = 3
WHY_MAX_CPV = 2


def _capped(items: Sequence[str], limit: int) -> str:
    """“a, b, c +N”: the first ``limit`` values and the counter of the remainder."""
    rest = len(items) - limit
    shown = ", ".join(items[:limit])
    return f"{shown} +{rest}" if rest > 0 else shown


def why_matched_value(reason: MatchReason) -> str | None:
    """The value of the "Matched" line or ``None`` if there is no reason.

    ``None`` - when there are neither words nor CPV (match_all or region only): the line
    is not shown. Words - originals from the template, codes - from the tender; they are not translated.
    Escaping - on the channel/template side.
    """
    parts: list[str] = []
    if reason.matched_keywords:
        parts.append(_capped(reason.matched_keywords, WHY_MAX_WORDS))
    if reason.matched_tender_cpv:
        parts.append("CPV " + _capped(reason.matched_tender_cpv, WHY_MAX_CPV))
    if not parts:
        return None
    return " · ".join(parts)
