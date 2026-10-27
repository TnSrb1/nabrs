""" "Analyze in full": non-step-by-step cache + tenant mode auto|on → a new generation.

The model and DB are stubs. Expectations are literals taken from fixtures.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy.exc import IntegrityError

from src.ai import stepwise, usage
from src.ai.client import AiRetryableError

PLAIN = {"summary": "без шагов"}
STEPPED = {"summary": "по шагам", "stepwise": {"chunks_done": 2, "chunks_total": 2}}


class _Row(SimpleNamespace):
    def __getattr__(self, name):
        return None


class _R:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row

    def all(self):
        return []

    def scalar_one(self):
        return 0


class _Db:
    """Session keyed on an SQL substring: tenant (mode), cached output, tender."""

    def __init__(self, tenant_mode, cached_output, description="Uvod\n\n### a.pdf\nx"):
        self.tenant_mode = tenant_mode
        self.cached_output = cached_output
        self.description = description

    async def execute(self, statement, params=None):
        sql = str(statement)
        row = None
        if "ai_stepwise" in sql:
            row = _Row(
                ai_stepwise=self.tenant_mode,
                ai_max_files=None,
                tier="pro",
                status="active",
            )
        elif "SELECT output FROM tender_ai_analyses" in sql:
            row = _Row(
                output=json.dumps(self.cached_output)
            )  # str, as the driver returns it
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
            )
        elif "FROM ai_usage" in sql:
            row = _Row(count=0)
        return _R(row)

    async def commit(self):
        pass

    async def rollback(self):
        pass


# --- full_replaces_cache ----------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,cached,expected",
    [
        ("on", PLAIN, True),
        ("auto", PLAIN, True),
        ("off", PLAIN, False),
        ("on", STEPPED, False),
    ],
)
async def test_full_replaces_cache(monkeypatch, mode, cached, expected):
    monkeypatch.delenv("AI_STEPWISE", raising=False)
    assert (
        await stepwise.full_replaces_cache(_Db(mode, cached), "tid", "aid") is expected
    )


@pytest.mark.asyncio
async def test_full_replaces_cache_null_mode_follows_env(monkeypatch):
    monkeypatch.setenv("AI_STEPWISE", "off")
    assert await stepwise.full_replaces_cache(_Db(None, PLAIN), "tid", "aid") is False
    monkeypatch.setenv("AI_STEPWISE", "auto")
    assert await stepwise.full_replaces_cache(_Db(None, PLAIN), "tid", "aid") is True


# --- bot: deep ---------------------------------------------------------------- #


async def _run_deep(db, *, force_full, monkeypatch):
    from src.bots import deep_analysis_service as svc

    calls: list[str] = []

    async def fake_analyze_tender(client, request, **kw):
        calls.append(kw["mode"])
        raise AiRetryableError("stop")

    async def fake_cached_output(session, analysis_id):
        return db.cached_output

    monkeypatch.setattr(stepwise, "analyze_tender", fake_analyze_tender)
    with (
        patch.object(svc, "resolve_tenant_id", return_value="tid"),
        patch.object(svc, "cache_lookup", return_value="aid"),
        patch.object(svc, "_load_cached_output", fake_cached_output),
    ):
        res = await svc.run_deep_analysis(
            db, tender_id="t", chat_id=1, force_full=force_full
        )
    return res, calls


@pytest.mark.asyncio
async def test_bot_deep_cache_hit_offers_full_when_tenant_on(monkeypatch):
    monkeypatch.setenv("AI_STEPWISE", "off")
    res, calls = await _run_deep(
        _Db("on", PLAIN), force_full=False, monkeypatch=monkeypatch
    )
    assert res.status == "success" and res.offer_full is True
    assert calls == []  # cache hit — the model is not called, the limit is not spent


@pytest.mark.asyncio
async def test_bot_deep_no_offer_when_tenant_off_or_already_stepwise(monkeypatch):
    monkeypatch.setenv("AI_STEPWISE", "on")  # env is on, but tenant off overrides it
    res, _ = await _run_deep(
        _Db("off", PLAIN), force_full=False, monkeypatch=monkeypatch
    )
    assert res.offer_full is False
    res, _ = await _run_deep(
        _Db("on", STEPPED), force_full=False, monkeypatch=monkeypatch
    )
    assert res.offer_full is False


@pytest.mark.asyncio
async def test_bot_deep_force_full_regenerates_in_mode_on(monkeypatch):
    monkeypatch.setenv("AI_STEPWISE", "off")
    res, calls = await _run_deep(
        _Db("auto", PLAIN), force_full=True, monkeypatch=monkeypatch
    )
    assert res.status == "model_busy"  # reached the model instead of a cache hit
    assert calls == ["on"]


@pytest.mark.asyncio
async def test_bot_deep_force_full_ignored_when_tenant_off(monkeypatch):
    """A callback/URL alone does not open a paid generation: mode off → a normal cache hit."""
    monkeypatch.setenv("AI_STEPWISE", "off")
    res, calls = await _run_deep(
        _Db("off", PLAIN), force_full=True, monkeypatch=monkeypatch
    )
    assert res.status == "success" and calls == []


# --- bot: checklist ------------------------------------------------------------ #


@pytest.mark.asyncio
async def test_bot_checklist_force_full_and_offer(monkeypatch):
    from src.bots import compliance_checklist_service as svc

    calls: list[str] = []

    async def fake_analyze_tender(client, request, **kw):
        calls.append(kw["mode"])
        raise AiRetryableError("stop")

    monkeypatch.setattr(stepwise, "analyze_tender", fake_analyze_tender)
    monkeypatch.setenv("AI_STEPWISE", "off")
    db = _Db("on", PLAIN)

    async def fake_cached_output(session, analysis_id):
        return PLAIN

    with (
        patch.object(svc, "resolve_tenant_id", return_value="tid"),
        patch.object(svc, "cache_lookup", return_value="aid"),
        patch.object(svc, "_load_cached_output", fake_cached_output),
        patch.object(svc, "_render_checklist", return_value="<b>x</b>"),
        patch.object(svc, "build_track_record_context", return_value=""),
    ):
        hit = await svc.run_compliance_checklist(db, tender_id="t", chat_id=1)
        forced = await svc.run_compliance_checklist(
            db, tender_id="t", chat_id=1, force_full=True
        )
    assert hit.status == "success" and hit.offer_full is True
    assert forced.status == "model_busy" and calls == ["on"]


# --- web: precheck ------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_web_precheck_force_full_passes_only_when_it_replaces(monkeypatch):
    from src.api.cabinet import tender_ai_generate as gen

    monkeypatch.setenv("AI_STEPWISE", "off")

    async def pre(db, **kw):
        with (
            patch.object(gen.repo, "set_tenant", return_value=None),
            patch.object(gen, "load_tenant_access", return_value=(False, "pro")),
            patch.object(gen, "cache_lookup", return_value="aid"),
        ):
            return await gen.precheck_generation(
                db, tid="tid", tender_id="t", profile_id="p", level="deep", **kw
            )

    assert await pre(_Db("on", PLAIN)) == gen.STATUS_ALREADY
    assert await pre(_Db("on", PLAIN), force_full=True) == gen.STATUS_OK
    assert await pre(_Db("off", PLAIN), force_full=True) == gen.STATUS_ALREADY
    assert await pre(_Db("on", STEPPED), force_full=True) == gen.STATUS_ALREADY


# --- finalize: replace in place ---------------------------------------------------- #


class _FinDb:
    def __init__(self, stale_hit, full_hit):
        self.stale_hit, self.full_hit = stale_hit, full_hit
        self.sqls: list[str] = []

    async def execute(self, statement, params=None):
        sql = str(statement)
        self.sqls.append(sql)
        if "INSERT INTO tender_ai_analyses" in sql:
            raise IntegrityError("dup", None, Exception())
        if "FROM tenders_normalized t" in sql and "UPDATE tender_ai_analyses" in sql:
            return _R(_Row(id="stale-id") if self.stale_hit else None)
        if "UPDATE tender_ai_analyses" in sql:
            return _R(_Row(id="full-id") if self.full_hit else None)
        return _R(None)

    async def rollback(self):
        pass

    async def commit(self):
        pass


def _result():
    return SimpleNamespace(
        output={"stepwise": {}},
        model="m",
        tokens_input=1,
        tokens_output=2,
        tokens_cached=0,
        cost_usd=0.01,
    )


@pytest.mark.asyncio
async def test_finalize_replace_unstepwise_updates_in_place(monkeypatch):
    async def noop(session):
        pass

    monkeypatch.setattr(usage, "restore_tenant", noop)
    db = _FinDb(stale_hit=False, full_hit=True)
    got = await usage.finalize_with_insert(
        db,
        tender_id="t",
        profile_id=None,
        tenant_id="tid",
        level="deep",
        result=_result(),
        replace_unstepwise=True,
    )
    assert got == "full-id"
    updates = [s for s in db.sqls if "UPDATE tender_ai_analyses" in s]
    assert len(updates) == 2  # first the "stale" path, then the full one
    assert "output -> 'stepwise'" in updates[1]


@pytest.mark.asyncio
async def test_finalize_without_flag_never_uses_full_refresh(monkeypatch):
    async def noop(session):
        pass

    async def no_cache(*a, **k):
        return None

    monkeypatch.setattr(usage, "restore_tenant", noop)
    monkeypatch.setattr(usage, "cache_lookup", no_cache)
    db = _FinDb(stale_hit=False, full_hit=True)
    got = await usage.finalize_with_insert(
        db,
        tender_id="t",
        profile_id=None,
        tenant_id="tid",
        level="deep",
        result=_result(),
    )
    assert got is None
    assert len([s for s in db.sqls if "UPDATE tender_ai_analyses" in s]) == 1


# --- web: button in the template --------------------------------------------------------- #


def _render_offer(**ctx):
    from src.api.templating import templates

    base = dict(
        t=SimpleNamespace(slot_full_hint="HINT", slot_full_cta="CTA"),
        level="deep",
        tender_id="tt",
        profile_id="pp",
    )
    base.update(ctx)
    return templates.get_template("_ai_full_offer.html").render(**base)


def test_offer_template_renders_post_with_full_flag_only_when_offered():
    html = _render_offer(full_offer={"deep": True})
    assert 'hx-post="/app/tenders/tt/generate/deep?profile_id=pp&full=1"' in html
    assert 'hx-target="#ai-slot-deep"' in html
    assert _render_offer(full_offer={"deep": False}).strip() == ""
    assert _render_offer(full_offer=None).strip() == ""
    assert _render_offer(full_offer={"checklist": True}).strip() == ""
