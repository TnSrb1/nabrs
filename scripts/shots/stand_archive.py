#!/usr/bin/env python3
"""Live stand (uvicorn, fake DB) for acceptance of the archive teaser and /plans.

    python3 scripts/shots/stand_archive.py <port>

Serves: ``/tender/<id>`` - an old tender (deadline 150 days ago, amount 987 654 €, description)
to a guest → teaser; ``/tender/<id2>`` - a recent closed one (60 days) → full card for
comparison; ``/plans``. DB - FakeSession, as in tests/api.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from src.api import deps  # noqa: E402
from src.api.main import app  # noqa: E402
from tests.api.conftest import FakeResult, FakeSession  # noqa: E402
from tests.api.test_tender_page import _tender as _page_tender  # noqa: E402

OLD = "11111111-1111-4111-8111-111111111111"
FRESH = "22222222-2222-4222-8222-222222222222"


def _factory(request_path_getter):
    def make():
        now = datetime.now(timezone.utc)
        old = _page_tender(
            id=OLD,
            title="Nabavka opreme, sto i stolica",
            customer_name="Opština Novi Sad",
            amount_eur=987654.0,
            deadline_at=now - timedelta(days=150),
            published_at=None,
            description="Opis predmeta nabavke koji se vidi samo u punoj kartici.",
        )
        fresh = _page_tender(
            id=FRESH,
            title="Nabavka kancelarijskog materijala",
            customer_name="Opština Novi Sad",
            amount_eur=12345.0,
            deadline_at=now - timedelta(days=60),
            published_at=None,
            description="Opis predmeta nabavke koji se vidi samo u punoj kartici.",
        )
        return FakeSession(
            results=[FakeResult(items=[old if request_path_getter() == OLD else fresh])]
        )

    return make


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8772
    from fastapi import Request

    state = {"id": OLD}

    @app.middleware("http")
    async def _remember(request: Request, call_next):
        if request.url.path.startswith("/tender/"):
            state["id"] = request.url.path.rsplit("/", 1)[-1]
        return await call_next(request)

    app.dependency_overrides[deps.get_session_factory] = lambda: _factory(
        lambda: state["id"]
    )
    app.dependency_overrides[deps.get_optional_session] = lambda: None
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
