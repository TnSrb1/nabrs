"""A run of ``IngestWorker.ingest_source``: the completeness alert facts are read ONLY on an alert.

The facts are three SQL queries per pass. Without an alert (thresholds not breached) they are not needed and
must not be read; with an alert - they are read once and go into the text.
``_ingest`` is replaced by the pass result with the given counters - the wiring of
``ingest_source`` is checked, not the parsing.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.workers.flow_observability import CompletenessCounts
from src.workers.ingest import SourceResult
from tests.workers.test_ingest import (
    FIXED_NOW,
    _FakeSession,
    _make_worker,
    _stub_sources_row,
)


class _Health:
    def __init__(self) -> None:
        self.alerts: list[str] = []

    async def alert(self, text: str) -> None:
        self.alerts.append(text)


class _Adapter:
    source_key = "fake"
    source_name = "Тест"
    initial_lookback = timedelta(days=1)


def _worker(counts: CompletenessCounts):
    session = _FakeSession()
    _stub_sources_row(
        session,
        SimpleNamespace(
            polling_interval_sec=1800,
            last_run_at=None,
            enabled=True,
            enabled_at=FIXED_NOW,
        ),
    )
    health = _Health()
    worker = _make_worker(session, _Adapter(), health=health)

    async def _ingest(adapter, source_key, since):
        return SourceResult(source_key=source_key, completeness=counts)

    worker._ingest = _ingest  # type: ignore[method-assign]
    worker._completeness_facts = AsyncMock(return_value=None)  # type: ignore[method-assign]
    return worker, health


@pytest.mark.asyncio
async def test_facts_not_read_when_no_completeness_alert() -> None:
    # 10 cards, 0 without a deadline → no threshold is breached, no alert.
    worker, health = _worker(CompletenessCounts(total=10))

    await worker.ingest_source("fake")

    assert health.alerts == []
    worker._completeness_facts.assert_not_awaited()


@pytest.mark.asyncio
async def test_facts_read_once_when_completeness_alert_fires() -> None:
    # 10 cards, 5 without a deadline (50%) → the "no deadline" alert: the facts are read once.
    worker, health = _worker(CompletenessCounts(total=10, no_deadline=5))

    await worker.ingest_source("fake")

    worker._completeness_facts.assert_awaited_once()
    assert any("без дедлайна" in text for text in health.alerts)
