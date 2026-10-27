"""AI analysis coverage: how much documentation the model actually received.

Coverage of the AI analysis - how many documentation files got into the text the model sees.
K is counted from THE SAME text that goes into the prompt (after :func:`src.ai.stepwise.limit_files`
and, in normal mode, after truncation by ``prompts.cap_description``): blocks ``### name``
(marker :data:`DOC_MARK` - one for ``limit_files``, Scout and coverage) that got in IN FULL;
a block cut at the boundary is counted separately (``partial``). Statuses from the list
``tenders_normalized.documents`` (``extracted``) are needed only for the label of unread files
and only if the record contains them: no ``extracted`` and no block - this is not a "read error".
The result goes into ``output["coverage"]`` and is rendered by the cabinet and the bot.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence

DOC_MARK = re.compile(r"(?m)^### (.*)$")
UNREAD_LIST_CAP = 5  # how many unread names to keep/show
STATUS_LIMIT = "limit"  # a readable file beyond the tenant's file ceiling
STATUS_CUT = "cut"  # block did not get into the prompt text (volume truncation)
STATUS_ABSENT = "absent"  # file is "ok" in the list, but there is no block in the text


def _blocks(text: str | None, sent_len: int) -> tuple[list[str], int, int]:
    """Names of ``###`` blocks of the text, the number of those that got in IN FULL into the first ``sent_len`` characters
    and the number of partially included ones (0 or 1)."""
    body = text or ""
    marks = list(DOC_MARK.finditer(body))
    names = [m.group(1).strip() or "—" for m in marks]
    whole = partial = 0
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        end = len(
            body[:end].rstrip()
        )  # limit_files cuts at the working boundary of a block
        if end <= sent_len:
            whole += 1
        elif m.start() < sent_len:
            partial += 1
    return names, whole, partial


def build_coverage(
    documents: Sequence[Mapping[str, Any]] | None,
    max_files: int | None,
    full_text: str | None,
    sent_text: str | None,
) -> dict[str, Any]:
    """``{"total","read","partial","card_only","unread":[{"name","status"}],"unread_more"}``.

    ``full_text`` - description before limits, ``sent_text`` - what the model receives.
    ``total`` - files in the list (no list - ``###`` blocks in the text). ``total == 0``
    - no documentation, analysis by card. ``card_only`` - the list exists, but there is not a single
    block in the text and no read statuses (source files are not passed to the analysis, e.g. BiH notice PDFs).
    """
    docs = [d or {} for d in (documents or [])]
    # We count on the FULL text: a truncated tail is visible only in comparison with what was given.
    full_names, whole, partial = _blocks(full_text, len((sent_text or "").rstrip()))
    if not docs:
        docs = [{"name": n, "extracted": "ok"} for n in full_names]
    total = len(docs)
    if total and not full_names and not any(d.get("extracted") for d in docs):
        return {
            "total": total,
            "read": 0,
            "partial": 0,
            "card_only": True,
            "unread": [],
            "unread_more": 0,
        }
    unread: list[dict[str, str]] = []
    ordinal = 0  # number of the readable file among ok / without status
    for d in docs:
        status = str(d.get("extracted") or "ok")
        name = str(d.get("name") or d.get("title") or "—")
        if status != "ok":
            unread.append({"name": name, "status": status})
            continue
        i, ordinal = ordinal, ordinal + 1
        if i < whole or (i == whole and partial):
            continue
        if i >= len(full_names):
            st = STATUS_ABSENT
        elif max_files and i >= max_files:
            st = STATUS_LIMIT
        else:
            st = STATUS_CUT
        unread.append({"name": name, "status": st})
    return {
        "total": total,
        "read": whole,
        "partial": partial,
        "card_only": False,
        "unread": unread[:UNREAD_LIST_CAP],
        "unread_more": max(len(unread) - UNREAD_LIST_CAP, 0),
    }


COVERAGE_STATUSES = (
    "skipped",
    "needs_ocr",
    "unsupported",
    "too_big",
    "error",
    STATUS_LIMIT,
    STATUS_CUT,
    STATUS_ABSENT,
)


def coverage_line(
    cov: Mapping[str, Any] | None, tr: Callable[[str], str]
) -> str | None:
    """Coverage line for the cabinet/bot; ``tr(suffix)`` - translation of a catalog key.

    Suffixes: ``line`` ({read},{total}), ``partial`` ({n}), ``card_only`` ({total}),
    ``unread`` ({names}), ``none``, ``more`` ({n}), ``st_<status>``. ``None`` - no coverage in the output (cache from before this function).
    """
    if not isinstance(cov, Mapping) or "total" not in cov:
        return None
    total = int(cov.get("total") or 0)
    if total == 0:
        return tr("none")
    if cov.get("card_only"):
        return tr("card_only").format(total=total)
    text = tr("line").format(read=int(cov.get("read") or 0), total=total)
    partial = int(cov.get("partial") or 0)
    if partial:
        text += "; " + tr("partial").format(n=partial)
    names: list[str] = []
    for u in cov.get("unread") or []:
        status = str(u.get("status") or "error")
        status = status if status in COVERAGE_STATUSES else "error"
        names.append(f"{u.get('name') or '—'} ({tr('st_' + status)})")
    more = int(cov.get("unread_more") or 0)
    if more:
        names.append(tr("more").format(n=more))
    if names:
        text += "; " + tr("unread").format(names=", ".join(names))
    return text
