"""Bot registration gets a trial period, not unlimited access (owner 26.10).

Previously ``create_subscriber`` wrote tenant ``lite``+``trial`` WITHOUT ``access_until``:
NULL = "active forever" (``src/domain/access.py``), and the bot subscriber lived on Pro
with no term. Web registration (``auth_service``) sets ``trial_until`` and
``access_until`` = now + TRIAL_DAYS; the bot - the same term, from the same source.

The DB is not touched: the mock session intercepts add()/flush()/commit().
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.api.config import get_cabinet_settings
from src.bots.telegram import create_subscriber


def _fake_session() -> AsyncMock:
    session = AsyncMock()
    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.execute = AsyncMock()  # set_current_tenant + default_source_keys
    return session


def _added(session):
    return [call.args[0] for call in session.add.call_args_list]


async def _tenant_after_create():
    session = _fake_session()
    before = datetime.now(timezone.utc)
    await create_subscriber(
        session,
        telegram_id=424242,
        language="ru",
        keywords=["дорога"],
        region_codes=["RS-00"],
    )
    after = datetime.now(timezone.utc)
    tenant = next(o for o in _added(session) if type(o).__name__ == "Tenant")
    return tenant, before, after


@pytest.mark.asyncio
async def test_create_subscriber_access_until_is_trial_not_null():
    tenant, before, after = await _tenant_after_create()
    assert tenant.access_until is not None, "NULL = unlimited: the trial period is lost"
    # 30 days - TRIAL_DAYS by default (CabinetSettings), from the moment of registration
    assert (
        before + timedelta(days=30) <= tenant.access_until <= after + timedelta(days=30)
    )


@pytest.mark.asyncio
async def test_create_subscriber_trial_until_equals_access_until():
    tenant, _, _ = await _tenant_after_create()
    assert tenant.trial_until is not None
    assert tenant.trial_until == tenant.access_until


@pytest.mark.asyncio
async def test_create_subscriber_trial_days_come_from_settings(monkeypatch):
    """The term - from the settings (TRIAL_DAYS), not the literal 30 in the bot."""
    monkeypatch.setattr(get_cabinet_settings(), "trial_days", 7)
    tenant, before, after = await _tenant_after_create()
    assert (
        before + timedelta(days=7) <= tenant.access_until <= after + timedelta(days=7)
    )
