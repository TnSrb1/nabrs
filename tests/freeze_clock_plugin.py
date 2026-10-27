"""Pytest plugin for checking time-dependent tests under a frozen "now".

Run: ``FREEZE_UTC=2026-10-21T22:33:00 pytest -p tests.freeze_clock_plugin <paths>``.
Without ``FREEZE_UTC`` the plugin does nothing. The replacement of the ``datetime.datetime`` class happens before
collection, so ``from datetime import datetime`` in the tests and in ``src`` get the frozen
version. ``isinstance(x, datetime)`` for real values stays true (see ``_Meta``).
``time.time()`` is not frozen.
"""

from __future__ import annotations

import datetime as _dt
import os

_ENV = "FREEZE_UTC"
_Real = _dt.datetime


class _Meta(type):
    def __instancecheck__(cls, obj):
        return isinstance(obj, _Real)


if os.environ.get(_ENV):
    _FROZEN = _Real.fromisoformat(os.environ[_ENV]).replace(tzinfo=_dt.timezone.utc)

    class _Frozen(_Real, metaclass=_Meta):
        @classmethod
        def now(cls, tz=None):
            return (
                _FROZEN.astimezone(tz)
                if tz is not None
                else _FROZEN.replace(tzinfo=None)
            )

        @classmethod
        def utcnow(cls):
            return _FROZEN.replace(tzinfo=None)

    _dt.datetime = _Frozen
