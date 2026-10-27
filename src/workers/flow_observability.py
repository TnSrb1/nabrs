"""Observability of the tender flow and the card enrichment (REV-07, owner 20.09.2026).

WHY. Owner decision: the anti-flapping of the TG alert “the source broke” is REMOVED (it only
hid the problem) — in its place we need the means of CONTROLLING and DETECTING problems with the tender
flow and the card enrichment. The production facts of 20.09.2026:

  * the rate/failures of the source: 397 out of 1246 requests a day (32%) — HTTP 429,
    peaks up to 13 req/s at a declared 1 req/s, a breakdown by endpoint (NOT a general
    counter — ``grep -c 429`` also counts the lines of the traceback);
  * the completeness of the enrichment: the share of the pass’s cards without a sum/deadline/description —
    the MAIN indicator of “the client sees an empty card” (78% without a deadline in the hour of the
    collapse 08.09.2026 against 0-7% in normal times);
  * silent loss of documents: ``GetDocument.ashx`` on 429 is neither retried nor does it log the loss (``a source adapter`` (not published));
  * the request budget per card: 4 PRs in a row took the card from 1 to 16 requests unnoticed — the visibility of the price is needed;
  * broken passes (added 22.09.2026): ``passes_failed`` and the longest run in a row ``fail_streak_max`` per day. ‼️ This is NOT statistics for the sake of statistics: a single failure, cured by the next pass, no longer rings Telegram (the streak threshold —
    ``src.workers.ingest._FAIL_STREAK_ALERT_THRESHOLD``), so it MUST be visible here and in the daily summary, otherwise “distinguishing” would degenerate into “hiding”.

HOW IT IS COUNTED (without editing the adapter or the documents fetch — they belong to the parallel branch ``claude/jnportal-throttle``; the same rate-limit must not be touched twice). Instead of instrumenting the adapter we count ON OUR SIDE: :class:`RequestCounterHandler` — a ``logging.Handler`` attached to the ``httpx`` logger for the duration of one source pass. At INFO level httpx logs EVERY request with a line ``HTTP Request: <method> <url> "<version> <status> <reason>"`` — this is the same data source from which on 20.09.2026 the facts were counted by hand through ``grep``. The handler sees the ALREADY FORMATTED message AFTER :class:`src.log_secrets.SecretMaskingFilter` (logger filters are applied before handlers) — the module does not need a second network client/token.

The card budget (Test C) is counted by the same handler, but with taking the difference of ``total`` BEFORE and AFTER each ``__anext__()`` of the ``fetch_batch`` generator — precisely between two ``yield``s the adapter makes all the network requests for ONE tender (see ``IngestWorker._ingest``, a manual iteration instead of ``async for``).

THE COMPLETENESS THRESHOLD — from a FACT (the same technique as the 30h for the inflow silence, #522). A run of 20.09.2026 (``docker exec deploy-postgres-1 psql``, read-only) over ``tenders_normalized`` for 30 days, a breakdown by day: the incident day 07.09.2026 (the 429 collapse, 64.3% without a deadline — this is not “the norm”, but exactly what the alert must catch) and the days with n<20 (small-sample noise: 6-15 tenders a day) are excluded. On the remaining “normal” days the maximum is:

  * without a deadline — 8.1% (19.09.2026, n=173);
  * without a description — 9.2% (19.09.2026, n=173; the same day — both fields break
    together, one cause in the card parsing);
  * without a sum — 53.7% (22.08.2026, n=41) — the sum is OFTEN legitimately absent from the source (the estimated value is not always published, the ``customer_
    tax_id`` precedent from ``.claude/rules/matching-delivery.md``), therefore the base noise level of this field is an order of magnitude above the other two.

The thresholds are defaults with a margin above the observed maximum of the norm (the same principle as 30h above 24.1h in #522), an env override without an edit of docker-compose.

RELIABILITY CONTRACT (as ``health.py``/``ai_spend_report.py``): the observation NEVER breaks a pass. Redis is unavailable → :class:`FlowMetricsStore` is a no-op — the daily summary gets fewer figures, but the pass and the threshold alerts within ONE pass (they do not depend on Redis) keep working.

DECISION of the owner: NO suppression of repeats of the threshold alert — the problem persists, the alert comes on EVERY pass where the indicator is beyond the threshold.

CHANNEL. Exactly as ``health.py``: only the admin bot ``@tendersrb_bot`` (``ADMIN_BOT_TOKEN``/``TG_ALERTS_CHAT_ID`` via the injectable ``WorkerHealth``/``alert``-callable). This module does NOT read ``TG_BOT_TOKEN``/``ADMIN_CHAT_ID`` (the user bot ``@nabrs_bot``) — the guard ``tests/workers/test_flow_observability_channel_guard.py`` checks this statically (AST) across ALL the diagnostic modules.
"""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from src.api.cabinet.feed_service import FEED_VISIBLE_STATUSES
from src.api.public.portal_filters import PortalFilters
from src.api.repo import _portal_where
from src.parsers.capabilities import SourceCapabilities, capabilities_by_key

_MAX_FILES = 30  # snapshot: the jnportal connector constant is not published

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
#  Counter of outgoing requests (parsing the httpx log, WITHOUT editing the adapter)
# --------------------------------------------------------------------------- #
# httpx (site-packages/httpx/_client.py): logger.info(
#   'HTTP Request: %s %s "%s %d %s"', method, url, http_version, status, reason)
_HTTPX_LOG_RE = re.compile(r'^HTTP Request: (\S+) (\S+) "[^"]*? (\d{3}) ')

# The known enrichment endpoints of jnportal (fact 12.09/20.09.2026, a breakdown by
# endpoint — NOT a general counter, see .claude/rules/matching-delivery.md). The order
# matters: more specific patterns — before the general one.
_ENDPOINT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GetDocument.ashx", re.compile(r"GetDocument\.ashx")),
    ("TenderPlanItemsAssociated", re.compile(r"TenderPlanItemsAssociated")),
    ("LotsTenderSpaceEO", re.compile(r"LotsTenderSpaceEO")),
    ("TenderNotices", re.compile(r"TenderNotices")),
    ("documentControl", re.compile(r"documentControl")),
    ("/tender-eo/<id>", re.compile(r"/tender-eo/\d+")),
    # Not about the card: the pass token and the NBS rate. We classify EXACTLY these, and
    # not “everything unknown” — otherwise a new (not yet described) enrichment endpoint
    # would fall into the same bucket and stop being counted as the cost of the card.
    ("oglasi-svi", re.compile(r"/oglasi-svi")),
    ("fx-rate", re.compile(r"kurs\.resenje\.org")),
    # The other sources (measured 21.10.2026, TESTING_card-budget-per-source.md,
    # section 3). The names are for the 429 breakdown and for subtracting list pages from
    # the card price (SOURCE_BUDGETS.pass_endpoints). A request not listed here
    # counts as the card PRICE — this is intentional: we do not hide the unknown.
    ("robots", re.compile(r"/robots\.txt")),
    ("ejn-list", re.compile(r"Announcement/Search")),
    ("ejn-card", re.compile(r"docs\.ejn\.gov\.ba/Procurement/")),
    ("cejn-card", re.compile(r"caDocuments/getTender(ById|Value|Rounds)")),
    ("cejn-list", re.compile(r"GetTenders")),
    ("nis-card", re.compile(r"/site/nabavke/detailsmodal/")),
    ("nis-list", re.compile(r"tenderi\.nis\.rs/(otvoreni-tenderi|kvalifikacije)")),
    ("wb-list", re.compile(r"procnotices")),
    ("ted-list", re.compile(r"notices/search")),
    ("cfcu-list", re.compile(r"cfcu\.gov\.rs/graphql")),
)

# Requests belonging to NO card: they are made PER PASS (the token,
# the rate) or per LIST PAGE. By time they fall into the measurement window
# of the next card (the measurement is the delta BEFORE/AFTER one ``__anext__()``) and
# inflate its cost. Fact 22.09.2026: the log has 151 warnings “cost …” against
# 149 cards whose OWN price was above budget —
# exactly these two extra ones.
PASS_SCOPED_ENDPOINTS: frozenset[str] = frozenset(
    {"TenderNotices", "oglasi-svi", "fx-rate"}
)
DOCUMENTS_ENDPOINT = "GetDocument.ashx"


def classify_endpoint(url: str) -> str:
    """The request URL → a short endpoint name (for the breakdown, not a general counter)."""
    for name, pattern in _ENDPOINT_PATTERNS:
        if pattern.search(url):
            return name
    return "other"


class RequestCounterHandler(logging.Handler):
    """Counts the outgoing HTTP requests by parsing the already ready httpx log lines.

    Attached to the ``httpx`` logger (``level=INFO``, the same level that
    ``logging.basicConfig`` already enables in all workers) for the duration of one
    source pass. It does NOT touch the network and does NOT touch the adapter — it reads what
    httpx prints anyway.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.total = 0
        self.status_429 = 0
        self.by_endpoint: Counter[str] = Counter()
        self.status_429_by_endpoint: Counter[str] = Counter()
        self._timestamps: list[float] = []

    def emit(self, record: logging.LogRecord) -> None:  # pragma: no cover — trivial
        try:
            self._record(record)
        except Exception:  # noqa: BLE001 — the counter must not break logging
            pass

    def _record(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        match = _HTTPX_LOG_RE.match(message)
        if not match:
            return
        _method, url, status_raw = match.groups()
        status = int(status_raw)
        endpoint = classify_endpoint(url)
        self.total += 1
        self.by_endpoint[endpoint] += 1
        self._timestamps.append(record.created)
        if status == 429:
            self.status_429 += 1
            self.status_429_by_endpoint[endpoint] += 1

    @property
    def pass_scoped(self) -> int:
        """The requests of the pass/page (not the card’s price) — see ``PASS_SCOPED_ENDPOINTS``."""
        return self.pass_scoped_for(PASS_SCOPED_ENDPOINTS)

    def pass_scoped_for(self, endpoints: frozenset[str]) -> int:
        """The same, but for the endpoint set of a specific source (``SOURCE_BUDGETS``)."""
        return sum(self.by_endpoint[name] for name in endpoints)

    @property
    def documents(self) -> int:
        """The downloaded documentation files: one request per file."""
        return self.by_endpoint[DOCUMENTS_ENDPOINT]

    def peak_requests_per_second(self) -> int:
        """Maximum requests in ANY sliding 1-s window (fact: there were 13 req/s)."""
        if not self._timestamps:
            return 0
        ts = sorted(self._timestamps)
        best = 1
        left = 0
        for right in range(len(ts)):
            while ts[right] - ts[left] > 1.0:
                left += 1
            best = max(best, right - left + 1)
        return best


class _AttachedCounter:
    """A context manager: attaches :class:`RequestCounterHandler` to the ``httpx`` logger and removes it on exit (even on an exception).

    ‼️ The counter works ONLY if the effective level of the ``httpx`` logger is ``<= INFO`` — in prod this is already so (``logging.basicConfig(level=INFO)`` in every ``main()``), but relying on an external setting is dangerous: a forgotten ``basicConfig`` in a new entry point would silently zero the counter, breaking nothing (httpx would keep working, just without lines in the log). Therefore the logger level is EXPLICITLY lowered to INFO for the duration of the counting and restored on exit — the counter does not depend on someone else's configuration.
    """

    def __init__(self, handler: RequestCounterHandler) -> None:
        self._handler = handler
        self._logger = logging.getLogger("httpx")
        self._prev_level: int | None = None

    def __enter__(self) -> RequestCounterHandler:
        self._prev_level = self._logger.level
        if not self._logger.isEnabledFor(logging.INFO):
            self._logger.setLevel(logging.INFO)
        self._logger.addHandler(self._handler)
        return self._handler

    def __exit__(self, *exc: object) -> None:
        self._logger.removeHandler(self._handler)
        if self._prev_level is not None:
            self._logger.setLevel(self._prev_level)


def count_requests() -> _AttachedCounter:
    """``with count_requests() as counter: ...`` — counts the httpx requests inside the block."""
    return _AttachedCounter(RequestCounterHandler())


@dataclass(frozen=True)
class PassRequestStats:
    """The total of the request counter for one pass of the source (for the log/summary/alert)."""

    total: int = 0
    status_429: int = 0
    by_endpoint: dict[str, int] = field(default_factory=dict)
    status_429_by_endpoint: dict[str, int] = field(default_factory=dict)
    peak_rps: int = 0

    @property
    def pct_429(self) -> float:
        return round(100.0 * self.status_429 / self.total, 1) if self.total else 0.0

    @classmethod
    def from_handler(cls, handler: RequestCounterHandler) -> "PassRequestStats":
        return cls(
            total=handler.total,
            status_429=handler.status_429,
            by_endpoint=dict(handler.by_endpoint),
            status_429_by_endpoint=dict(handler.status_429_by_endpoint),
            peak_rps=handler.peak_requests_per_second(),
        )


def build_rate_pass_log(source_key: str, stats: PassRequestStats) -> str:
    """An INFO log line with the rate/failures of the pass (Indicator 1) — the figures and the address."""
    endpoint_bits = ", ".join(
        f"{name}={count}"
        for name, count in sorted(stats.status_429_by_endpoint.items())
    )
    endpoint_note = f"; 429 по эндпоинту: {endpoint_bits}" if endpoint_bits else ""
    return (
        f"ingest[{source_key}]: запросов={stats.total} 429={stats.status_429} "
        f"({stats.pct_429}%) пик={stats.peak_rps} req/s{endpoint_note}"
    )


# --------------------------------------------------------------------------- #
#  The request budget for one card (Test C)
# --------------------------------------------------------------------------- #
# Fact of the brief: 4 PRs in a row took the card from 1 to 16 requests unnoticed.
# The budget is not a ban but the visibility of the price for the author of future enrichment.
#
# ‼️ WHY THE BUDGET IS A FORMULA, NOT A NUMBER (measurement 22.09.2026). A flat
# constant of 5 gave 151 warnings in 1.5 days of the container’s life with zero
# defects — that is exactly what the budget was supposed to protect from: the cost
# of the card stopped being visible, because it drowned in the noise. An analysis of
# `docker logs -t deploy-ingest-1` over 168 enriched cards (the command — in
# TESTING_ingest_flow.md, step 2) showed a rigid structure of the price:
#
#   * a FIXED part — EXACTLY 4 requests, in 168 cards out of 168:
#       /api/searchgrid/LotsTenderSpaceEO/get         — lots (Σ EstimatedValue)
#       /tender-eo/<id>                               — HTML of the card (header)
#       /api/searchgrid/TenderPlanItemsAssociated/get — plan (CPV, period)
#       /api/documentControl/get                      — LIST of files
#     none of the four duplicates another by data — there is nothing to cut without
#     losing a field (analysis — REPORT_ingest_flow.md, step 2);
#   * a VARIABLE part — exactly one GetDocument.ashx PER FILE; the observed
#     distribution of the number of files: 0→5, 1→14, 2→4, 3→10, 4→63, 5→34, 6→10,
#     7→1, 8→3, 9→6, 10→2, 12→16 cards. The cap (30 since 21.10.2026, was 12)
#     is `documents_fetch._MAX_FILES`, not an accident of the sample.
#
# Hence the budget: 4 per card + 1 for each downloaded file, but not more than
# the file ceiling. Such a budget is SILENT on all 168 cards of the fact and shouts on
# what it was set up for: on the FIFTH fixed request (a new enrichment, added by the next PR)
# and on a retry that inflates the download beyond the ceiling.
TENDER_FIXED_REQUEST_BUDGET = 4
# The cap on documentation files per card is ONE source of truth, the parser's
# `documents_fetch._MAX_FILES` (21.10.2026: 12 → 30). There used to be a duplicate here and
# an equality guard; the import removes the divergence instead of catching it.
DOCUMENTS_MAX_FILES = _MAX_FILES
# Absolute cap on the card price — for docstrings and the summary: 4 + 30 = 34.
TENDER_REQUEST_CEILING = TENDER_FIXED_REQUEST_BUDGET + DOCUMENTS_MAX_FILES


@dataclass(frozen=True)
class SourceBudget:
    """Request budget per card of ONE source (measured — TESTING_card-budget-per-source.md).

    ``fixed`` — card requests without files. ``pass_endpoints`` — pass/list
    endpoints that are subtracted from the card window (a list page
    falls into the window of the next ``yield``). ``documents`` — whether the card downloads
    files (``GetDocument.ashx``, +1 per file up to ``DOCUMENTS_MAX_FILES``).
    """

    fixed: int
    pass_endpoints: frozenset[str]
    documents: bool = False


# robots.txt — one per pass; subtracted for every source.
_PASS_COMMON = frozenset({"robots"})

JNPORTAL_BUDGET = SourceBudget(
    fixed=TENDER_FIXED_REQUEST_BUDGET,
    pass_endpoints=PASS_SCOPED_ENDPOINTS,
    documents=True,
)

# Source → budget. A source that is NOT in this table is NOT checked
# (only budget_max in the summary): the jnportal budget does not fit it (measured
# 21.10.2026 — a bih card is 1 request, a jnportal card is 4).
SOURCE_BUDGETS: dict[str, SourceBudget] = {
    "jnportal": JNPORTAL_BUDGET,
    # 1 card request (docs.src-ejn.example.invalid/Procurement/<uuid>.html), 58 of 58.
    "bih_enabavke": SourceBudget(1, frozenset({"ejn-list"}) | _PASS_COMMON),
    # 3 card requests (getTenderById/Value/Rounds), 167 cards × 3.
    "cejn": SourceBudget(3, frozenset({"cejn-list"}) | _PASS_COMMON),
    # 1 detail GET + 1 not attributed to the pass: the card is requested BEFORE the
    # relevance/property filter (nis/adapter.py:423, :451) and falls into the
    # window of the NEXT processed card. Tolerance 2 — hence, not 1.
    "nis": SourceBudget(2, frozenset({"nis-list"}) | _PASS_COMMON),
    # A list item is the card — there is no separate request.
    "worldbank": SourceBudget(0, frozenset({"wb-list"}) | _PASS_COMMON),
    "ted_balkan": SourceBudget(0, frozenset({"ted-list"}) | _PASS_COMMON),
    "cfcu": SourceBudget(0, frozenset({"cfcu-list"}) | _PASS_COMMON),
}


def source_budget(source_key: str) -> SourceBudget | None:
    """The source budget or ``None`` — a source without a measurement is not checked."""
    return SOURCE_BUDGETS.get(source_key)


def pass_endpoints_for(source_key: str) -> frozenset[str]:
    """Pass endpoints that are subtracted from this source's card window.

    Without a measurement — the previous jnportal set plus robots: subtracting less is not allowed,
    otherwise this source's budget_max would be inflated by the list page.
    """
    budget = source_budget(source_key)
    if budget is None:
        return PASS_SCOPED_ENDPOINTS | _PASS_COMMON
    return budget.pass_endpoints


def tender_request_budget(
    document_requests: int, budget: SourceBudget = JNPORTAL_BUDGET
) -> int:
    """The request budget for a card that downloaded ``document_requests`` files."""
    if not budget.documents:
        return budget.fixed
    capped = min(max(document_requests, 0), DOCUMENTS_MAX_FILES)
    return budget.fixed + capped


def check_tender_budget(
    source_uid: str,
    request_count: int,
    document_requests: int = 0,
    *,
    budget: SourceBudget = JNPORTAL_BUDGET,
) -> str | None:
    """WARNING text if the ``source_uid`` card cost more than the budget.

    ``request_count`` — the price of the card ITSELF: the caller has already subtracted
    the pass requests and list pages (``pass_endpoints_for``).
    ``document_requests`` — how many of them went to downloading files.
    ``budget`` — the source budget (jnportal by default, as before).
    """
    limit = tender_request_budget(document_requests, budget)
    if request_count <= limit:
        return None
    return (
        f"ingest: карточка {source_uid} обошлась в {request_count} запросов "
        f"(бюджет {limit} = {budget.fixed} на карточку + "
        f"{limit - budget.fixed} документов)"
    )


# --------------------------------------------------------------------------- #
#  The completeness of the card enrichment (Indicator 2 — the MAIN one)
# --------------------------------------------------------------------------- #
# The defaults — from a FACT (see the module docstring): the observed maximum of the norm +
# a margin. An env override without an edit of docker-compose (the same technique as
# INGEST_SILENCE_ALERT_HOURS in health.py).
_DEFAULT_DEADLINE_MISSING_PCT = 20.0
_DEFAULT_DESCRIPTION_MISSING_PCT = 20.0
_DEFAULT_AMOUNT_MISSING_PCT = 65.0
# Fewer cards than this number in the pass — the share is too noisy (1 of 1 = 100%
# proves nothing), the threshold is not checked (the same technique as
# _DROP_MIN_PREV in src/parsers/guards.py).
MIN_SAMPLE_FOR_COMPLETENESS_ALERT = 5


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def deadline_missing_threshold_pct() -> float:
    return _env_float(
        "INGEST_COMPLETENESS_DEADLINE_MISSING_PCT", _DEFAULT_DEADLINE_MISSING_PCT
    )


def description_missing_threshold_pct() -> float:
    return _env_float(
        "INGEST_COMPLETENESS_DESCRIPTION_MISSING_PCT", _DEFAULT_DESCRIPTION_MISSING_PCT
    )


def amount_missing_threshold_pct() -> float:
    return _env_float(
        "INGEST_COMPLETENESS_AMOUNT_MISSING_PCT", _DEFAULT_AMOUNT_MISSING_PCT
    )


#: How many example tenders (source_uid + title) we keep for each indicator.
COMPLETENESS_SAMPLE_MAX = 5
#: The title in the alert - no longer than this (the rest - "…").
_SAMPLE_TITLE_MAX = 50
#: Field → metric key in CompletenessCounts.samples.
_COMPLETENESS_FIELDS = ("deadline", "description", "amount")


@dataclass
class CompletenessCounts:
    """Enrichment completeness counter per pass (only the inserted/updated cards -
    touched/skipped carry no new content, counting them would dilute the share).

    ``samples`` - up to :data:`COMPLETENESS_SAMPLE_MAX` tenders PER INDICATOR, whose
    field is empty: ``(source_uid, title)``. By them the alert names the specific
    cards and checks whether they reached the client."""

    total: int = 0
    no_amount: int = 0
    no_deadline: int = 0
    no_description: int = 0
    samples: dict[str, list[tuple[str, str]]] = field(default_factory=dict)

    def add(
        self,
        *,
        amount_original: Any,
        amount_eur: Any,
        deadline_at: Any,
        description: str | None,
        source_uid: str | None = None,
        title: str | None = None,
    ) -> None:
        self.total += 1
        if amount_original is None and amount_eur is None:
            self.no_amount += 1
            self._sample("amount", source_uid, title)
        if deadline_at is None:
            self.no_deadline += 1
            self._sample("deadline", source_uid, title)
        if not description:
            self.no_description += 1
            self._sample("description", source_uid, title)

    def _sample(self, metric: str, source_uid: str | None, title: str | None) -> None:
        bucket = self.samples.setdefault(metric, [])
        if source_uid and len(bucket) < COMPLETENESS_SAMPLE_MAX:
            bucket.append((source_uid, title or ""))

    @property
    def pct_amount(self) -> float:
        return round(100.0 * self.no_amount / self.total, 1) if self.total else 0.0

    @property
    def pct_deadline(self) -> float:
        return round(100.0 * self.no_deadline / self.total, 1) if self.total else 0.0

    @property
    def pct_description(self) -> float:
        return round(100.0 * self.no_description / self.total, 1) if self.total else 0.0


@dataclass
class CompletenessFacts:
    """Facts from the DB for the completeness alert - read AFTER the pass, read-only.

    ``day_*`` - tenders first seen today (Belgrade time), by the same
    emptiness criterion as the loop. ``uuid_by_uid`` - a link to our card
    ``/tender/<uuid>``. ``sent_by_uid`` - notifications with status ``sent`` for 24 h
    for each example: this is what "reached the client". ``sent_source_24h`` - the same
    for the whole source (scale context).

    Three visibility axes per example - SEPARATELY (the client sees not the same as what was sent):
    ``public_by_uid`` - whether it passes the default public list (``_portal_where``
    with ``PortalFilters()``: deadline > now() - a tender without a deadline does not pass);
    ``public_all_by_uid`` - the same with the "all dates" filter (``actual=False``);
    ``outbox_by_uid`` - ``delivery_outbox`` rows of any status (0 = routing has not built rows yet);
    ``feed_by_uid`` - rows in a status that the cabinet feed shows (``FEED_VISIBLE_STATUSES``; ``failed``/``ai_rejected`` do not get into the feed).
    """

    day_total: int = 0
    day_no_deadline: int = 0
    day_no_description: int = 0
    day_no_amount: int = 0
    uuid_by_uid: dict[str, str] = field(default_factory=dict)
    sent_by_uid: dict[str, int] = field(default_factory=dict)
    public_by_uid: dict[str, bool] = field(default_factory=dict)
    public_all_by_uid: dict[str, bool] = field(default_factory=dict)
    outbox_by_uid: dict[str, int] = field(default_factory=dict)
    feed_by_uid: dict[str, int] = field(default_factory=dict)
    sent_source_24h: int = 0


_DAY_STATS_SQL = text("""
    SELECT count(*) AS total,
           count(*) FILTER (WHERE deadline_at IS NULL) AS no_deadline,
           count(*) FILTER (WHERE coalesce(description, '') = '') AS no_description,
           count(*) FILTER (
               WHERE amount_original IS NULL AND amount_eur IS NULL) AS no_amount
    FROM tenders_normalized
    WHERE source_key = :source_key
      AND first_seen_at >= (date_trunc('day', now() AT TIME ZONE 'Europe/Belgrade')
                            AT TIME ZONE 'Europe/Belgrade')
    """)
_SAMPLE_LINKS_SQL = text("""
    SELECT id::text AS tender_id, source_uid
    FROM tenders_normalized
    WHERE source_key = :source_key
      AND source_uid = ANY(CAST(:uids AS text[]))
    """)
_FEED_STATUS_IN = (
    "o.status IN (" + ", ".join(f"'{s}'" for s in FEED_VISIBLE_STATUSES) + ")"
)
# The public list - the same predicate as /tenderi (``_portal_where``, not a copy of the literals):
# by default ``actual=True`` (deadline > now()), the second figure - the "all dates" filter.
_PUBLIC_DEFAULT_WHERE, _PUBLIC_DEFAULT_PARAMS = _portal_where(
    PortalFilters(), cpv_division=None, region_code=None
)
_PUBLIC_ALL_WHERE, _PUBLIC_ALL_PARAMS = _portal_where(
    PortalFilters(actual=False), cpv_division=None, region_code=None
)
_PUBLIC_PARAMS = {**_PUBLIC_DEFAULT_PARAMS, **_PUBLIC_ALL_PARAMS}
# Three axes per example (separately, see CompletenessFacts): the public list -
# above; the cabinet feed - the statuses the cabinet shows (``FEED_VISIBLE_STATUSES``);
# "sent" - sent within 24 h. The predicates of the public list - in a subquery over one table
# (column names without a prefix), otherwise they are ambiguous next to delivery_outbox.
# LEFT JOIN: a tender without delivery rows also gets into the selection (zeros are a fact).
_SAMPLE_DELIVERY_SQL = text(f"""
    SELECT t.source_uid,
           t.in_public,
           t.in_public_all,
           count(o.id) AS outbox,
           count(o.id) FILTER (WHERE {_FEED_STATUS_IN}) AS feed,
           count(o.id) FILTER (
               WHERE o.status = 'sent' AND o.sent_at > now() - interval '24 hours'
           ) AS sent
    FROM (
        SELECT id, source_uid,
               ({_PUBLIC_DEFAULT_WHERE}) AS in_public,
               ({_PUBLIC_ALL_WHERE}) AS in_public_all
        FROM tenders_normalized
        WHERE source_key = :source_key
          AND source_uid = ANY(CAST(:uids AS text[]))
    ) t
    LEFT JOIN delivery_outbox o ON o.tender_id = t.id
    GROUP BY t.source_uid, t.in_public, t.in_public_all
    """)
_SOURCE_SENT_SQL = text("""
    SELECT count(*) AS sent
    FROM delivery_outbox o
    JOIN tenders_normalized t ON t.id = o.tender_id
    WHERE t.source_key = :source_key
      AND o.status = 'sent'
      AND o.sent_at > now() - interval '24 hours'
    """)


async def load_completeness_facts(
    session: Any, source_key: str, counts: CompletenessCounts
) -> CompletenessFacts:
    """Facts for the alert: the day, links to the examples, whether it reached the client. Read-only.

    Called AFTER the pass; the exception is on the caller (contract: observation
    does not break the pass, the alert goes out even without facts)."""
    facts = CompletenessFacts()
    day = (await session.execute(_DAY_STATS_SQL, {"source_key": source_key})).one()
    facts.day_total = int(day.total or 0)
    facts.day_no_deadline = int(day.no_deadline or 0)
    facts.day_no_description = int(day.no_description or 0)
    facts.day_no_amount = int(day.no_amount or 0)
    uids = sorted({uid for pairs in counts.samples.values() for uid, _ in pairs})
    if not uids:
        facts.sent_source_24h = int(
            (
                await session.execute(_SOURCE_SENT_SQL, {"source_key": source_key})
            ).scalar_one()
        )
        return facts
    params = {"source_key": source_key, "uids": uids}
    for row in (await session.execute(_SAMPLE_LINKS_SQL, params)).all():
        facts.uuid_by_uid[row.source_uid] = row.tender_id
    delivery_params = {**params, **_PUBLIC_PARAMS}
    for row in (await session.execute(_SAMPLE_DELIVERY_SQL, delivery_params)).all():
        facts.public_by_uid[row.source_uid] = bool(row.in_public)
        facts.public_all_by_uid[row.source_uid] = bool(row.in_public_all)
        facts.outbox_by_uid[row.source_uid] = int(row.outbox)
        facts.feed_by_uid[row.source_uid] = int(row.feed)
        if row.sent:
            facts.sent_by_uid[row.source_uid] = int(row.sent)
    facts.sent_source_24h = int(
        (
            await session.execute(_SOURCE_SENT_SQL, {"source_key": source_key})
        ).scalar_one()
    )
    return facts


def _short_title(title: str) -> str:
    clean = " ".join((title or "").split())
    if len(clean) <= _SAMPLE_TITLE_MAX:
        return clean
    return clean[: _SAMPLE_TITLE_MAX - 1].rstrip() + "…"


def _client_lines(
    facts: CompletenessFacts, uids: list[str], *, declared: bool | str
) -> list[str]:
    """Three facts about the examples - each on its own line and with its own wording.

    The public list (by default and with "all dates"), the cabinet feed (statuses
    ``FEED_VISIBLE_STATUSES``), the notification (``sent`` within 24 h, per tender). No delivery
    rows - this is a conclusion from the query: routing did not get there OR there are no matches with profiles
    (the alert is built right after the pass), and it does not mean "the client does not see it".
    """
    n = len(uids)
    public_n = sum(1 for uid in uids if facts.public_by_uid.get(uid))
    public_all_n = sum(1 for uid in uids if facts.public_all_by_uid.get(uid))
    outbox_n = sum(1 for uid in uids if facts.outbox_by_uid.get(uid))
    feed_n = sum(1 for uid in uids if facts.feed_by_uid.get(uid))
    sent_tenders_n = sum(1 for uid in uids if facts.sent_by_uid.get(uid))
    lines = [
        f"Публичный список (Сербия): по умолчанию видно {public_n} из {n}; "
        f"с фильтром „все даты“ — {public_all_n} из {n}."
    ]
    if outbox_n == 0:
        lines.append(
            "Лента кабинета: строк доставки нет (маршрутизация не дошла "
            "или совпадений с профилями нет)."
        )
    elif feed_n == 0:
        lines.append(
            f"Лента кабинета: строки доставки есть у {outbox_n} из {n}, "
            "но в ленту не попадают (failed/ai_rejected)."
        )
    else:
        lines.append(f"Лента кабинета: видно {feed_n} из {n}.")
    if not sent_tenders_n:
        lines.append("Уведомление: за 24 ч не ушло ни по одному примеру.")
    elif declared == "if_stated":
        lines.append(f"Уведомление: за 24 ч ушло по {sent_tenders_n} из {n} тендерам.")
    else:
        lines.append(
            f"Уведомление: за 24 ч ушло по {sent_tenders_n} из {n} тендерам "
            "— карточки уходят клиенту пустышкой."
        )
    return lines


def _completeness_alert(
    *,
    source_key: str,
    source_name: str,
    label: str,
    metric: str,
    counts: CompletenessCounts,
    day: tuple[int, int] | None,
    threshold: float,
    declared: bool | str,
    facts: CompletenessFacts | None,
    cabinet_base_url: str,
    public_url: str,
) -> str:
    """The completeness alert text: what, for which period, who and what the client sees, examples,
    one action. ``declared`` - what the source PROMISES (``True`` / ``"if_stated"``).

    We write "empty" ONLY if notifications for the examples really went out (a fact from
    ``delivery_outbox`` for 24 h). Visibility - on three axes (see :func:`_client_lines`),
    without concluding "the client does not see it" from the mere absence of ``sent``.
    """
    missing = {
        "deadline": counts.no_deadline,
        "description": counts.no_description,
        "amount": counts.no_amount,
    }[metric]
    pct = {
        "deadline": counts.pct_deadline,
        "description": counts.pct_description,
        "amount": counts.pct_amount,
    }[metric]
    lines = [
        f"⚠️ TenderSRB · {source_name} [{source_key}]: {label} — {missing} из {counts.total} "
        f"({pct}%) за цикл (проход) > порога {threshold}%."
    ]
    if day is not None:
        day_n, day_total = day
        day_pct = round(100.0 * day_n / day_total, 1) if day_total else 0.0
        lines.append(
            f"За сутки (с 00:00 Белграда, тендеров {day_total}): {day_n} из {day_total} "
            f"({day_pct}%)."
        )
    examples = counts.samples.get(metric, [])
    if facts is None:
        lines.append("Клиент: факты из БД недоступны — сверить вручную.")
    elif examples:
        lines.extend(
            _client_lines(facts, [uid for uid, _ in examples], declared=declared)
        )
    if declared == "if_stated":
        lines.append("Источник указывает это поле не всегда.")
    if examples:
        lines.append("Тендеры:")
        for uid, title in examples:
            tender_id = facts.uuid_by_uid.get(uid) if facts else None
            link = (
                f"{cabinet_base_url}/tender/{tender_id}"
                if tender_id
                else "(карточка не найдена в БД)"
            )
            lines.append(f"• {uid} · {_short_title(title)} → {link}")
    lines.append(f"Действие: сверить с источником: {public_url}")
    return "\n".join(lines)


def build_completeness_alerts(
    source_key: str,
    counts: CompletenessCounts,
    caps: SourceCapabilities | None = None,
    *,
    source_name: str | None = None,
    facts: CompletenessFacts | None = None,
    cabinet_base_url: str = "https://nab.rs",
) -> list[str]:
    """Threshold completeness alerts (Indicator 2) - one text per metric,
    with numbers (value/threshold/sample). An empty sample or a sample smaller than
    :data:`MIN_SAMPLE_FOR_COMPLETENESS_ALERT` - no alerts (too noisy).

    Accounting of the declared (``caps``, by default - the declaration from the adapter registry):
    a field the source declares as absent is not alerted (noise
    from the declaration, not from a card defect); ``if_stated`` - alerted by the same
    threshold, but with honest wording. An unknown source - as before, all fields.

    ``facts`` (see :func:`load_completeness_facts`) adds the date, examples with
    links and the delivery fact; without them the alert still goes out, marked as such.
    """
    if counts.total < MIN_SAMPLE_FOR_COMPLETENESS_ALERT:
        return []
    if caps is None:
        caps = capabilities_by_key().get(source_key)
    name = source_name or source_key
    public_url = caps.public_url if caps is not None else ""
    day_missing: dict[str, int] | None = None
    if facts is not None and facts.day_total:
        day_missing = {
            "deadline": facts.day_no_deadline,
            "description": facts.day_no_description,
            "amount": facts.day_no_amount,
        }
    deadline_mode: bool | str = True if caps is None else caps.deadline
    # The card description - from the notice OR from the tender documentation
    # (jnportal: notice_description=False, but description = the text of the spec, documents_text
    # =True). Declared absent only when there is neither one nor the other.
    description_mode: bool | str = True
    if caps is not None:
        if caps.notice_description is False:
            description_mode = bool(caps.documents_text)
        else:
            description_mode = caps.notice_description
    amount_mode: bool | str = True
    if caps is not None:
        amount_flags: dict[str, bool | str] = {"never": False, "if_stated": "if_stated"}
        amount_mode = amount_flags.get(caps.amount, True)
    checks = (
        (
            "deadline",
            "без дедлайна",
            counts.pct_deadline,
            deadline_missing_threshold_pct(),
            deadline_mode,
        ),
        (
            "description",
            "без описания",
            counts.pct_description,
            description_missing_threshold_pct(),
            description_mode,
        ),
        (
            "amount",
            "без суммы",
            counts.pct_amount,
            amount_missing_threshold_pct(),
            amount_mode,
        ),
    )
    alerts: list[str] = []
    for metric, label, pct, threshold, declared in checks:
        if declared is False or pct <= threshold:
            continue
        day = None
        if day_missing and facts is not None:
            day = (day_missing[metric], facts.day_total)
        alerts.append(
            _completeness_alert(
                source_key=source_key,
                source_name=name,
                label=label,
                metric=metric,
                counts=counts,
                day=day,
                threshold=threshold,
                declared=declared,
                facts=facts,
                cabinet_base_url=cabinet_base_url,
                public_url=public_url,
            )
        )
    return alerts


# --------------------------------------------------------------------------- #
#  Silent loss of documents (Indicator 3)
# --------------------------------------------------------------------------- #
# Any 429 on GetDocument.ashx — the file is lost SILENTLY (the adapter does not retry,
# a source adapter (not published) → return None). Unlike
# completeness (Indicator 2), here there is no “normal” non-zero level — any
# value > 0 deserves an alert at once, without a threshold.
_DOCS_ENDPOINT = "GetDocument.ashx"


def docs_lost_count(stats: PassRequestStats) -> int:
    return stats.status_429_by_endpoint.get(_DOCS_ENDPOINT, 0)


def build_docs_lost_alert(source_key: str, count: int) -> str | None:
    if count <= 0:
        return None
    return (
        f"⚠️ TenderSRB ingest[{source_key}]: {count} документ(ов) потеряно молча "
        f"(429 на {_DOCS_ENDPOINT}, без ретрая) — description ушёл без ТЗ."
    )


# --------------------------------------------------------------------------- #
#  The daily accumulator (Redis) — for src.workers.flow_report
# --------------------------------------------------------------------------- #
_FLOW_TTL_SEC = (
    3 * 24 * 3600
)  # 3 days — survives a restart, does not accumulate forever
# Prefix of the daily HASH field: "budget_over:<source_key>" — overruns per source.
_BUDGET_OVER_PREFIX = "budget_over:"


class FlowMetricsStore:
    """The daily counters of the flow/enrichment — Redis, the same client as
    ``PendingEnrichStore``/``SilenceAlertGate`` (do not create a new one).

    A flat scheme (the project rules — “no nested structures”): one HASH per
    day with numeric fields + two HASHes for the breakdown by endpoint. ``redis=
    None``/a client failure → all methods are no-op (a WARNING on write) — the daily
    summary will undercount the figures, but the pass and the threshold alerts within it do not depend on
    Redis (see the module docstring).
    """

    def __init__(self, redis: Any | None) -> None:
        self._redis = redis

    @staticmethod
    def _totals_key(day: str) -> str:
        return f"flow:{day}:totals"

    @staticmethod
    def _endpoint_429_key(day: str) -> str:
        return f"flow:{day}:429_by_endpoint"

    async def record_pass(
        self,
        day: str,
        *,
        stats: PassRequestStats,
        completeness: CompletenessCounts,
        budget_over_count: int,
        budget_max: int,
        failed: bool = False,
        fail_streak: int = 0,
        budget_over_by_source: dict[str, int] | None = None,
        budget_max_source: str | None = None,
        budget_max_limit: int | None = None,
    ) -> None:
        if self._redis is None:
            return
        totals_key = self._totals_key(day)
        endpoint_key = self._endpoint_429_key(day)
        try:
            await self._redis.hincrby(totals_key, "requests_total", stats.total)
            await self._redis.hincrby(totals_key, "requests_429", stats.status_429)
            await self._redis.hincrby(totals_key, "cards_total", completeness.total)
            await self._redis.hincrby(
                totals_key, "cards_no_amount", completeness.no_amount
            )
            await self._redis.hincrby(
                totals_key, "cards_no_deadline", completeness.no_deadline
            )
            await self._redis.hincrby(
                totals_key, "cards_no_description", completeness.no_description
            )
            await self._redis.hincrby(
                totals_key, "budget_over_count", budget_over_count
            )
            # Overrun breakdown per source: field "budget_over:<source_key>".
            # Zeros are not written — only non-zero ones are shown in the summary.
            for source_key, count in (budget_over_by_source or {}).items():
                if count:
                    await self._redis.hincrby(
                        totals_key, f"{_BUDGET_OVER_PREFIX}{source_key}", count
                    )
            docs_lost = docs_lost_count(stats)
            if docs_lost:
                await self._redis.hincrby(totals_key, "docs_lost", docs_lost)
            # peak_rps/budget_max — the maximum per day among ALL cards (not
            # only those that exceeded the budget), not a sum; Redis cannot do an atomic
            # max over a string field of a HASH without Lua — read-modify-write
            # is acceptable: observability, not money; a race would understate the peak.
            prev = await self._redis.hget(totals_key, "peak_rps")
            prev_rps = int(prev) if prev else 0
            if stats.peak_rps > prev_rps:
                await self._redis.hset(totals_key, "peak_rps", str(stats.peak_rps))
            prev_budget = await self._redis.hget(totals_key, "budget_max")
            prev_budget_max = int(prev_budget) if prev_budget else 0
            if budget_max > prev_budget_max:
                await self._redis.hset(totals_key, "budget_max", str(budget_max))
                # The source and limit of the most expensive card — by the same race as the number.
                await self._redis.hset(
                    totals_key, "budget_max_source", budget_max_source or ""
                )
                await self._redis.hset(
                    totals_key,
                    "budget_max_limit",
                    "" if budget_max_limit is None else str(budget_max_limit),
                )
            # Broken passes (step 3): a single network failure in Telegram does not
            # go away — therefore it MUST be visible HERE, otherwise “distinguishing”
            # would degenerate into “hiding”. The counter per day + the longest streak.
            if failed:
                await self._redis.hincrby(totals_key, "passes_failed", 1)
                prev_streak = await self._redis.hget(totals_key, "fail_streak_max")
                prev_streak_max = int(prev_streak) if prev_streak else 0
                if fail_streak > prev_streak_max:
                    await self._redis.hset(
                        totals_key, "fail_streak_max", str(fail_streak)
                    )
            for name, count in stats.status_429_by_endpoint.items():
                if count:
                    await self._redis.hincrby(endpoint_key, name, count)
            await self._redis.expire(totals_key, _FLOW_TTL_SEC)
            await self._redis.expire(endpoint_key, _FLOW_TTL_SEC)
        except Exception:  # noqa: BLE001 — the accumulator does not break the pass
            logger.warning(
                "flow_observability: Redis unavailable for writing the daily counters"
            )

    async def read_day(self, day: str) -> dict[str, Any]:
        """The day total: numeric fields + the breakdown of 429 by endpoint. Empty/failed
        Redis → all zeros (the summary still goes out, just without these figures)."""
        empty = {
            "requests_total": 0,
            "requests_429": 0,
            "cards_total": 0,
            "cards_no_amount": 0,
            "cards_no_deadline": 0,
            "cards_no_description": 0,
            "budget_over_count": 0,
            "budget_max": 0,
            "budget_over_by_source": {},
            "budget_max_source": None,
            "budget_max_limit": None,
            "docs_lost": 0,
            "peak_rps": 0,
            "passes_failed": 0,
            "fail_streak_max": 0,
            "by_endpoint_429": {},
        }
        if self._redis is None:
            return empty
        try:
            totals = await self._redis.hgetall(self._totals_key(day))
            endpoint = await self._redis.hgetall(self._endpoint_429_key(day))
        except Exception:  # noqa: BLE001
            logger.warning(
                "flow_observability: Redis unavailable for reading the daily counters"
            )
            return empty

        def _decode(v: Any) -> str:
            return v.decode() if isinstance(v, bytes) else v

        totals = {_decode(k): _decode(v) for k, v in (totals or {}).items()}
        endpoint = {_decode(k): int(_decode(v)) for k, v in (endpoint or {}).items()}
        not_numeric = {
            "by_endpoint_429",
            "budget_over_by_source",
            "budget_max_source",
            "budget_max_limit",
        }
        for key in empty:
            if key in not_numeric:
                continue
            empty[key] = int(totals.get(key, 0) or 0)
        empty["by_endpoint_429"] = endpoint
        empty["budget_over_by_source"] = {
            key[len(_BUDGET_OVER_PREFIX) :]: int(value)
            for key, value in totals.items()
            if key.startswith(_BUDGET_OVER_PREFIX) and int(value or 0)
        }
        empty["budget_max_source"] = totals.get("budget_max_source") or None
        raw_limit = totals.get("budget_max_limit") or ""
        empty["budget_max_limit"] = int(raw_limit) if raw_limit else None
        return empty
