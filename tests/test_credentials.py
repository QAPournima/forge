import pytest

from frontend_test.credentials import get_agent_account


def test_missing_credentials_raise_a_clear_error(monkeypatch):
    monkeypatch.delenv("AGENT_99999_EMAIL", raising=False)
    monkeypatch.delenv("AGENT_99999_PASSWORD", raising=False)

    with pytest.raises(RuntimeError, match="AGENT_99999_EMAIL"):
        get_agent_account(99999, label="nonexistent_agent")


def test_present_credentials_are_returned(monkeypatch):
    monkeypatch.setenv("AGENT_12345_EMAIL", "agent@example.com")
    monkeypatch.setenv("AGENT_12345_PASSWORD", "hunter2")

    account = get_agent_account(12345, label="test_agent")

    assert account.email == "agent@example.com"
    assert account.password == "hunter2"
    assert account.label == "test_agent"
    assert account.agent_id == 12345
