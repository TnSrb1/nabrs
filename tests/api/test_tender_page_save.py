"""Saving a tender from the public card ``/tender/{id}`` (save-from-portal).

Owner complaint 22.10: "I found an interesting tender on the portal but cannot save it".
There were no save buttons on the showcase: a logged-in user saw only "My cabinet",
an anonymous one - registration. Now a logged-in user sees the same action block as in the
cabinet (``_tender_actions.html``), an anonymous one - sign-in with a return to the card.

The DB is mocked (FakeSession), templates are rendered for real. The expectations are literals from the
fact, not through the code under test. Saving to a live DB and the output in "My tenders"
- ``tests/db/test_save_from_portal_db.py``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.api import deps, security
from src.api.cabinet import workflow_service
from src.api.config import get_cabinet_settings
from src.api.main import app
from tests.api.conftest import FakeResult, FakeSession

TENDER_ID = "11111111-1111-4111-8111-111111111111"
_UID = "aaaa0000-0000-0000-0000-000000000001"
_TID = "bbbb0000-0000-0000-0000-000000000002"


def _tender():
    return SimpleNamespace(
        id=TENDER_ID,
        title="Видеонаблюдение для школы",
        customer_name="ОШ «Вук Караджич»",
        amount_eur=12345.0,
        is_amount_estimated=False,
        deadline_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
        status="active",
        regions=["RS-00"],
        procedure_type=None,
        description=None,
        classifications=None,
        source_url="https://jnportal.rs/t/1",
        canonical_tender_id=None,
        source_key="jnportal",
        country_code="RS",
        published_at=None,
        first_seen_at=None,
        canonical_confidence=None,
    )


def teardown_function():
    app.dependency_overrides.clear()


@pytest.fixture
def stub_workflow(monkeypatch):
    """Tender state and folders without a DB: empty (the tender is not saved)."""

    async def _state(db, *, tenant_id, tender_id):
        return workflow_service.TenderState(
            is_watched=False, note=None, folder_ids=frozenset()
        )

    async def _folders(db, tenant_id):
        return []

    monkeypatch.setattr(workflow_service, "get_tender_state", _state)
    monkeypatch.setattr(workflow_service, "list_folders", _folders)


def _client(*, authed: bool) -> TestClient:
    session = FakeSession(results=[FakeResult(items=[_tender()])])
    app.dependency_overrides[deps.get_session_factory] = lambda: (lambda: session)
    app.dependency_overrides[deps.get_optional_session] = lambda: (
        {"uid": _UID, "tid": _TID} if authed else None
    )
    client = TestClient(app, follow_redirects=False)
    if authed:
        secret = get_cabinet_settings().cabinet_secret_key
        client.cookies.set(
            "tb_session", security.sign_session(_UID, _TID, secret, locale="ru")
        )
    return client


def test_anon_sees_save_link_to_login_with_return_to_card():
    """Anonymous: "Save" leads to sign-in with a return to THIS card (a relative path)."""
    html = _client(authed=False).get(f"/tender/{TENDER_ID}?lang=ru").text
    assert 'href="/login?next=%2Ftender%2F11111111-1111-4111-8111-111111111111"' in html
    assert ">Сохранить</a>" in html
    # an anonymous user gets no buttons that write to the DB
    assert "hx-post=" not in html


def test_authed_sees_workflow_actions_on_public_card(stub_workflow):
    """A logged-in user: the cabinet action block (follow/stage/folder/note) on the card."""
    html = _client(authed=True).get(f"/tender/{TENDER_ID}?lang=ru").text
    assert f'hx-post="/app/tenders/{TENDER_ID}/watch"' in html
    assert f'id="actions-{TENDER_ID}"' in html
    assert f'hx-post="/app/tenders/{TENDER_ID}/status"' in html
    # there must be no sign-in link for a logged-in user
    assert "/login?next=" not in html


def test_authed_card_loads_htmx_for_actions(stub_workflow):
    """The actions are htmx requests: on the showcase without htmx the buttons are silently dead."""
    html = _client(authed=True).get(f"/tender/{TENDER_ID}?lang=ru").text
    assert "js/htmx.min.js" in html


def test_anon_card_does_not_load_htmx():
    """htmx - only for a logged-in user: an anonymous one does not load the script (weight and CSP surface)."""
    html = _client(authed=False).get(f"/tender/{TENDER_ID}?lang=ru").text
    assert "js/htmx.min.js" not in html


@pytest.mark.parametrize(
    ("lang", "label"),
    [("sr", "Sačuvaj"), ("ru", "Сохранить"), ("en", "Save")],
)
def test_anon_save_label_is_localized(lang, label):
    """The label of the anonymous button - in the showcase language (three languages, literals from the catalog)."""
    html = _client(authed=False).get(f"/tender/{TENDER_ID}?lang={lang}").text
    assert f">{label}</a>" in html
    assert "/login?next=%2Ftender%2F" in html
