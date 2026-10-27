"""Admin panel: the switch of the add-on "Archive and analytics" (0060, owner 22.10)."""

from __future__ import annotations

import pytest

from src.api.main import app
from tests.api.test_admin_ai_settings import _T2, _U2, _AiDb, _client


def teardown_function():
    app.dependency_overrides.clear()


class _Rows:
    def __init__(self, rows=(), scalar=None):
        self._rows, self._scalar = list(rows), scalar

    def all(self):
        return self._rows

    def scalar_one(self):
        return self._scalar


class _AddonDb(_AiDb):
    """On top of the fake AI settings: the archive_addon column and the audit."""

    def __init__(self):
        super().__init__()
        self.addon = {_T2: False}
        self.addon_writes = []

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        if "app_admin_tenant_archive" in sql:
            from types import SimpleNamespace

            return _Rows(
                SimpleNamespace(tenant_id=t, archive_addon=self.addon[t])
                for t in params["tids"]
                if t in self.addon
            )
        if "app_admin_set_archive_addon" in sql:
            self.addon_writes.append(params)
            n = 0
            for t in params["tids"]:
                if t in self.addon:
                    self.addon[t] = params["on"]
                    n += 1
            return _Rows(scalar=n)
        return await super().execute(stmt, params)


def test_toggle_on_writes_flag_and_audits_before_after():
    db = _AddonDb()
    resp = _client(db).post(f"/admin/users/{_U2}/set-archive-addon", data={"on": "1"})
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/admin/users/{_U2}"
    assert db.addon[_T2] is True
    import json

    assert json.loads(db.audit[-1]["details"]) == {
        "before_archive_addon": False,
        "after_archive_addon": True,
    }
    assert db.audit[-1]["action"] == "set_archive_addon"


def test_toggle_off():
    db = _AddonDb()
    db.addon[_T2] = True
    _client(db).post(f"/admin/users/{_U2}/set-archive-addon", data={"on": "0"})
    assert db.addon[_T2] is False


@pytest.mark.parametrize("bad", ["", "2", "true", "yes"])
def test_bad_value_is_422_and_writes_nothing(bad):
    db = _AddonDb()
    resp = _client(db).post(f"/admin/users/{_U2}/set-archive-addon", data={"on": bad})
    assert resp.status_code == 422
    assert db.addon_writes == []


def test_unknown_user_is_404():
    db = _AddonDb()
    resp = _client(db).post(
        "/admin/users/ffffffff-0000-0000-0000-000000000009/set-archive-addon",
        data={"on": "1"},
    )
    assert resp.status_code == 404
    assert db.addon_writes == []


def test_sql_function_does_not_touch_tier_or_access():
    """The add-on is a window flag; the plan and the access term stay as they were (the body of the SQL function)."""
    from pathlib import Path

    mig = Path("alembic/versions/0060_archive_addon.py").read_text()
    body = mig.split("CREATE FUNCTION app_admin_set_archive_addon")[1].split("$$")[1]
    assert "archive_addon" in body
    assert "access_until" not in body and "tier" not in body
