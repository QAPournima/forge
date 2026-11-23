"""Unit tests for scenarios/dismissals.py retry loop (no browser)."""

from frontend_test.scenarios import dismissals


def test_retry_closes_the_promo_before_each_attempt(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(dismissals, "dismiss_promo_interstitial", lambda page: calls.append("promo"))
    monkeypatch.setattr(dismissals, "dismiss_any_modal", lambda page: calls.append("modal"))
    attempts = iter([RuntimeError("blocked by promo"), None])

    def attempt() -> None:
        outcome = next(attempts)
        calls.append("attempt")
        if outcome is not None:
            raise outcome

    dismissals.retry_dismissing_modals(page=object(), attempt=attempt, timeout_ms=1000)

    assert calls == ["promo", "modal", "attempt", "promo", "modal", "attempt"]


def test_retry_raises_the_last_error_when_the_promo_never_closes(monkeypatch):
    monkeypatch.setattr(dismissals, "dismiss_promo_interstitial", lambda page: None)
    monkeypatch.setattr(dismissals, "dismiss_any_modal", lambda page: None)

    def attempt() -> None:
        raise RuntimeError("still blocked")

    try:
        dismissals.retry_dismissing_modals(page=object(), attempt=attempt, timeout_ms=50)
    except RuntimeError as e:
        assert str(e) == "still blocked"
    else:
        raise AssertionError("expected the last attempt error")
