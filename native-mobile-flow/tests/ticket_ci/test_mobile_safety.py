from ticket_ci.mobile_safety import check_scenario

SAFE = """
from page_objects.ios.messaging import Messaging
def test_send():
    Messaging().open_thread()
    assert Messaging().last_message() == "hello"
"""


def test_a_safe_ios_scenario_is_accepted():
    assert check_scenario(SAFE, "ios") is None


def test_a_secret_a_raw_locator_the_other_platform_or_a_missing_assert_is_rejected():
    assert check_scenario(SAFE.replace("hello", "hello") + "\npassword = 'x'\n", "ios")
    assert "locator" in check_scenario(SAFE + "\ndriver.find_element('id', 'send')\n", "ios")
    assert "platform" in check_scenario(SAFE.replace("page_objects.ios", "page_objects.android"), "ios")
    assert "assert" in check_scenario(SAFE.replace("assert ", "value = "), "ios")
