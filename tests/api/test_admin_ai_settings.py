"""Admin: per-tenant step-by-step AI analysis mode and file count (0059).

Individually (card) and in bulk (/admin/users/bulk-ai). The session is a FakeSession
that answers the 0059 SECURITY DEFINER calls by SQL text and keeps an in-memory "database".
Expectations are literals.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.api import deps
from src.api.admin import admin_service as svc
from src.api.config import CabinetSettings
from src.api.main import app
from tests.api.conftest import FakeResult, FakeSession, make_session_factory

_OPERATOR = "admin@example.com"
_ADMIN_UID = "aaaa0000-0000-0000-0000-000000000001"
_ADMIN_TID = "bbbb0000-0000-0000-0000-000000000002"
# three users = three tenants (1:1, as in production)
_USERS = {
    "u1000000-0000-0000-0000-000000000001": "t1000000-0000-0000-0000-000000000001",
    "u2000000-0000-0000-0000-000000000002": "t2000000-0000-0000-0000-000000000002",
    "u3000000-0000-0000-0000-000000000003": "t3000000-0000-0000-0000-000000000003",
}
_U1, _U2, _U3 = list(_USERS)
_T1, _T2, _T3 = list(_USERS.values())


class _AiDb(FakeSession):
    """FakeSession + a "tenants table" for the 0059 functions."""

    def __init__(self):
        super().__init__(results=[FakeResult(items=[SimpleNamespace(email=_OPERATOR)])])
        self.tenants = {t: (None, None) for t in _USERS.values()}
        self.tenants[_T2] = ("on", 5)  # already configured — for "was → became"
        self.audit: list[dict] = []
        self.set_calls: list[dict] = []

    async def execute(self, statement, params=None):
        sql = str(statement)
        if "app_admin_get_user" in sql:
            self.executed.append((sql, params))
            uid = params["uid"]
            if uid == _ADMIN_UID:
                return FakeResult(
                    items=[SimpleNamespace(**_row(uid, _ADMIN_TID, _OPERATOR))]
                )
            if uid not in _USERS:
                return FakeResult()
            return FakeResult(
                items=[SimpleNamespace(**_row(uid, _USERS[uid], f"{uid[:2]}@x.rs"))]
            )
        if "app_admin_tenant_ai" in sql:
            self.executed.append((sql, params))
            return FakeResult(
                items=[
                    SimpleNamespace(tenant_id=t, ai_stepwise=m, ai_max_files=f)
                    for t, (m, f) in self.tenants.items()
                    if t in params["tids"]
                ]
            )
        if "app_admin_set_tenant_ai" in sql:
            self.executed.append((sql, params))
            self.set_calls.append(params)
            n = 0
            for t in params["tids"]:
                if t not in self.tenants:
                    continue
                m, f = self.tenants[t]
                if params["set_mode"]:
                    m = params["mode"]
                if params["set_files"]:
                    f = params["files"]
                self.tenants[t] = (m, f)
                n += 1
            return FakeResult(scalar=n)
        if "app_admin_write_audit" in sql:
            self.executed.append((sql, params))
            self.audit.append(params)
            return FakeResult()
        if "total_all_time" in sql:
            return FakeResult(
                items=[SimpleNamespace(total_all_time=1, total_month=1, total_day=1)]
            )
        if "app_admin_users_total" in sql:
            return FakeResult(scalar=3)
        if "app_admin_list_users" in sql:
            self.executed.append((sql, params))
            return FakeResult(
                items=[
                    SimpleNamespace(**_row(u, t, f"{u[:2]}@x.rs"))
                    for u, t in _USERS.items()
                ]
            )
        return await super().execute(statement, params)


def _row(uid, tid, email):
    return dict(
        id=uid,
        email=email,
        created_at=None,
        tenant_id=tid,
        tier="pro",
        access_until=None,
        profile_count=0,
        deleted_at=None,
    )


def _client(db):
    app.dependency_overrides[deps.get_session_factory] = lambda: make_session_factory(
        db
    )
    app.dependency_overrides[deps.get_optional_session] = lambda: {
        "uid": _ADMIN_UID,
        "tid": _ADMIN_TID,
    }
    app.dependency_overrides[deps.get_settings] = lambda: CabinetSettings(
        CABINET_ADMIN_EMAILS=_OPERATOR
    )
    return TestClient(app, follow_redirects=False)


def teardown_function():
    app.dependency_overrides.clear()


def _audit_details(db):
    return {a["target_tenant"]: json.loads(a["details"]) for a in db.audit}


# --- bulk ------------------------------------------------------------------- #


def test_bulk_changes_exactly_checked_rows_and_audits_each():
    db = _AiDb()
    resp = _client(db).post(
        "/admin/users/bulk-ai", data={"uid": [_U1, _U3], "mode": "auto", "files": "4"}
    )
    assert resp.status_code == 303
    assert db.tenants[_T1] == ("auto", 4)
    assert db.tenants[_T3] == ("auto", 4)
    assert db.tenants[_T2] == ("on", 5)  # not checked — not touched
    assert sorted(a["target_tenant"] for a in db.audit) == [_T1, _T3]
    assert all(a["action"] == "set_ai_settings" for a in db.audit)
    assert _audit_details(db)[_T1] == {
        "before_ai_stepwise": None,
        "after_ai_stepwise": "auto",
        "before_ai_max_files": None,
        "after_ai_max_files": 4,
    }
    assert db.committed == 1  # the mutation and the audit are one transaction


def test_bulk_keep_mode_touches_only_files():
    db = _AiDb()
    _client(db).post(
        "/admin/users/bulk-ai", data={"uid": [_U2], "mode": "keep", "files": "0"}
    )
    assert db.tenants[_T2] == ("on", None)  # mode saved, files cleared
    assert _audit_details(db)[_T2] == {
        "before_ai_max_files": 5,
        "after_ai_max_files": None,
    }


def test_bulk_inherit_resets_mode_to_null():
    db = _AiDb()
    _client(db).post("/admin/users/bulk-ai", data={"uid": [_U2], "mode": "inherit"})
    assert db.tenants[_T2] == (None, 5)


def test_bulk_all_filter_applies_to_every_match_not_just_checked():
    db = _AiDb()
    resp = _client(db).post(
        "/admin/users/bulk-ai",
        data={"all_filter": "1", "mode": "off", "files": "", "uid": [_U1]},
    )
    assert resp.status_code == 303
    assert [db.tenants[t][0] for t in (_T1, _T2, _T3)] == ["off", "off", "off"]
    assert len(db.audit) == 3


def test_bulk_all_filter_respects_search():
    db = _AiDb()
    _client(db).post(
        "/admin/users/bulk-ai", data={"all_filter": "1", "q": "u2@", "mode": "auto"}
    )
    assert db.tenants[_T2][0] == "auto"
    assert db.tenants[_T1][0] is None and db.tenants[_T3][0] is None


@pytest.mark.parametrize(
    "data",
    [
        {"uid": [_U1], "mode": "turbo"},
        {"uid": [_U1], "mode": "keep", "files": "31"},
        {"uid": [_U1], "mode": "keep", "files": "abc"},
        {"uid": [_U1], "mode": "keep", "files": ""},  # nothing to change
        {"mode": "on"},  # nobody selected
    ],
)
def test_bulk_invalid_is_422_and_writes_nothing(data):
    db = _AiDb()
    resp = _client(db).post("/admin/users/bulk-ai", data=data)
    assert resp.status_code == 422
    assert db.set_calls == [] and db.audit == []


def test_bulk_non_admin_is_403():
    fs = FakeSession(results=[FakeResult(items=[SimpleNamespace(email="u@x.rs")])])
    app.dependency_overrides[deps.get_session_factory] = lambda: make_session_factory(
        fs
    )
    app.dependency_overrides[deps.get_optional_session] = lambda: {
        "uid": _U1,
        "tid": _T1,
    }
    app.dependency_overrides[deps.get_settings] = lambda: CabinetSettings(
        CABINET_ADMIN_EMAILS=_OPERATOR
    )
    resp = TestClient(app, follow_redirects=False).post(
        "/admin/users/bulk-ai", data={"uid": [_U1], "mode": "on"}
    )
    assert resp.status_code == 403
    assert not any("app_admin_set_tenant_ai" in s for s, _ in fs.executed)


def test_bulk_anonymous_is_redirected():
    fs = FakeSession()
    app.dependency_overrides[deps.get_session_factory] = lambda: make_session_factory(
        fs
    )
    app.dependency_overrides[deps.get_optional_session] = lambda: None
    app.dependency_overrides[deps.get_settings] = lambda: CabinetSettings(
        CABINET_ADMIN_EMAILS=_OPERATOR
    )
    resp = TestClient(app, follow_redirects=False).post(
        "/admin/users/bulk-ai", data={"uid": [_U1], "mode": "on"}
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/admin/login")


# --- individually ---------------------------------------------------------- #


def test_single_set_mode_audits_before_after():
    db = _AiDb()
    resp = _client(db).post(f"/admin/users/{_U2}/set-ai-mode", data={"mode": "off"})
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/admin/users/{_U2}"
    assert db.tenants[_T2] == ("off", 5)
    assert _audit_details(db)[_T2] == {
        "before_ai_stepwise": "on",
        "after_ai_stepwise": "off",
    }


def test_single_set_files_empty_clears_limit():
    db = _AiDb()
    _client(db).post(f"/admin/users/{_U2}/set-ai-files", data={"files": ""})
    assert db.tenants[_T2] == ("on", None)


def test_single_invalid_values_are_422():
    for path, data in (
        ("set-ai-mode", {"mode": "x"}),
        ("set-ai-files", {"files": "99"}),
    ):
        db = _AiDb()
        resp = _client(db).post(f"/admin/users/{_U1}/{path}", data=data)
        assert resp.status_code == 422
        assert db.set_calls == []


def test_single_unknown_user_is_404():
    db = _AiDb()
    resp = _client(db).post(
        "/admin/users/ffffffff-0000-0000-0000-000000000009/set-ai-mode",
        data={"mode": "on"},
    )
    assert resp.status_code == 404


# --- service and list -------------------------------------------------------- #


@pytest.mark.asyncio
async def test_service_rejects_bad_values_before_write():
    db = _AiDb()
    with pytest.raises(ValueError):
        await svc.set_tenant_ai(db, admin_uid="a", tenant_ids=[_T1], mode="turbo")
    with pytest.raises(ValueError):
        await svc.set_tenant_ai(db, admin_uid="a", tenant_ids=[_T1], max_files=0)
    assert db.set_calls == []


def test_users_list_shows_checkboxes_and_current_mode():
    db = _AiDb()
    resp = _client(db).get("/admin/users")
    assert resp.status_code == 200
    html = resp.text
    assert html.count('name="uid"') == 3  # a checkbox in every row
    assert 'action="/admin/users/bulk-ai"' in html
    assert 'src="/static/js/admin_bulk_select.js"' in html
    assert "onclick" not in html  # CSP: no inline handlers
    assert "файлов: 5" in html and ">вкл<" in html
