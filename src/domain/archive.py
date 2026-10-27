"""Tender archive by plan (owner decision 22.10.2026).

Archive window = how many months back from "now" the card/list/search show a tender
in full; older ones get a teaser (title, buyer, dates) with a link to /plans.

Tender age (owner rule, owner 23.10): ``deadline_at``, otherwise ``published_at``, otherwise
``first_seen_at``; all three NULL -> the tender is ARCHIVED. 35891 jnportal rows have
no deadline and no publication date (one-off import 2026-06-03) - for them
``first_seen_at`` is the only age we have, so they stay visible to Pro/trial and hide
from Free (their age is ~4.7 months). Before 23.10 they were hidden for everyone.

    archived <=> COALESCE(deadline_at, published_at, first_seen_at) < now() - window
                 OR  all three NULL

ONE predicate in two forms (SQL and Python), pinned by a shared boundary test. The age
expression :data:`AGE_EXPR` matches index ``ix_tn_age`` (migration 0060) - change only
together with the migration (the index is not deployed yet, so 0060 is edited, not 0061).

The window per plan is the catalog flag ``Plan.archive_months``
(``src/plans/catalog.py``); the /plans storefront reads the same flag. Tariff axes are
not mixed: this is neither ``_TIER_LIMITS`` (AI) nor ``analytics_gate`` (analytics,
behaviour unchanged).

Who gets which window - :func:`archive_window_months`:
  * anonymous, Free (lite/starter) -> 4; Pro -> 12; Business/Enterprise -> full archive;
  * trial = Pro rights (12) via ``effective_tier``;
  * frozen (``access_until`` expired) -> the window of its OWN tier (owner 23.10): the
    freeze does not downgrade the archive; delivery/AI/analytics are frozen elsewhere;
  * the "Archive and analytics" add-on (``tenants.archive_addon``) -> full archive,
    also when frozen.
"""

from __future__ import annotations

import calendar
from datetime import datetime, timezone

from src.domain.tiers import effective_tier
from src.plans.catalog import get_plan, tier_to_plan_key


def _age(alias: str = "") -> str:
    """SQL age expression with an optional table alias (``tn.``)."""
    a = f"{alias}." if alias else ""
    return f"COALESCE({a}deadline_at, {a}published_at, {a}first_seen_at)"


# SQL age expression (same as index ``ix_tn_age``, migration 0060).
AGE_EXPR = _age()


def archive_window_months(
    status: str | None,
    tier: str | None,
    access_until: datetime | None,
    archive_addon: bool,
    now: datetime,
) -> int | None:
    """Archive window in months for a subscriber; ``None`` = full archive."""
    # Freezing does not change the window (owner 23.10): the tier's own window applies, as for active access.
    if archive_addon:
        return None
    plan = get_plan(tier_to_plan_key(effective_tier(status, tier)))
    return plan.archive_months if plan is not None else anonymous_window_months()


def anonymous_window_months() -> int | None:
    """Anonymous window = Free window."""
    plan = get_plan("free")
    return plan.archive_months if plan is not None else None


def _checked(months: int) -> int:
    # The number goes into SQL as a literal (the index needs a constant interval),
    # so it must be a strict int, never a str.
    if isinstance(months, bool) or not isinstance(months, int) or months <= 0:
        raise ValueError(f"archive months must be a positive int, got {months!r}")
    return months


def sql_is_archived(months: int | None, alias: str = "") -> str:
    """SQL: tender is archived for window ``months`` (``None`` -> ``FALSE``)."""
    if months is None:
        return "FALSE"
    age = _age(alias)
    return f"({age} IS NULL OR {age} < now() - interval '{_checked(months)} months')"


def sql_not_archived(months: int | None, alias: str = "") -> str:
    """SQL: tender is shown in full (``None`` -> ``TRUE``). Both dates NULL -> hidden."""
    if months is None:
        return "TRUE"
    age = _age(alias)
    return f"({age} >= now() - interval '{_checked(months)} months')"


def _minus_months(now: datetime, months: int) -> datetime:
    total = now.year * 12 + (now.month - 1) - months
    year, month = divmod(total, 12)
    month += 1
    day = min(now.day, calendar.monthrange(year, month)[1])
    return now.replace(year=year, month=month, day=day)


def is_archived(
    deadline_at: datetime | None,
    published_at: datetime | None,
    first_seen_at: datetime | None,
    now: datetime,
    months: int | None,
) -> bool:
    """Python mirror of :func:`sql_is_archived` (naive -> UTC; exactly at the window edge = shown)."""
    if months is None:
        return False
    ref = next(
        (d for d in (deadline_at, published_at, first_seen_at) if d is not None), None
    )
    if ref is None:
        return True
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return ref < _minus_months(now, _checked(months))
