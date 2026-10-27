#!/usr/bin/env python3
"""Static stand of the public card ``/tender/{id}`` for measuring "Save".

Renders the page with the same application on a fake DB (as stand_tender_deep.py) and
puts the HTML + ``src/api/static`` into the stand directory. A logged-in user sees the block of
cabinet actions (state - from the ``saved`` argument), an anonymous user - the sign-in button.

    python3 scripts/shots/stand_tender_save.py /tmp/tsstand [ru|sr|en] [anon|authed|saved]
    (cd /tmp/tsstand && python3 -m http.server 8768 --bind 127.0.0.1)
    bash scripts/shots/shot.sh --url http://127.0.0.1:8768/tender.html --lang ru ...

‼️ The stand serves markup, not the live portal: POST actions are not executed, clicking
"Follow" here is pointless - what is checked is the LOOK of the block and its sizes.
"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from src.api import deps, security  # noqa: E402
from src.api.config import get_cabinet_settings  # noqa: E402
from src.api.cabinet import workflow_service  # noqa: E402
from src.api.main import app  # noqa: E402
from tests.api.conftest import FakeResult, FakeSession  # noqa: E402

_TENDER = "11111111-1111-4111-8111-111111111111"


def _tender():
    return SimpleNamespace(
        id=_TENDER,
        title="Видеонаблюдение для школы и спорт-центра",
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


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/tsstand")
    lang = sys.argv[2] if len(sys.argv) > 2 else "ru"
    mode = sys.argv[3] if len(sys.argv) > 3 else "authed"
    out.mkdir(parents=True, exist_ok=True)
    saved = mode == "saved"

    async def _state(*a, **k):
        return workflow_service.TenderState(
            is_watched=saved,
            note=None,
            folder_ids=frozenset(),
            status="watching" if saved else "new",
        )

    async def _folders(*a, **k):
        return []

    workflow_service.get_tender_state = _state
    workflow_service.list_folders = _folders
    app.dependency_overrides[deps.get_session_factory] = lambda: (
        lambda: FakeSession(results=[FakeResult(items=[_tender()])], user_locale=lang)
    )
    session = None if mode == "anon" else {"uid": "u-1", "tid": "t-1"}
    app.dependency_overrides[deps.get_optional_session] = lambda: session
    client = TestClient(app, follow_redirects=False)
    if session is not None:
        # The templates also need the signed cookie (_auth_context reads it itself), not only
        # the overridden route dependency - otherwise the block of actions is not drawn.
        secret = get_cabinet_settings().cabinet_secret_key
        client.cookies.set(
            "tb_session", security.sign_session("u-1", "t-1", secret, locale=lang)
        )
    resp = client.get(f"/tender/{_TENDER}?lang={lang}")
    resp.raise_for_status()
    (out / "tender.html").write_text(resp.text, encoding="utf-8")
    shutil.copytree(ROOT / "src/api/static", out / "static", dirs_exist_ok=True)
    print(f"tender.html → {resp.status_code} ({lang}, {mode})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
