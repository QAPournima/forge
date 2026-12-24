from ondemand.progress import area_of, area_progress, current_step, in_area_order, readable

FILES = in_area_order([
    "tests/test_send_sms_live.py",
    "tests/test_send_group_message_live.py",
    "tests/test_group_creation_reduced_view_live.py",
    "tests/test_send_whatsapp_template_live.py",
    "tests/test_login_live.py",
])

LOG = """collected 5 items

tests/test_login_live.py::test_login PASSED [ 20%]
tests/test_group_creation_reduced_view_live.py::test_reduced_view FAILED [ 40%]
tests/test_send_group_message_live.py::test_send_group_message """


def test_shop_tests_are_listed_under_public_shop():
    log = """tests/test_amazon_shop_live.py::test_open_the_store_and_explore_the_home_page PASSED [ 20%]
tests/test_amazon_shop_live.py::test_search_for_headphones PASSED [ 40%]
"""
    rows = area_progress(["tests/test_amazon_shop_live.py"], log, finished=True)
    assert rows[0]["area"] == "Public shop"
    assert [test["name"] for test in rows[0]["tests"]] == [
        "Open the store and explore the home page",
        "Search for headphones",
    ]
    assert rows[0]["passed"] == 2


def test_files_run_grouped_by_area():
    assert [area_of(f) for f in FILES] == ["Login", "Group messages", "Group messages", "SMS", "Templates"]


def test_current_step_is_the_test_pytest_has_started():
    assert current_step(LOG) == "Send group message"
    finished = LOG + "PASSED [ 60%]\n"
    assert current_step(finished) == "Send group message"


def test_readable_names():
    assert readable("test_send_group_message_from_conversations_tab") == "Send group message from conversations tab"
    assert readable("tests/test_send_sms_live.py") == "Send SMS"


def test_progress_shows_done_running_and_waiting_areas():
    rows = {r["area"]: r for r in area_progress(FILES, LOG, finished=False)}
    assert rows["Login"]["status"] == "done"
    assert rows["Group messages"]["status"] == "running"
    assert [t["status"] for t in rows["Group messages"]["tests"]] == ["failed", "running"]
    assert rows["SMS"]["status"] == "waiting"


def test_failure_reason_comes_from_the_failure_section():
    log = """tests/test_send_sms_live.py::test_send_sms FAILED [100%]

=================================== FAILURES ===================================
________________________________ test_send_sms _________________________________
>       assert result.passed
E       AssertionError: send_sms failed: no Sent tick (screenshot: /tmp/x.png)
E       assert False
=========================== short test summary info ============================
FAILED tests/test_send_sms_live.py::test_send_sms
"""
    rows = area_progress(["tests/test_send_sms_live.py"], log, finished=True)
    assert rows[0]["tests"][0]["reason"] == "AssertionError: send_sms failed: no Sent tick"


def test_pytest_summary_counts_and_duration():
    from ondemand.progress import pytest_summary
    log = "...\n============= 8 failed, 22 passed, 4 skipped in 1514.53s (0:25:14) =============\n"
    assert pytest_summary(log) == {"passed": 22, "failed": 8, "skipped": 4, "total": 34, "duration_seconds": 1515}
    assert pytest_summary("no summary yet") is None
