#!/usr/bin/env python3
"""Live stand (uvicorn, fake DB) for /admin/users (checkboxes + bulk AI panel)
and the /admin/users/<uid> card (mode and file-count forms).

    python3 scripts/shots/stand_admin_ai.py 8772
    # then: bash scripts/shots/shot.sh --url http://127.0.0.1:8772/admin/users --width 1280 --height 900 ...

The operator is replaced via dependencies, production is not touched. The "database" is _AiDb from
tests/api/test_admin_ai_settings.py (three users, one already in mode on / 5 files).
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from src.api import deps  # noqa: E402
from src.api.config import CabinetSettings  # noqa: E402
from src.api.main import app  # noqa: E402
from tests.api.conftest import make_session_factory  # noqa: E402
from tests.api.test_admin_ai_settings import (  # noqa: E402
    _ADMIN_TID,
    _ADMIN_UID,
    _OPERATOR,
    _AiDb,
)


def main() -> None:
    app.dependency_overrides[deps.get_session_factory] = lambda: make_session_factory(
        _AiDb()
    )
    app.dependency_overrides[deps.get_optional_session] = lambda: {
        "uid": _ADMIN_UID,
        "tid": _ADMIN_TID,
    }
    app.dependency_overrides[deps.get_settings] = lambda: CabinetSettings(
        CABINET_ADMIN_EMAILS=_OPERATOR
    )
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")


if __name__ == "__main__":
    main()
