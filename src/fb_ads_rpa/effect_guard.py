from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps


_expected_account: ContextVar[str | None] = ContextVar("recorded_effect_account", default=None)


class _StopRecordedEffects(BaseException):
    """Pass the existing UI recovery handlers without attempting another action."""


@contextmanager
def recorded_effects(expected_account: str):
    from src.web import operational_auth, web_child

    if not web_child.is_web_child():
        yield
        return
    operational_auth.verify_recorded_account(expected_account)
    token = _expected_account.set(expected_account)
    try:
        yield
        operational_auth.verify_recorded_account(expected_account)
    except _StopRecordedEffects as stop:
        raise stop.__cause__ from None
    finally:
        _expected_account.reset(token)


def checkpoint() -> None:
    """Validate the actual, immutable recorded account immediately before effects."""
    account = _expected_account.get()
    if account is None:
        return
    from src.web import operational_auth

    try:
        operational_auth.verify_recorded_account(account)
    except operational_auth.Denied as denied:
        raise _StopRecordedEffects() from denied


def effect(method, /, *args, **kwargs):
    """Guard the dispatch after arguments and preceding UI waits have completed."""
    checkpoint()
    return method(*args, **kwargs)


def guard_recorded_flow(flow):
    @wraps(flow)
    def guarded(*args, **kwargs):
        with recorded_effects(kwargs.get("expected_act", "")):
            return flow(*args, **kwargs)

    return guarded
