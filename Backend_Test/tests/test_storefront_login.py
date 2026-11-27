from unittest.mock import MagicMock, patch

import pytest

from lib.storefront_login import get_id_token, launch_browser


def _mock_playwright_returning_cookies(cookies):
    mock_page = MagicMock()
    mock_context = MagicMock()
    mock_context.storage_state.return_value = {"cookies": cookies}
    mock_context.new_page.return_value = mock_page
    mock_browser = MagicMock()
    mock_browser.new_context.return_value = mock_context
    mock_p = MagicMock()
    mock_p.chromium.launch.return_value = mock_browser
    mock_sync_playwright_cm = MagicMock()
    mock_sync_playwright_cm.__enter__.return_value = mock_p
    return mock_sync_playwright_cm, mock_page


@patch("playwright.sync_api.sync_playwright")
def test_get_id_token_returns_cookie_value(mock_sync_playwright):
    cm, mock_page = _mock_playwright_returning_cookies(
        [
            {"name": "some-other-cookie", "value": "irrelevant"},
            {"name": "ac-auth.id-token", "value": "real-token-abc"},
        ]
    )
    mock_sync_playwright.return_value = cm

    token = get_id_token("test@example.com", "password123")

    assert token == "real-token-abc"
    mock_page.goto.assert_called_once_with("https://auth.example.com/login")
    mock_page.fill.assert_any_call("input[type='email']", "test@example.com")
    mock_page.fill.assert_any_call("input[name='password']", "password123")


@patch("playwright.sync_api.sync_playwright")
def test_get_id_token_raises_when_cookie_missing(mock_sync_playwright):
    cm, _ = _mock_playwright_returning_cookies([])
    mock_sync_playwright.return_value = cm

    with pytest.raises(RuntimeError, match="ac-auth.id-token"):
        get_id_token("test@example.com", "password123")


def test_launch_browser_uses_real_chrome_and_returns_no_fallback_reason_on_success():
    mock_browser = MagicMock()
    mock_p = MagicMock()
    mock_p.chromium.launch.return_value = mock_browser

    browser, fallback_reason = launch_browser(mock_p)

    assert browser is mock_browser
    assert fallback_reason is None
    mock_p.chromium.launch.assert_called_once_with(channel="chrome", headless=True)


def test_launch_browser_falls_back_to_bundled_chromium_when_chrome_fails():
    mock_fallback_browser = MagicMock()
    mock_p = MagicMock()
    mock_p.chromium.launch.side_effect = [Exception("chrome not installed"), mock_fallback_browser]

    browser, fallback_reason = launch_browser(mock_p)

    assert browser is mock_fallback_browser
    assert fallback_reason is not None
    assert "chrome not installed" in fallback_reason
    assert mock_p.chromium.launch.call_count == 2
    mock_p.chromium.launch.assert_any_call(channel="chrome", headless=True)
    mock_p.chromium.launch.assert_any_call(headless=True)
