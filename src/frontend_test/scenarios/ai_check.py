"""Marker a written scenario calls just before its final assertion.

A failure raised after check() is a wrong result; one raised before it means the scenario broke on the way.
"""

import threading

from playwright.sync_api import expect as _pw_expect


class CapExceeded(BaseException):
    """The scenario ran past its time cap (BaseException so a scenario's own `except Exception` cannot swallow it)."""


class CheckReached:
    def __init__(self) -> None:
        self.reached = False
        self.label = ""


_state = threading.local()


def _current() -> CheckReached:
    if not hasattr(_state, "value"):
        _state.value = CheckReached()
    return _state.value


def check(label: str) -> None:
    state = _current()
    state.reached = True
    state.label = label


def reached() -> bool:
    return _current().reached


def label() -> str:
    return _current().label


def reset() -> None:
    _state.value = CheckReached()


class _Clamped:
    def __init__(self, assertion, proxy):
        self._a = assertion
        self._p = proxy

    def __getattr__(self, name):
        attr = getattr(self._a, name)
        if not callable(attr):
            return _Clamped(attr, self._p) if hasattr(attr, "__dict__") else attr

        def call(*args, **kwargs):
            remaining = self._p._remaining_ms()
            kwargs["timeout"] = min(kwargs.get("timeout") or remaining, remaining)
            return attr(*args, **kwargs)

        return call


def expect(actual, message=None):
    """Playwright's expect that honours the scenario's time cap; scenarios import it from here."""
    if getattr(type(actual), "_is_deadline_proxy", False):
        proxy, raw = actual, actual._unwrap()
        remaining = proxy._remaining_ms()
        if hasattr(_pw_expect, "set_options"):
            _pw_expect.set_options(timeout=remaining)
        return _Clamped(_pw_expect(raw, message), proxy)
    return _pw_expect(actual, message)
