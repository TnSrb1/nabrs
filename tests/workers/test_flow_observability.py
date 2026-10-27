"""Tests of the indicators of the observability of the flow/enrichment (Tests C/D, tmp/TASK_flow_observability.md).

The expectations are LITERALS from the fact/brief, not computed from the same constant/function that the code uses (``.claude/rules/tests-known-defects.md``: ``assert msg == build_msg(...)`` is always green and proves nothing).

The mutation check — in the docstring of each function below where it is applied; the summary of the mutations — TESTING_flow_observability.md §Mutations.
"""

from __future__ import annotations

import logging

import httpx
import pytest

from src.parsers.capabilities import SourceCapabilities
from src.workers.flow_observability import (
    CompletenessFacts,
    MIN_SAMPLE_FOR_COMPLETENESS_ALERT,
    DOCUMENTS_MAX_FILES,
    TENDER_FIXED_REQUEST_BUDGET,
    TENDER_REQUEST_CEILING,
    CompletenessCounts,
    FlowMetricsStore,
    PassRequestStats,
    RequestCounterHandler,
    amount_missing_threshold_pct,
    build_completeness_alerts,
    build_docs_lost_alert,
    build_rate_pass_log,
    check_tender_budget,
    tender_request_budget,
    classify_endpoint,
    deadline_missing_threshold_pct,
    description_missing_threshold_pct,
    docs_lost_count,
)


def _httpx_record(method: str, url: str, status: int) -> logging.LogRecord:
    """The same trick as tests/test_log_secrets.py — the real format of httpx."""
    return logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='HTTP Request: %s %s "%s %d %s"',
        args=(
            method,
            httpx.URL(url),
            "HTTP/1.1",
            status,
            "OK" if status < 400 else "ERR",
        ),
        exc_info=None,
    )


# --------------------------------------------------------------------------- #
#  The breakdown by endpoint (Indicator 1 — the literals of the facts of 12.09/20.09.2026)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://jnportal.src-ujn.example.invalid/GetDocument.ashx?id=1&accessToken=X",
            "GetDocument.ashx",
        ),
        (
            "https://jnportal.src-ujn.example.invalid/api/TenderPlanItemsAssociated/42",
            "TenderPlanItemsAssociated",
        ),
        (
            "https://jnportal.src-ujn.example.invalid/api/LotsTenderSpaceEO/42",
            "LotsTenderSpaceEO",
        ),
        (
            "https://jnportal.src-ujn.example.invalid/api/TenderNotices?filter=1",
            "TenderNotices",
        ),
        (
            "https://jnportal.src-ujn.example.invalid/api/documentControl/42",
            "documentControl",
        ),
        ("https://jnportal.src-ujn.example.invalid/tender-eo/12345", "/tender-eo/<id>"),
        ("https://jnportal.src-ujn.example.invalid/api/oglasi", "other"),
    ],
)
def test_classify_endpoint_matches_known_patterns(url: str, expected: str) -> None:
    assert classify_endpoint(url) == expected


# --------------------------------------------------------------------------- #
#  RequestCounterHandler — the count/classification/peak req/s
# --------------------------------------------------------------------------- #
def test_request_counter_handler_counts_total_and_429_by_endpoint() -> None:
    handler = RequestCounterHandler()
    handler.emit(_httpx_record("GET", "https://x/api/TenderNotices", 200))
    handler.emit(_httpx_record("GET", "https://x/GetDocument.ashx?id=1", 429))
    handler.emit(_httpx_record("GET", "https://x/GetDocument.ashx?id=2", 429))
    handler.emit(_httpx_record("GET", "https://x/api/LotsTenderSpaceEO/1", 200))

    assert handler.total == 4
    assert handler.status_429 == 2
    assert handler.by_endpoint == {
        "TenderNotices": 1,
        "GetDocument.ashx": 2,
        "LotsTenderSpaceEO": 1,
    }
    assert handler.status_429_by_endpoint == {"GetDocument.ashx": 2}


def test_request_counter_handler_ignores_non_httpx_lines() -> None:
    """‼️ MUTATION (in the docstring of _record): a line without a regex match is not counted — otherwise the noise INFO lines of httpx (not about a request) would inflate the counter. Proved by a direct emit of a “foreign” message."""
    handler = RequestCounterHandler()
    record = logging.LogRecord(
        name="httpx",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="connect_tcp.started host='x'",
        args=(),
        exc_info=None,
    )
    handler.emit(record)
    assert handler.total == 0


def test_peak_requests_per_second_sliding_window() -> None:
    handler = RequestCounterHandler()
    handler.emit(_httpx_record("GET", "https://x/a", 200))
    # 5 requests within one 1-second window — the peak of the fact was 13 req/s.
    base = handler._timestamps[0]
    handler._timestamps = [base, base + 0.1, base + 0.2, base + 0.9, base + 3.0]
    assert handler.peak_requests_per_second() == 4  # the first 4 fit into 1 second


def test_peak_requests_per_second_empty_is_zero() -> None:
    assert RequestCounterHandler().peak_requests_per_second() == 0


def test_pass_request_stats_pct_429_literal() -> None:
    stats = PassRequestStats(total=1246, status_429=397)
    assert stats.pct_429 == 31.9  # 397/1246*100, the brief’s fact ~32%


def test_build_rate_pass_log_contains_numbers_and_endpoint() -> None:
    stats = PassRequestStats(
        total=10,
        status_429=3,
        status_429_by_endpoint={"GetDocument.ashx": 2, "TenderNotices": 1},
    )
    text = build_rate_pass_log("jnportal", stats)
    assert "jnportal" in text
    assert "запросов=10" in text
    assert "429=3" in text
    assert "GetDocument.ashx=2" in text
    assert "TenderNotices=1" in text


# --------------------------------------------------------------------------- #
#  The request budget per card (Test C)
# --------------------------------------------------------------------------- #
def test_request_budget_literals_are_four_plus_thirty() -> None:
    """‼️ The literals are NOT from another constant: if someone raises the budget, this
    test must notice and force them to justify it with numbers, as it is justified
    now (a measurement of 168 cards on 22.09.2026, see the constants' docstring).

    4 is the fixed part of a card (lots + HTML + plan + file list),
    30 is the cap on downloaded files (21.10.2026, was 12); 34 is the absolute cap
    on the card price. Before 21.10 this was 4+12=16 — exactly the maximum observed in production.
    """
    assert TENDER_FIXED_REQUEST_BUDGET == 4
    assert DOCUMENTS_MAX_FILES == 30
    assert TENDER_REQUEST_CEILING == 34


def test_documents_max_files_is_parser_constant_literal() -> None:
    """One source of truth: the worker imports the parser's `_MAX_FILES` (no duplicate),
    the value is pinned as a literal — changing the cap must be deliberate."""
    from src.parsers.jnportal.documents_fetch import _MAX_FILES

    assert _MAX_FILES == 30
    assert DOCUMENTS_MAX_FILES is _MAX_FILES


def test_tender_request_budget_is_fixed_part_plus_one_per_file() -> None:
    """The expectations — literals from the measurement of production, not through the same formula."""
    assert tender_request_budget(0) == 4  # a card without documents
    assert tender_request_budget(4) == 8  # the most frequent case (63 cards)
    assert tender_request_budget(12) == 16  # the former cap is now an ordinary case
    assert tender_request_budget(30) == 34  # the new file cap (21.10.2026)
    assert tender_request_budget(31) == 34  # the 31st file does not exceed the budget
    assert tender_request_budget(99) == 34  # above the ceiling the budget does not grow


def test_check_tender_budget_silent_on_every_observed_shape() -> None:
    """‼️ The MAIN expectation of step 2: on EVERY form of the price observed in production (168 cards in 1.5 days, the distribution of the files from the docstring of the constants), the budget must stay silent. It is because of 151 false warnings that the price of the card stopped being visible."""
    observed_files = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12]
    for files in observed_files:
        total = (
            4 + files
        )  # the fixed part by the fact of the log — exactly 4 for 168 of 168
        assert check_tender_budget("950123", total, files) is None, files


def test_check_tender_budget_silent_at_new_file_cap() -> None:
    """21.10.2026: file cap 30 → a card with 30 downloaded files costs 34
    requests and does NOT exceed the budget; the 35th request is already an overrun."""
    assert check_tender_budget("950123", 34, 30) is None
    assert check_tender_budget("950123", 35, 30) is not None


def test_check_tender_budget_catches_fifth_fixed_request() -> None:
    """What the budget was set up for: the next PR added a FIFTH request per card (the brief’s fact “4 PRs in a row brought the card from 1 to 16 unnoticed”).

    ‼️ MUTATION: replace `<=` with `<` in check_tender_budget → a card exactly on the budget would be falsely counted as an excess; the boundary is checked by the test above.
    """
    text = check_tender_budget("950123", 9, 4)  # 4 files → the budget 8, spent 9
    assert text is not None
    assert "950123" in text
    assert "9" in text
    assert "8" in text  # the budget


def test_check_tender_budget_catches_retry_storm_over_file_cap() -> None:
    """The second real form of overrun: downloading ballooned with retries beyond
    the file cap (31 GetDocument requests with a cap of 30)."""
    text = check_tender_budget("950123", 35, 31)
    assert text is not None
    assert "35" in text
    assert "34" in text  # the budget hit the 4 + 30 cap


# --------------------------------------------------------------------------- #
#  The completeness of the enrichment (Indicator 2 — the MAIN one)
# --------------------------------------------------------------------------- #
def test_completeness_thresholds_are_from_fact_defaults() -> None:
    """‼️ The literals from the fact (the docstring of the module, the run of 20.09.2026 over 30 days): the maximum of the norm without deadline/description 8.1%/9.2% (19.09, n=173) → the threshold 20% with a margin; without a sum 53.7% (22.08, n=41) → the threshold 65%."""
    assert deadline_missing_threshold_pct() == 20.0
    assert description_missing_threshold_pct() == 20.0
    assert amount_missing_threshold_pct() == 65.0


def test_completeness_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INGEST_COMPLETENESS_DEADLINE_MISSING_PCT", "12.5")
    assert deadline_missing_threshold_pct() == 12.5


def test_completeness_counts_add_and_percentages() -> None:
    counts = CompletenessCounts()
    counts.add(
        amount_original=100.0,
        amount_eur=90.0,
        deadline_at="2026-01-01",
        description="x",
    )
    counts.add(amount_original=None, amount_eur=None, deadline_at=None, description="")
    counts.add(
        amount_original=None,
        amount_eur=None,
        deadline_at="2026-01-01",
        description=None,
    )

    assert counts.total == 3
    assert counts.no_amount == 2
    assert counts.no_deadline == 1
    assert counts.no_description == 2
    assert counts.pct_amount == 66.7
    assert counts.pct_deadline == 33.3
    assert counts.pct_description == 66.7


def test_build_completeness_alerts_fires_above_threshold() -> None:
    """78% without a deadline (the fact of the incident of 08.09.2026, the docstring of test_jnportal_fetch_batch_429.py) — certainly above the threshold of 20%."""
    counts = CompletenessCounts(
        total=51, no_amount=24, no_deadline=40, no_description=40
    )
    alerts = build_completeness_alerts("jnportal", counts)
    # without a sum 24/51=47.1% < the threshold 65% — silent; deadline/description 78.4% > 20% — both shout.
    assert len(alerts) == 2
    assert any("без дедлайна — 40 из 51" in a for a in alerts)
    assert any("78.4%" in a for a in alerts)  # 40/51*100


def test_build_completeness_alerts_silent_within_norm() -> None:
    """8.1% without a deadline (the fact of a normal day 19.09.2026, n=173) — quieter than the threshold."""
    counts = CompletenessCounts(
        total=173, no_amount=69, no_deadline=14, no_description=16
    )
    alerts = build_completeness_alerts("jnportal", counts)
    assert alerts == []  # 8.1%/9.2% < 20%, 39.9% < 65%


def test_build_completeness_alerts_skips_tiny_sample() -> None:
    """‼️ MUTATION: remove the MIN_SAMPLE check → 1 of 1 (100% without a deadline) would generate a noise alert on the very first tender of the pass."""
    assert MIN_SAMPLE_FOR_COMPLETENESS_ALERT == 5
    counts = CompletenessCounts(total=1, no_amount=1, no_deadline=1, no_description=1)
    assert build_completeness_alerts("jnportal", counts) == []


def _caps(**over: object) -> SourceCapabilities:
    """Source declaration for the completeness alert (fields - as for the real adapter)."""
    base: dict[str, object] = dict(
        deadline="if_stated",
        amount="if_stated",
        notice_description=True,
        documents_text=False,
        cpv=False,
        original_link=True,
        awards=False,
        card_language="bhs",
        public_url="https://example.test",
    )
    base.update(over)
    return SourceCapabilities(**base)  # type: ignore[arg-type]


def test_cejn_like_no_description_declared_absent_is_silent() -> None:
    """Fact 22.10.2026: cejn - 6 of 6 without a description (100%) EVERY day since 16.10.
    The source does not give a description (notice_description=False) ⇒ the alert is noise, silence.
    """
    counts = CompletenessCounts(total=6, no_description=6)
    alerts = build_completeness_alerts(
        "cejn", counts, caps=_caps(notice_description=False)
    )
    assert alerts == []


def test_declared_description_source_still_alerts() -> None:
    """The same counter for a source which PROMISES a description (True) - there is an alert.
    Contrast to the test above: the silence must depend on the declaration, not on the numbers.
    """
    counts = CompletenessCounts(total=6, no_description=6)
    alerts = build_completeness_alerts(
        "cejn", counts, caps=_caps(notice_description=True)
    )
    assert len(alerts) == 1
    assert "без описания — 6 из 6 (100.0%)" in alerts[0]


def test_description_from_documents_still_alerts() -> None:
    """jnportal: the notice has no description (notice_description=False), but the description is
    the text of the spec (documents_text=True). The absence of a description is a card defect ⇒ there is an alert.
    """
    counts = CompletenessCounts(total=51, no_description=40)
    alerts = build_completeness_alerts(
        "jnportal",
        counts,
        caps=_caps(notice_description=False, documents_text=True),
    )
    assert len(alerts) == 1
    assert "без описания — 40 из 51 (78.4%)" in alerts[0]


def _sample_counts(n_missing: int, total: int = 6) -> CompletenessCounts:
    """Cycle: ``n_missing`` cards without a deadline, each with source_uid and title."""
    counts = CompletenessCounts()
    for i in range(total):
        counts.add(
            amount_original=1.0,
            amount_eur=None,
            deadline_at=None if i < n_missing else "2026-11-01",
            description="текст",
            source_uid=f"1245{50 + i}",
            title=f"Тендер номер {i} " + "x" * 60,
        )
    return counts


def test_completeness_counts_collect_capped_samples_of_missing_only() -> None:
    """Examples - only cards with an empty field, no more than COMPLETENESS_SAMPLE_MAX."""
    from src.workers.flow_observability import COMPLETENESS_SAMPLE_MAX

    counts = _sample_counts(n_missing=6, total=8)
    assert COMPLETENESS_SAMPLE_MAX == 5
    assert [uid for uid, _ in counts.samples["deadline"]] == [
        "124550",
        "124551",
        "124552",
        "124553",
        "124554",
    ]
    assert "description" not in counts.samples  # description filled in for all


def test_alert_names_source_period_samples_and_next_action() -> None:
    """owner 22.10: the source with its name and key, n of N per cycle, the share for the day next to it,
    examples uid + link to our card + title ≤50, one action."""
    from src.workers.flow_observability import CompletenessFacts

    counts = _sample_counts(n_missing=3, total=6)
    facts = CompletenessFacts(
        day_total=59,
        day_no_deadline=8,
        uuid_by_uid={"124550": "11111111-2222-3333-4444-555555555555"},
        sent_by_uid={"124550": 2},
        sent_source_24h=40,
    )
    alerts = build_completeness_alerts(
        "cejn",
        counts,
        caps=_caps(deadline="if_stated", public_url="https://src-cejn.example.invalid"),
        source_name="CEJN Crna Gora",
        facts=facts,
        cabinet_base_url="https://nab.rs",
    )
    assert len(alerts) == 1
    text = alerts[0]
    assert "TenderSRB · CEJN Crna Gora [cejn]" in text
    assert "без дедлайна — 3 из 6 (50.0%) за цикл (проход) > порога 20.0%" in text
    assert "За сутки (с 00:00 Белграда, тендеров 59): 8 из 59 (13.6%)" in text
    assert "• 124550 · " in text
    assert "https://nab.rs/tender/11111111-2222-3333-4444-555555555555" in text
    assert "Действие: сверить с источником: https://src-cejn.example.invalid" in text
    for line in text.splitlines():
        if line.startswith("• "):
            title = line.split(" · ", 1)[1].split(" → ", 1)[0]
            assert len(title) <= 50


def test_pustyshka_claim_only_when_examples_were_sent() -> None:
    """Hard field (jnportal-like): "empty" - ONLY if notifications for the examples went out
    within 24 h. Zero sends - "did not go out", without concluding "the client does not see it"
    (there are no delivery rows in the facts → honestly "routing has not run yet")."""
    counts = _sample_counts(n_missing=6, total=6)
    base = dict(caps=_caps(deadline=True))
    sent = CompletenessFacts(uuid_by_uid={"124550": "u"}, sent_by_uid={"124550": 1})
    not_sent = CompletenessFacts(uuid_by_uid={"124550": "u"}, sent_by_uid={})
    text_sent = build_completeness_alerts("x", counts, facts=sent, **base)[0]
    text_not = build_completeness_alerts("x", counts, facts=not_sent, **base)[0]
    assert "карточки уходят клиенту пустышкой" in text_sent
    assert "пустышкой" not in text_not
    assert "Уведомление: за 24 ч не ушло ни по одному примеру." in text_not
    assert "клиент их пока не видит" not in text_not


def test_if_stated_never_claims_empty_card_even_when_sent() -> None:
    """if_stated - the norm of the platform: even with sends the text is not "empty"."""
    counts = _sample_counts(n_missing=6, total=6)
    facts = CompletenessFacts(uuid_by_uid={"124550": "u"}, sent_by_uid={"124550": 3})
    text = build_completeness_alerts(
        "x", counts, caps=_caps(deadline="if_stated"), facts=facts
    )[0]
    assert "пустышкой" not in text
    assert "Источник указывает это поле не всегда." in text


def test_alert_without_facts_says_so_and_keeps_numbers() -> None:
    """A failure to read the facts: the alert goes out (contract), with a marker and numbers."""
    counts = _sample_counts(n_missing=6, total=6)
    text = build_completeness_alerts("x", counts, caps=_caps(deadline=True))[0]
    assert "без дедлайна — 6 из 6 (100.0%)" in text
    assert "факты из БД недоступны" in text


def test_registry_caps_used_when_not_passed() -> None:
    """Without an explicit caps - the declaration from the registry (cejn: description "if stated" ⇒ an alert with a marker)."""
    counts = CompletenessCounts(total=6, no_description=6)
    alerts = build_completeness_alerts("cejn", counts)
    assert len(alerts) == 1
    assert "Источник указывает это поле не всегда." in alerts[0]


def test_absent_deadline_declared_is_silent() -> None:
    """The source does not give the deadline (deadline=False) - there is no deadline alert even at 100%."""
    counts = CompletenessCounts(total=6, no_deadline=6)
    assert build_completeness_alerts("x", counts, caps=_caps(deadline=False)) == []


def test_absent_amount_declared_is_silent() -> None:
    """The source does not give the amount (amount='never') - there is no amount alert."""
    counts = CompletenessCounts(total=6, no_amount=6)
    assert build_completeness_alerts("x", counts, caps=_caps(amount="never")) == []


def test_if_stated_deadline_alerts_without_empty_card_claim() -> None:
    """if_stated: the same threshold, but the text without "empty" and with the marker "not always"."""
    counts = CompletenessCounts(total=6, no_deadline=3)  # 50% > 20%
    alerts = build_completeness_alerts("x", counts, caps=_caps(deadline="if_stated"))
    assert len(alerts) == 1
    assert "Источник указывает это поле не всегда." in alerts[0]
    assert "пустышкой" not in alerts[0]


# --------------------------------------------------------------------------- #
#  Silent loss of documents (Indicator 3)
# --------------------------------------------------------------------------- #
def test_docs_lost_count_reads_get_document_429() -> None:
    stats = PassRequestStats(
        status_429_by_endpoint={"GetDocument.ashx": 14, "TenderNotices": 2}
    )
    assert docs_lost_count(stats) == 14  # the brief’s fact: 14 per day


def test_docs_lost_alert_fires_on_any_positive_count() -> None:
    text = build_docs_lost_alert("jnportal", 1)
    assert text is not None
    assert "1 документ" in text
    assert "GetDocument.ashx" in text


def test_docs_lost_alert_silent_on_zero() -> None:
    assert build_docs_lost_alert("jnportal", 0) is None


# --------------------------------------------------------------------------- #
#  FlowMetricsStore — the daily Redis accumulator
# --------------------------------------------------------------------------- #
class _FakeHashRedis:
    """In-memory Redis: hincrby/hget/hset/hgetall/expire (enough for FlowMetricsStore, the same trick as FakeRedis in test_source_guards.py)."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}

    async def hincrby(self, key: str, field: str, amount: int) -> int:
        h = self.hashes.setdefault(key, {})
        h[field] = str(int(h.get(field, "0")) + amount)
        return int(h[field])

    async def hget(self, key: str, field: str):
        return self.hashes.get(key, {}).get(field)

    async def hset(self, key: str, field: str, value: str) -> None:
        self.hashes.setdefault(key, {})[field] = value

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def expire(self, key: str, ttl: int) -> None:
        pass


@pytest.mark.asyncio
async def test_flow_metrics_store_records_and_reads_back() -> None:
    redis = _FakeHashRedis()
    store = FlowMetricsStore(redis)
    stats = PassRequestStats(
        total=100,
        status_429=32,
        peak_rps=13,
        status_429_by_endpoint={"GetDocument.ashx": 14},
    )
    completeness = CompletenessCounts(
        total=51, no_amount=24, no_deadline=40, no_description=40
    )

    await store.record_pass(
        "2026-09-20",
        stats=stats,
        completeness=completeness,
        budget_over_count=2,
        budget_max=16,
    )
    day = await store.read_day("2026-09-20")

    assert day["requests_total"] == 100
    assert day["requests_429"] == 32
    assert day["peak_rps"] == 13
    assert day["docs_lost"] == 14
    assert day["cards_total"] == 51
    assert day["cards_no_deadline"] == 40
    assert day["budget_over_count"] == 2
    assert day["budget_max"] == 16
    assert day["by_endpoint_429"] == {"GetDocument.ashx": 14}


@pytest.mark.asyncio
async def test_flow_metrics_store_accumulates_across_passes() -> None:
    """Two passes in one day — are summed (INCRBY), not overwritten."""
    redis = _FakeHashRedis()
    store = FlowMetricsStore(redis)
    stats = PassRequestStats(total=10, status_429=1)
    completeness = CompletenessCounts(
        total=5, no_amount=1, no_deadline=1, no_description=1
    )

    await store.record_pass(
        "2026-09-20",
        stats=stats,
        completeness=completeness,
        budget_over_count=0,
        budget_max=3,
    )
    await store.record_pass(
        "2026-09-20",
        stats=stats,
        completeness=completeness,
        budget_over_count=0,
        budget_max=1,
    )
    day = await store.read_day("2026-09-20")

    assert day["requests_total"] == 20
    assert day["cards_total"] == 10
    assert day["budget_max"] == 3  # the maximum, not the sum (3 > 1 remains)


@pytest.mark.asyncio
async def test_flow_metrics_store_no_redis_is_noop() -> None:
    store = FlowMetricsStore(None)
    await store.record_pass(
        "2026-09-20",
        stats=PassRequestStats(),
        completeness=CompletenessCounts(),
        budget_over_count=0,
        budget_max=0,
    )
    day = await store.read_day("2026-09-20")
    assert day["requests_total"] == 0


@pytest.mark.asyncio
async def test_flow_metrics_store_broken_redis_does_not_raise() -> None:
    class _BrokenRedis:
        async def hincrby(self, *a, **k):
            raise ConnectionError("redis down")

        async def hget(self, *a, **k):
            raise ConnectionError("redis down")

        async def hgetall(self, *a, **k):
            raise ConnectionError("redis down")

    store = FlowMetricsStore(_BrokenRedis())
    await store.record_pass(
        "2026-09-20",
        stats=PassRequestStats(total=1),
        completeness=CompletenessCounts(total=1),
        budget_over_count=0,
        budget_max=0,
    )
    day = await store.read_day("2026-09-20")
    assert day["requests_total"] == 0  # a Redis failure → zeros, not an exception


# --------------------------------------------------------------------------- #
#  The broken passes in the daily accumulator (step 3)
# --------------------------------------------------------------------------- #
async def test_record_pass_counts_failed_passes_and_keeps_longest_streak():
    """The counter of the broken passes is summed, the length of the series is the MAXIMUM per day (not the sum): three failures in a row are one incident of length 3, not 6."""
    redis = _FakeHashRedis()
    store = FlowMetricsStore(redis)

    for streak in (1, 2, 3):
        await store.record_pass(
            "2026-09-22",
            stats=PassRequestStats(total=3),
            completeness=CompletenessCounts(),
            budget_over_count=0,
            budget_max=0,
            failed=True,
            fail_streak=streak,
        )

    # A new incident on the same day starts with a series of 1 — the maximum does not fall.
    await store.record_pass(
        "2026-09-22",
        stats=PassRequestStats(total=3),
        completeness=CompletenessCounts(),
        budget_over_count=0,
        budget_max=0,
        failed=True,
        fail_streak=1,
    )

    day = await store.read_day("2026-09-22")

    assert day["passes_failed"] == 4
    assert day["fail_streak_max"] == 3


async def test_record_pass_successful_pass_does_not_touch_failure_counters():
    redis = _FakeHashRedis()
    store = FlowMetricsStore(redis)

    await store.record_pass(
        "2026-09-22",
        stats=PassRequestStats(total=3),
        completeness=CompletenessCounts(),
        budget_over_count=0,
        budget_max=0,
    )

    day = await store.read_day("2026-09-22")

    assert day["passes_failed"] == 0
    assert day["fail_streak_max"] == 0
