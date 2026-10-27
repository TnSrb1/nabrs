"""Request budget per card — per source (card-budget-per-source).

‼️ Expectations are LITERALS from the 21.10.2026 measurement (docs/reports/TESTING_card-budget-
per-source.md, section 3), not from the ``SOURCE_BUDGETS`` dict: otherwise the test
would prove itself. The single budget of 4 for all sources is gone — bih_enabavke
costs 1 request per card, and 6–7 requests in the window are list pages.
"""

from __future__ import annotations

import logging

import httpx
import pytest

from src.workers.flow_observability import (
    PASS_SCOPED_ENDPOINTS,
    CompletenessCounts,
    FlowMetricsStore,
    PassRequestStats,
    RequestCounterHandler,
    check_tender_budget,
    source_budget,
)
from src.workers.flow_report import build_daily_summary_text

_BIH_LIST = "https://www.src-ejn.example.invalid/api/Announcement/Search"
_BIH_CARD = "https://docs.src-ejn.example.invalid/Procurement/234beb3d-49d7-4444-937e-1e4e95ffa818.html"
_WB_LIST = (
    "https://search.src-wb.example.invalid/api/v2/procnotices?format=json&rows=500"
)
_WB_ROBOTS = "https://search.src-wb.example.invalid/robots.txt"
_CEJN_CARD = "https://src-cejn.example.invalid/api/caDocuments/getTenderById"


def _feed(handler: RequestCounterHandler, urls: list[str]) -> None:
    """Feeds the counter REAL httpx lines (the same format as in production)."""
    for url in urls:
        handler._record(
            logging.LogRecord(
                "httpx",
                logging.INFO,
                __file__,
                0,
                'HTTP Request: %s %s "%s %d %s"',
                ("GET", httpx.URL(url), "HTTP/1.1", 200, "OK"),
                None,
            )
        )


def test_bih_seven_request_window_is_six_list_pages_and_one_card() -> None:
    """Fact 21.10 (card 1800928, window 7): 6 list pages + 1 card.

    Without subtracting the list pages the card price is 7, and a budget of 4 gives a false
    overrun. With the subtraction it is 1, and the bih budget (1) stays quiet.
    """
    handler = RequestCounterHandler()
    _feed(handler, [_BIH_LIST] * 6 + [_BIH_CARD])
    budget = source_budget("bih_enabavke")
    assert budget is not None

    list_pages = handler.pass_scoped_for(budget.pass_endpoints)
    card_cost = handler.total - list_pages

    assert list_pages == 6
    assert card_cost == 1
    assert check_tender_budget("1800928", card_cost, 0, budget=budget) is None


def test_bih_budget_is_one_request_per_card() -> None:
    budget = source_budget("bih_enabavke")
    assert budget is not None
    assert budget.fixed == 1
    assert budget.documents is False


def test_worldbank_window_is_robots_and_list_so_card_costs_zero() -> None:
    """Fact 21.10 (OP00475794, window 6): robots + 5 list GETs, card 0.

    A list item is the card — there is no separate request for it.
    """
    handler = RequestCounterHandler()
    _feed(handler, [_WB_ROBOTS] + [_WB_LIST] * 5)
    budget = source_budget("worldbank")
    assert budget is not None

    card_cost = handler.total - handler.pass_scoped_for(budget.pass_endpoints)

    assert card_cost == 0
    assert check_tender_budget("OP00475794", card_cost, 0, budget=budget) is None
    # Any request beyond the list is already a card regression, not a list window.
    assert check_tender_budget("OP00475794", 1, 0, budget=budget) is not None


def test_cejn_three_requests_per_card_is_within_budget() -> None:
    """Fact 21.10: 167 cards × 3 requests (getTenderById/Value/Rounds)."""
    budget = source_budget("cejn")
    assert budget is not None
    assert budget.fixed == 3
    assert check_tender_budget("cejn-1", 3, 0, budget=budget) is None
    assert check_tender_budget("cejn-1", 4, 0, budget=budget) is not None


def test_jnportal_six_requests_without_documents_is_overage() -> None:
    """jnportal — behaviour unchanged: 6 without documents at a budget of 4."""
    budget = source_budget("jnportal")
    assert budget is not None
    assert budget.fixed == 4
    assert budget.documents is True
    assert budget.pass_endpoints == PASS_SCOPED_ENDPOINTS
    assert check_tender_budget("950123", 6, 0, budget=budget) is not None


def test_source_without_measurement_has_no_budget() -> None:
    """A source without a measurement — the budget is not checked, rather than the jnportal budget."""
    for key in ("ebrd", "eeas", "ukck_nabavke", "fake"):
        assert source_budget(key) is None, key


class _FakeHashRedis:
    """The same technique as FakeHashRedis in test_flow_observability.py (in-memory)."""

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
async def test_flow_store_keeps_per_source_overages_and_max_source() -> None:
    redis = _FakeHashRedis()
    store = FlowMetricsStore(redis)
    stats = PassRequestStats(total=10)

    await store.record_pass(
        "2026-10-21",
        stats=stats,
        completeness=CompletenessCounts(),
        budget_over_count=2,
        budget_max=9,
        budget_over_by_source={"bih_enabavke": 2, "worldbank": 0},
        budget_max_source="cejn",
        budget_max_limit=3,
    )
    # A second pass with a smaller maximum does not overwrite the source of the most expensive card.
    await store.record_pass(
        "2026-10-21",
        stats=stats,
        completeness=CompletenessCounts(),
        budget_over_count=0,
        budget_max=1,
        budget_max_source="bih_enabavke",
        budget_max_limit=1,
    )
    day = await store.read_day("2026-10-21")

    assert day["budget_over_count"] == 2  # the old field is read as before
    assert day["budget_over_by_source"] == {"bih_enabavke": 2}  # zeros are not written
    assert day["budget_max_source"] == "cejn"
    assert day["budget_max_limit"] == 3


def test_summary_line_names_sources_and_most_expensive_card() -> None:
    flow = {
        "budget_over_count": 2,
        "budget_max": 9,
        "budget_over_by_source": {"bih_enabavke": 2, "worldbank": 0},
        "budget_max_source": "cejn",
        "budget_max_limit": 3,
    }
    text = build_daily_summary_text(
        day="2026-10-21", completeness={"total": 5}, flow=flow
    )
    assert (
        "Бюджет запросов на карточку: превышений 2 (bih_enabavke=2), "
        "самая дорогая карточка 9 запр. (cejn, бюджет 3)." in text
    )
    assert "worldbank" not in text  # zeros are not shown


def test_summary_line_marks_unmeasured_most_expensive_card() -> None:
    flow = {
        "budget_over_count": 0,
        "budget_max": 6,
        "budget_max_source": "eeas",
        "budget_max_limit": None,
    }
    text = build_daily_summary_text(
        day="2026-10-21", completeness={"total": 5}, flow=flow
    )
    assert (
        "превышений 0, самая дорогая карточка 6 запр. (eeas, без замера бюджета)."
        in text
    )
