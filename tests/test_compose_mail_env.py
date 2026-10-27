"""Guard: every compose service whose worker sends mail gets the mail env.

Incident (issue #843): ``award_watch_notifier`` imports ``EmailSender`` and
fails closed on ``None``, but in ``deploy/docker-compose.yml`` the service had not
a single mail variable → the alert letter never went out, with no error.

The guard finds the services by a PREDICATE (command ``python -m src.<...>`` + an import of the mail
transport in the module source), not by a list of names: a new mail worker without env
will turn red by itself. The list of keys - a literal from the fact (src/workers/adapters/__init__.py
``email_sender_from_env``), not from emailer.py, so that the test is not a tautology.
"""

from __future__ import annotations

import ast
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
COMPOSE = REPO / "deploy" / "docker-compose.yml"

# Keys read by email_sender_from_env() (SMTP_HOST / POSTMARK_SERVER_TOKEN
# - the condition; the rest are transport parameters and the sender address).
MAIL_ENV_KEYS = (
    "POSTMARK_SERVER_TOKEN",
    "EMAIL_FROM",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "SMTP_FROM",
)

# Names by whose import the module counts as a mail one.
MAIL_IMPORT_NAMES = frozenset({"EmailSender", "email_sender_from_env"})

MIN_MAIL_SERVICES = 6  # delivery, subscription_reminders, channel_dead_notify,
# billing_notifications, award_watch_notifier, tender_change_notifier

# Known debts: a mail worker without the mail env. The entry must reference an
# issue. When the debt is closed the entry becomes stale and the test turns red (see
# test_known_gaps_are_still_gaps), and it must be deleted.
KNOWN_NO_MAIL_ENV = {
    "ingest": "#902 — админ-алерт о молчании источника (_admin_email_from_env)",
}


def _module_path(module: str) -> Path | None:
    rel = Path(*module.split("."))
    for candidate in (REPO / f"{rel}.py", REPO / rel / "__init__.py"):
        if candidate.is_file():
            return candidate
    return None


def _imports_mail_transport(module: str) -> bool:
    path = _module_path(module)
    if path is None:
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if any(alias.name in MAIL_IMPORT_NAMES for alias in node.names):
                return True
    return False


def _python_module(command) -> str | None:
    """``["python", "-m", "src.x.y"]`` → ``"src.x.y"``; anything else → None."""
    if isinstance(command, str):
        command = command.split()
    if not command or len(command) < 3:
        return None
    if command[0] != "python" or command[1] != "-m":
        return None
    module = command[2]
    return module if module.startswith("src.") else None


def _load_services() -> dict:
    data = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    return data["services"]


def _mail_services() -> dict[str, set[str]]:
    """{service name: environment keys} for the services with a mail transport."""
    found = {}
    for name, svc in _load_services().items():
        module = _python_module(svc.get("command"))
        if module is None or not _imports_mail_transport(module):
            continue
        env = svc.get("environment") or {}
        found[name] = set(env.keys()) if isinstance(env, dict) else set()
    return found


def test_mail_services_detected_not_empty():
    # Counter-fact: if the predicate found nothing, the rest of the test would pass in vain.
    found = _mail_services()
    assert len(found) >= MIN_MAIL_SERVICES, sorted(found)


def test_every_mail_service_has_mail_env():
    missing = {
        name: sorted(set(MAIL_ENV_KEYS) - keys)
        for name, keys in _mail_services().items()
        if not set(MAIL_ENV_KEYS) <= keys and name not in KNOWN_NO_MAIL_ENV
    }
    assert not missing, f"services without the mail env: {missing}"


def test_known_gaps_are_still_gaps():
    # An allowlist entry is valid only while the hole is really open.
    still_open = {
        name
        for name, keys in _mail_services().items()
        if not set(MAIL_ENV_KEYS) <= keys
    }
    stale = sorted(set(KNOWN_NO_MAIL_ENV) - still_open)
    assert not stale, f"stale KNOWN_NO_MAIL_ENV entries (hole closed): {stale}"


def test_award_watch_notifier_has_mail_env():
    # An explicit anchor to incident #843 - it does not let the entry silently drop out of the predicate.
    keys = _mail_services().get("award_watch_notifier")
    assert keys is not None, "award_watch_notifier not found as a mail service"
    assert set(MAIL_ENV_KEYS) <= keys, sorted(set(MAIL_ENV_KEYS) - keys)
