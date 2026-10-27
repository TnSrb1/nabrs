"""The archive by plan (owner 22.10): the age predicate, the windows, the invariance of the analytics gates.

The expectations are LITERALS (dates, months, gate codes), not through the same table of windows.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.api.cabinet.analitika_service import analytics_gate
from src.api.cabinet.customer_analytics_service import narucilac_gate
from src.domain.archive import (
    anonymous_window_months,
    archive_window_months,
    is_archived,
    sql_is_archived,
    sql_not_archived,
)

NOW = datetime(2026, 10, 22, 12, 0, tzinfo=timezone.utc)
FUTURE = NOW + timedelta(days=5)
PAST = NOW - timedelta(days=1)


def _d(y, m, d, h=0):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


# --- age predicate ------------------------------------------------------ #


@pytest.mark.parametrize(
    "deadline, published, months, expected, first_seen",
    [
        # 4-month window: threshold = 2026-06-22 12:00 UTC; exactly at the threshold - still visible
        (_d(2026, 6, 21), None, 4, True, None),
        (_d(2026, 6, 22, 12), None, 4, False, None),
        (_d(2026, 6, 23), None, 4, False, None),
        # 12-month window: threshold = 2025-10-22 12:00
        (_d(2025, 10, 22), None, 12, True, None),
        (_d(2025, 10, 23), None, 12, False, None),
        # no deadline → age = published_at
        (None, _d(2020, 5, 1), 4, True, None),
        (None, _d(2026, 9, 1), 4, False, None),
        # no deadline and no publication (one-off jnportal import, owner 23.10) → age = first_seen_at
        (
            None,
            None,
            4,
            True,
            _d(2026, 5, 22),
        ),  # first_seen 5 months ago: Free - in the archive
        (None, None, 12, False, _d(2026, 5, 22)),  # Pro - visible
        (None, None, None, False, _d(2026, 5, 22)),  # no window - visible
        # all three NULL → the archive under any finite window
        (None, None, 4, True, None),
        (None, None, 12, True, None),
        # the deadline outranks published: a fresh deadline with an old publication - visible
        (_d(2026, 12, 1), _d(2020, 1, 1), 4, False, None),
        # and vice versa: an old deadline with a fresh publication - the archive
        (_d(2026, 1, 1), _d(2026, 10, 1), 4, True, None),
        # without a window (Business/Enterprise/add-on) there is no archive, even with both NULL
        (None, None, None, False, None),
        (_d(2015, 1, 1), None, None, False, None),
    ],
)
def test_is_archived_literals(deadline, published, months, expected, first_seen):
    assert is_archived(deadline, published, first_seen, NOW, months) is expected


def test_is_archived_naive_datetimes_are_utc():
    assert is_archived(datetime(2026, 6, 21), None, None, NOW, 4) is True
    assert is_archived(datetime(2026, 6, 23), None, None, NOW, 4) is False


def test_month_subtraction_clamps_day():
    # 31 October − 4 months = 30 June (June has no 31st)
    now = _d(2026, 10, 31, 12)
    assert is_archived(_d(2026, 6, 30, 11), None, None, now, 4) is True
    assert is_archived(_d(2026, 6, 30, 13), None, None, now, 4) is False


@pytest.mark.parametrize("bad", [0, -1, True, "4", 4.0])
def test_window_must_be_positive_int(bad):
    with pytest.raises(ValueError):
        sql_is_archived(bad)
    with pytest.raises(ValueError):
        is_archived(_d(2026, 1, 1), None, None, NOW, bad)


def test_sql_forms_literal_shape():
    assert sql_is_archived(None) == "FALSE"
    assert sql_not_archived(None) == "TRUE"
    assert sql_is_archived(4) == (
        "(COALESCE(deadline_at, published_at, first_seen_at) IS NULL OR "
        "COALESCE(deadline_at, published_at, first_seen_at) < now() - interval '4 months')"
    )
    assert sql_not_archived(12, "tn") == (
        "(COALESCE(tn.deadline_at, tn.published_at, tn.first_seen_at) "
        ">= now() - interval '12 months')"
    )


# --- window by plan -------------------------------------------------------- #


@pytest.mark.parametrize(
    "status, tier, addon, au, expected",
    [
        ("active", "lite", False, FUTURE, 4),
        ("active", "starter", False, FUTURE, 4),
        ("active", None, False, FUTURE, 4),
        ("active", "pro", False, FUTURE, 12),
        ("trial", "lite", False, FUTURE, 12),  # trial = Pro rights
        ("trial", "pro", False, FUTURE, 12),
        ("active", "business", False, FUTURE, None),
        ("active", "enterprise", False, FUTURE, None),
        ("active", "lite", True, FUTURE, None),  # the add-on lifts the window
        ("active", "pro", True, FUTURE, None),
        ("trial", "lite", True, FUTURE, None),
        # frozen → the window of ITS OWN plan (owner 23.10): Pro is not lowered to Free;
        # Business and the add-on lift the window even when frozen
        ("active", "lite", False, PAST, 4),
        ("active", "pro", False, PAST, 12),
        ("trial", "lite", False, PAST, 12),
        ("active", "business", False, PAST, None),
        ("active", "pro", True, PAST, None),
        # access_until is not set - not frozen
        ("active", "pro", False, None, 12),
    ],
)
def test_archive_window_matrix(status, tier, addon, au, expected):
    assert archive_window_months(status, tier, au, addon, NOW) == expected


def test_migration_index_uses_age_expr_verbatim():
    # The ix_tn_age index and the predicate read one expression: a divergence = the index is not used.
    from pathlib import Path

    from src.domain.archive import AGE_EXPR

    migration = Path("alembic/versions/0060_archive_addon.py").read_text(
        encoding="utf-8"
    )
    assert "((COALESCE(deadline_at, published_at, first_seen_at)))" in migration
    assert AGE_EXPR == "COALESCE(deadline_at, published_at, first_seen_at)"


def test_anonymous_window_is_free_window():
    assert anonymous_window_months() == 4


# --- analytics: the gates of the existing plans have NOT changed ------------------- #
# Literals taken from origin/main (aa75f17c) by the same call: see TESTING_archive-tiers.md.

_ANALYTICS_BEFORE = {
    ("active", "lite"): ("gate_business", "gate_pro"),
    ("active", "starter"): ("gate_business", "gate_pro"),
    ("active", "pro"): ("gate_business", None),
    ("active", "business"): (None, None),
    ("active", "enterprise"): (None, None),
    ("trial", "lite"): (None, None),  # owner 10.10: trial sees analytics
    ("trial", "starter"): (None, None),
    ("trial", "pro"): (None, None),
    ("trial", "business"): (None, None),
    ("trial", "enterprise"): (None, None),
}


@pytest.mark.parametrize("key", sorted(_ANALYTICS_BEFORE))
def test_analytics_gates_unchanged_without_addon(key):
    status, tier = key
    want_analytics, want_narucilac = _ANALYTICS_BEFORE[key]
    assert analytics_gate(status, tier, FUTURE, NOW) == want_analytics
    assert narucilac_gate(status, tier, FUTURE, NOW) == want_narucilac
    # explicit archive_addon=False - the same answer
    assert analytics_gate(status, tier, FUTURE, NOW, archive_addon=False) == (
        want_analytics
    )
    # freeze is still first
    assert analytics_gate(status, tier, PAST, NOW) == "frozen"
    assert narucilac_gate(status, tier, PAST, NOW) == "frozen"


@pytest.mark.parametrize("tier", ["lite", "starter", "pro", "business", "enterprise"])
def test_addon_opens_analytics_but_not_when_frozen(tier):
    assert analytics_gate("active", tier, FUTURE, NOW, archive_addon=True) is None
    assert narucilac_gate("active", tier, FUTURE, NOW, archive_addon=True) is None
    assert analytics_gate("active", tier, PAST, NOW, archive_addon=True) == "frozen"
    assert narucilac_gate("active", tier, PAST, NOW, archive_addon=True) == "frozen"
