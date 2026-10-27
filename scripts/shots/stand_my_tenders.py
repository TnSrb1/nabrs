#!/usr/bin/env python3
"""Static stand of "My tenders" (/app/my) for measuring the row without a profile.

Renders the page with the same application on a fake DB (as stand_tender_save.py) and
puts the HTML + ``src/api/static`` into the stand directory. The aggregate is replaced by two
rows: a tender saved from the public card (no profile - #881), and
a control row with a profile (translation toggle).

    python3 scripts/shots/stand_my_tenders.py /tmp/mystand [ru|sr|en]
    (cd /tmp/mystand && python3 -m http.server 8769 --bind 127.0.0.1)
    bash scripts/shots/shot.sh --url http://127.0.0.1:8769/my.html --lang ru ...

‼️ The stand serves markup, not the live portal: links do not lead to data.
"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from src.api import deps, security  # noqa: E402
from src.api.config import get_cabinet_settings  # noqa: E402
from src.api.cabinet import workflow_service as svc  # noqa: E402
from src.api.main import app  # noqa: E402
from tests.api.conftest import FakeResult, FakeSession  # noqa: E402

_NO_PROFILE = "11111111-1111-4111-8111-111111111111"
_WITH_PROFILE = "22222222-2222-4222-8222-222222222222"
_PROFILE = "33333333-3333-4333-8333-333333333333"


def _rows() -> list[svc.MyTenderRow]:
    deadline = datetime(2030, 1, 1, tzinfo=timezone.utc)
    return [
        # Saved from the public card: no profile, portal known (#882 → #881).
        svc.MyTenderRow(
            tender_id=_NO_PROFILE,
            title="Видеонаблюдение за школу и спорт-центар",
            customer_name="ОШ «Вук Караджич»",
            deadline_at=deadline,
            tender_url="https://jnportal.src-ujn.example.invalid/tender-eo/1",
            status="watching",
            profile_id=None,
            source_label="Портал јавних набавки",
            source_key="jnportal",
        ),
        # Control: row with a profile - translation toggle, no changes.
        svc.MyTenderRow(
            tender_id=_WITH_PROFILE,
            title="Набавка рачунара за општинску управу",
            customer_name="Општина Нови Сад",
            deadline_at=deadline,
            tender_url="https://jnportal.src-ujn.example.invalid/tender-eo/2",
            status="active",
            profile_id=_PROFILE,
            source_label="Портал јавних набавки",
            source_key="jnportal",
        ),
    ]


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/mystand")
    lang = sys.argv[2] if len(sys.argv) > 2 else "ru"
    out.mkdir(parents=True, exist_ok=True)

    rows = _rows()

    async def _my(*a, **k):
        return svc.MyTenders(folders=[], funnel=rows)

    svc.get_my_tenders = _my
    app.dependency_overrides[deps.get_session_factory] = lambda: (
        lambda: FakeSession(results=[FakeResult(items=[])], user_locale=lang)
    )
    session = {"uid": "u-1", "tid": "t-1"}
    app.dependency_overrides[deps.get_optional_session] = lambda: session
    client = TestClient(app, follow_redirects=False)
    secret = get_cabinet_settings().cabinet_secret_key
    client.cookies.set(
        "tb_session", security.sign_session("u-1", "t-1", secret, locale=lang)
    )
    resp = client.get(f"/app/my?lang={lang}")
    resp.raise_for_status()
    (out / "my.html").write_text(resp.text, encoding="utf-8")
    shutil.copytree(ROOT / "src/api/static", out / "static", dirs_exist_ok=True)
    print(f"my.html → {resp.status_code} ({lang})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
