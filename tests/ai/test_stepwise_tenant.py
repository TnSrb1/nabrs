"""Step-by-step analysis mode and file count PER TENANT (migration 0059).

No model, no DB: the client is a stub, the session is a router on the SQL text.
Expectations are literals (5 documents → 2), not taken from the code under test.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.ai import stepwise
from src.ai.client import AiRetryableError, AnalysisRequest
from src.ai.stepwise import (
    TenantAi,
    analyze_for_tenant,
    limit_files,
    offer_full,
    resolve_mode,
)

FIVE_DOCS = "Uvod u tender.\n\n" + "\n\n".join(
    f"### dok{i}.pdf\nSadržaj dokumenta broj {i}." for i in range(1, 6)
)


# --- resolve_mode ----------------------------------------------------------- #


def test_resolve_null_inherits_env_off():
    assert resolve_mode(None, {"AI_STEPWISE": "off"}) == "off"


def test_resolve_null_inherits_env_on():
    assert resolve_mode(None, {"AI_STEPWISE": "on"}) == "on"


def test_resolve_null_inherits_empty_env_as_off():
    assert resolve_mode(None, {}) == "off"


def test_resolve_tenant_on_overrides_env_off():
    assert resolve_mode("on", {"AI_STEPWISE": "off"}) == "on"


def test_resolve_tenant_off_overrides_env_on():
    assert resolve_mode("off", {"AI_STEPWISE": "on"}) == "off"


def test_resolve_tenant_auto_overrides_env_off():
    assert resolve_mode("auto", {"AI_STEPWISE": "off"}) == "auto"


def test_resolve_garbage_tenant_value_falls_back_to_env():
    assert resolve_mode("bogus", {"AI_STEPWISE": "auto"}) == "auto"


# --- limit_files ------------------------------------------------------------ #


def test_limit_files_keeps_first_two_of_five_and_preamble():
    out = limit_files(FIVE_DOCS, 2)
    assert out.startswith("Uvod u tender.")
    assert out.count("### ") == 2
    assert "### dok1.pdf" in out and "### dok2.pdf" in out
    assert "dok3.pdf" not in out and "broj 3" not in out
    assert "broj 2." in out  # the second block is intact


def test_limit_files_none_and_enough_are_noop():
    assert limit_files(FIVE_DOCS, None) == FIVE_DOCS
    assert limit_files(FIVE_DOCS, 5) == FIVE_DOCS
    assert limit_files(FIVE_DOCS, 30) == FIVE_DOCS
    assert limit_files(None, 2) is None


def test_limit_files_one_keeps_preamble_and_first_block():
    out = limit_files(FIVE_DOCS, 1)
    assert out.count("### ") == 1
    assert out.startswith("Uvod u tender.")


# --- offer_full ------------------------------------------------------------- #


@pytest.mark.parametrize(
    "mode,output,expected",
    [
        ("auto", {"verdict": "x"}, True),
        ("on", {"verdict": "x"}, True),
        ("off", {"verdict": "x"}, False),
        (None, {"verdict": "x"}, False),  # env is empty → off
        ("on", {"stepwise": {"chunks_done": 1, "chunks_total": 1}}, False),
        ("on", None, False),
    ],
)
def test_offer_full(monkeypatch, mode, output, expected):
    monkeypatch.delenv("AI_STEPWISE", raising=False)
    assert offer_full(TenantAi(stepwise=mode), output) is expected


# --- analyze_for_tenant ------------------------------------------------------ #


class _Router:
    """Session: answers the tenant-settings query with a row, everything else with nothing."""

    def __init__(self, stepwise_value, max_files):
        self.row = SimpleNamespace(
            ai_stepwise=stepwise_value,
            ai_max_files=max_files,
            tier="pro",
            status="active",
        )

    async def execute(self, statement, params=None):
        sql = str(statement)
        assert "ai_stepwise" in sql, f"unexpected query: {sql[:60]}"
        row = self.row

        class _R:
            def first(self_inner):
                return row

        return _R()


async def _spy(monkeypatch):
    seen: dict = {}

    async def fake_analyze_tender(client, request, **kw):
        seen["mode"] = kw.get("mode")
        seen["description"] = request.description
        raise AiRetryableError("stop")

    monkeypatch.setattr(stepwise, "analyze_tender", fake_analyze_tender)
    return seen


async def _run(session, **kw):
    req = AnalysisRequest(level="deep", title="T", description=FIVE_DOCS)
    with pytest.raises(AiRetryableError):
        await analyze_for_tenant(session, "tid", object(), req, record_spend=None, **kw)


@pytest.mark.asyncio
async def test_analyze_for_tenant_passes_tenant_mode_and_trims(monkeypatch):
    monkeypatch.setenv("AI_STEPWISE", "off")
    seen = await _spy(monkeypatch)
    await _run(_Router("on", 2))
    assert seen["mode"] == "on"
    assert seen["description"].count("### ") == 2


@pytest.mark.asyncio
async def test_analyze_for_tenant_null_inherits_env_and_keeps_all(monkeypatch):
    monkeypatch.setenv("AI_STEPWISE", "off")
    seen = await _spy(monkeypatch)
    await _run(_Router(None, None))
    assert seen["mode"] == "off"
    assert seen["description"] == FIVE_DOCS


@pytest.mark.asyncio
async def test_analyze_for_tenant_force_full_is_on(monkeypatch):
    monkeypatch.setenv("AI_STEPWISE", "off")
    seen = await _spy(monkeypatch)
    await _run(_Router("auto", None), force_full=True)
    assert seen["mode"] == "on"


@pytest.mark.asyncio
async def test_analyze_for_tenant_force_full_keeps_off_when_env_off(monkeypatch):
    """Tenant NULL + env off: "Analyze in full" does not enable the paid mode."""
    monkeypatch.setenv("AI_STEPWISE", "off")
    seen = await _spy(monkeypatch)
    await _run(_Router(None, None), force_full=True)
    assert seen["mode"] == "off"


# --- three call sites: the tenant mode reaches the model ------------------------ #


class _Row(SimpleNamespace):
    def __getattr__(self, name):  # missing columns → None
        return None


class _SqlRouter:
    """Universal session for the bot/web services: an answer by SQL substring."""

    def __init__(self, tenant_mode, max_files, description):
        self.tenant_mode, self.max_files = tenant_mode, max_files
        self.description = description
        self.executed: list[str] = []

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.executed.append(sql)
        row = None
        if "ai_stepwise" in sql:
            row = _Row(
                ai_stepwise=self.tenant_mode,
                ai_max_files=self.max_files,
                tier="pro",
                status="active",
            )
        elif "FROM tenants" in sql and "tier" in sql:
            row = _Row(tier="pro", status="active", access_until=None)
        elif "FROM profiles" in sql:
            row = _Row(id="pppp0000-0000-0000-0000-000000000001", target_language="ru")
        elif "FROM tenders_normalized" in sql and "title" in sql:
            row = _Row(
                title="T",
                description=self.description,
                documents=None,
                country_name="Srbija",
                tenant_id="tid",
            )
        elif "FROM ai_usage" in sql:
            row = _Row(count=0)

        class _R:
            def first(self_inner):
                return row

            def all(self_inner):
                return []

            def scalar_one(self_inner):
                return 0

            def scalar(self_inner):
                return 0

        return _R()

    async def commit(self):
        pass

    async def rollback(self):
        pass


async def _capture_modes(monkeypatch, call):
    monkeypatch.setenv("AI_STEPWISE", "off")
    seen: dict = {}

    async def fake_analyze_tender(client, request, **kw):
        seen["mode"] = kw.get("mode")
        seen["description"] = request.description
        raise AiRetryableError("stop")

    monkeypatch.setattr(stepwise, "analyze_tender", fake_analyze_tender)
    await call()
    return seen


@pytest.mark.asyncio
async def test_bot_deep_uses_tenant_mode_and_file_cap(monkeypatch):
    from src.bots import deep_analysis_service as svc

    s = _SqlRouter("on", 2, FIVE_DOCS)

    async def call():
        with patch.object(svc, "resolve_tenant_id", return_value="tid"):
            with patch.object(svc, "cache_lookup", return_value=None):
                res = await svc.run_deep_analysis(s, tender_id="t", chat_id=1)
        assert res.status == "model_busy"

    seen = await _capture_modes(monkeypatch, call)
    assert seen["mode"] == "on"
    assert seen["description"].count("### ") == 2


@pytest.mark.asyncio
async def test_bot_checklist_uses_tenant_mode_and_file_cap(monkeypatch):
    from src.bots import compliance_checklist_service as svc

    s = _SqlRouter("auto", 3, FIVE_DOCS)

    async def call():
        with patch.object(svc, "resolve_tenant_id", return_value="tid"):
            with patch.object(svc, "cache_lookup", return_value=None):
                with patch.object(svc, "build_track_record_context", return_value=""):
                    res = await svc.run_compliance_checklist(
                        s, tender_id="t", chat_id=1
                    )
        assert res.status == "model_busy"

    seen = await _capture_modes(monkeypatch, call)
    assert seen["mode"] == "auto"
    assert seen["description"].count("### ") == 3


@pytest.mark.asyncio
async def test_web_generate_uses_tenant_mode_and_file_cap(monkeypatch):
    from src.api.cabinet import tender_ai_generate as gen

    s = _SqlRouter("on", 2, FIVE_DOCS)

    async def call():
        async def no_lock(*a, **k):
            return True

        with patch.object(gen, "_try_generation_lock", no_lock):
            with patch.object(gen, "cache_lookup", return_value=None):
                with patch.object(gen.repo, "set_tenant", return_value=None):
                    with patch.object(
                        gen,
                        "load_tenant_access",
                        return_value=(False, "pro"),
                    ):
                        status = await gen.generate_artifact(
                            s,
                            tid="tid",
                            tender_id="t",
                            profile_id="pppp0000-0000-0000-0000-000000000001",
                            level="deep",
                            ai_client=object(),
                        )
        assert status == gen.STATUS_MODEL_BUSY

    seen = await _capture_modes(monkeypatch, call)
    assert seen["mode"] == "on"
    assert seen["description"].count("### ") == 2


@pytest.mark.asyncio
async def test_analyze_for_tenant_writes_coverage_with_tier_files_default(monkeypatch):
    """Pro without an explicit setting → ceiling 12 (5 files intact); coverage is written to output."""
    monkeypatch.setenv("AI_STEPWISE", "off")
    docs = [{"name": f"dok{i}.pdf", "extracted": "ok"} for i in range(1, 6)]
    docs.append({"name": "scan.tif", "extracted": "needs_ocr"})
    seen: dict = {}

    async def fake_analyze_tender(client, request, **kw):
        seen["description"] = request.description
        return SimpleNamespace(output={"summary": "x"})

    monkeypatch.setattr(stepwise, "analyze_tender", fake_analyze_tender)
    res = await analyze_for_tenant(
        _Router(None, None),
        "tid",
        object(),
        AnalysisRequest(level="deep", title="T", description=FIVE_DOCS),
        record_spend=None,
        documents=docs,
    )
    assert seen["description"] == FIVE_DOCS
    assert res.output["coverage"] == {
        "total": 6,
        "read": 5,
        "partial": 0,
        "card_only": False,
        "unread": [{"name": "scan.tif", "status": "needs_ocr"}],
        "unread_more": 0,
    }


@pytest.mark.asyncio
async def test_pro_env_off_kill_switch_but_files_default_applies(monkeypatch):
    """Pro, tenant NULL, env off: no step-by-step mode, the file ceiling - the plan default (12)."""
    monkeypatch.setenv("AI_STEPWISE", "off")
    seen = await _spy(monkeypatch)
    many = "Uvod\n\n" + "\n\n".join(f"### d{i}.pdf\nx{i}" for i in range(15))
    req = AnalysisRequest(level="deep", title="T", description=many)
    with pytest.raises(AiRetryableError):
        await analyze_for_tenant(
            _Router(None, None), "tid", object(), req, record_spend=None
        )
    assert seen["mode"] == "off"
    assert seen["description"].count("### ") == 12


@pytest.mark.asyncio
async def test_pro_env_auto_uses_tier_mode(monkeypatch):
    monkeypatch.setenv("AI_STEPWISE", "auto")
    seen = await _spy(monkeypatch)
    await _run(_Router(None, None))
    assert seen["mode"] == "auto"
