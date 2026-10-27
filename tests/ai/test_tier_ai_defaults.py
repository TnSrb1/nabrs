"""AI analysis defaults by plan (owner decision 21.10.2026).

The expectations are literals from the decision table, not through the code under test.
"""

from __future__ import annotations

import pytest

from src.ai import stepwise
from src.ai.stepwise import TenantAi, resolve_max_files, resolve_mode
from src.ai.usage import _TIER_AI_DEFAULTS, _TIER_LIMITS

ENV_AUTO = {"AI_STEPWISE": "auto"}
ENV_OFF = {"AI_STEPWISE": "off"}


def test_table_literals():
    assert _TIER_AI_DEFAULTS == {
        "lite": (None, "off"),
        "starter": (5, "off"),
        "pro": (12, "auto"),
        "business": (30, "auto"),
        "enterprise": (30, "on"),
    }


def test_table_files_within_cap():
    for files, _mode in _TIER_AI_DEFAULTS.values():
        assert files is None or files <= stepwise.MAX_FILES_CAP


def test_every_tier_with_ai_has_finite_file_cap():
    # A plan with AI analysis (standard != 0, None = unlimited is here too) must have a FINITE
    # file ceiling: None = "read all files". starter was (None, "off") - it read more than Pro.
    # The set of plans - as a literal: a new plan will not silently drop out of the check.
    tiers = {t for t, lim in _TIER_LIMITS.items() if lim["standard"] != 0}
    assert tiers == {"starter", "pro", "business", "enterprise"}
    for t in sorted(tiers):
        files, _mode = _TIER_AI_DEFAULTS[t]
        assert type(files) is int and files >= 1, t


@pytest.mark.parametrize(
    "tier,mode",
    [
        ("lite", "off"),
        ("starter", "off"),
        ("pro", "auto"),
        ("business", "auto"),
        ("enterprise", "on"),
    ],
)
def test_tier_default_mode(tier, mode):
    assert resolve_mode(None, ENV_AUTO, tier=tier) == mode


@pytest.mark.parametrize("tier", ["pro", "business", "enterprise"])
def test_env_off_is_kill_switch(tier):
    assert resolve_mode(None, ENV_OFF, tier=tier) == "off"
    assert resolve_mode(None, {}, tier=tier) == "off"


def test_explicit_tenant_value_beats_env_off_and_tier():
    assert resolve_mode("on", ENV_OFF, tier="lite") == "on"
    assert resolve_mode("off", ENV_AUTO, tier="enterprise") == "off"


@pytest.mark.parametrize(
    "tenant,tier,expected",
    [
        (None, "lite", None),
        (None, "starter", 5),
        (None, "pro", 12),
        (None, "business", 30),
        (None, "enterprise", 30),
        (7, "pro", 7),  # an explicit number beats the default
        (7, "lite", 7),
        (None, None, None),
    ],
)
def test_max_files(tenant, tier, expected):
    assert resolve_max_files(tenant, tier) == expected


def test_starter_files_cap_literal():
    assert resolve_max_files(None, "starter") == 5
    assert TenantAi(tier="starter").files == 5


def test_tenant_ai_files_property():
    assert TenantAi(tier="pro").files == 12
    assert TenantAi(max_files=5, tier="pro").files == 5
    assert TenantAi().files is None


def test_env_off_does_not_cut_files_default():
    # the emergency switch concerns the step-by-step mode, not the file ceiling
    assert TenantAi(tier="pro").files == 12
    assert resolve_mode(None, ENV_OFF, tier="pro") == "off"
