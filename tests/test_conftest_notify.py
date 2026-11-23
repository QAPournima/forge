"""When a run posts the canary's own Slack summary."""

import conftest


def test_ci_run_notifies(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.delenv("QH_REQUEST_ID", raising=False)
    assert conftest._should_notify() is True


def test_qualityhub_run_never_notifies(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("CANARY_NOTIFY", "1")
    monkeypatch.setenv("QH_REQUEST_ID", "QH-1005")
    assert conftest._should_notify() is False


def test_plain_local_run_does_not_notify(monkeypatch):
    for name in ("CI", "CANARY_NOTIFY", "QH_REQUEST_ID"):
        monkeypatch.delenv(name, raising=False)
    assert conftest._should_notify() is False
