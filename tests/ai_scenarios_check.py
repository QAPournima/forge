"""Pytest entry that runs the AI-written scenarios in one logged-in session.

Not named test_*.py or *_live.py, so normal runs never collect it. Only the QualityHub job runs it, with QH_GENERATED_DIR set.
"""

import os
from functools import partial
from pathlib import Path

import pytest

if not os.environ.get("QH_GENERATED_DIR"):
    pytest.skip("QH_GENERATED_DIR not set", allow_module_level=True)

import json

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from frontend_test import login as login_module
from frontend_test.credentials import get_agent_account
from frontend_test.runner import launch_browser
from ticket_ci import ai_run, testdata

load_dotenv()  # override=False: a variable the runner set (even to "") is never replaced

ROOT = Path(__file__).resolve().parents[1]
TEST_DATA = testdata.load(ROOT / "test-data" / "staging.yaml")


def _agent_id(row) -> int:
    return ai_run.agent_id_for(row.needs, TEST_DATA)


def test_ai_scenarios():
    generated = Path(os.environ["QH_GENERATED_DIR"])
    plan = json.loads(Path(os.environ["QH_PLAN_FILE"]).read_text(encoding="utf-8")) if os.environ.get("QH_PLAN_FILE") else {}
    out_dir = Path(os.environ.get("CANARY_OUT_DIR") or "qh-out")
    out_dir.mkdir(parents=True, exist_ok=True)

    setup = ai_run.setup_rows(plan, generated)
    rows = setup + ai_run.load_scenarios(generated, plan)
    extra = ai_run.skipped_setup_entries(plan, generated)
    app = ai_run.plan_app(plan)
    if app == "settings_hub":
        ai_run.save_results(out_dir, extra + ai_run.settings_hub_entries(rows))
        return
    rows = ai_run.order_by_account(rows, _agent_id)
    takeover_dir = os.environ.get("QH_TAKEOVER_DIR")

    with sync_playwright() as p:
        browser, fallback = launch_browser(p, cdp_port=int(os.environ.get("QH_CDP_PORT") or 9222))
        if fallback:
            print(f"[browser-fallback] {fallback}")

        def open_session(agent_id):
            missing = ai_run.missing_agent_env(agent_id)
            if missing:
                raise ai_run.DataLimit(f"{' / '.join(missing)} not set for agent {agent_id}")
            account = get_agent_account(agent_id, label="qh_ai_validate")
            context = login_module.create_context(browser)
            ai_run.install_navigation_guard(context, ai_run.APP_URLS[app])
            page = context.new_page()
            login_module.login_or_restore(page, context, email=account.email, password=account.password)
            assert login_module.handle_all_onboarding(page), "onboarding never cleared"
            login_module.dismiss_tutorial_modal(page)
            page.wait_for_timeout(1000)
            return page, context.close

        sessions = ai_run.Sessions(open_session, _agent_id)
        takeover = partial(_takeover, Path(takeover_dir), sessions) if takeover_dir else None
        try:
            ai_run.run_rows(None, rows, takeover=takeover, out_dir=out_dir, extra_entries=extra, unrun_setups=ai_run.unrun_setups(plan, generated),
                            start_url=ai_run.APP_URLS[app], page_for=sessions.page_for)
        finally:
            sessions.close()
            browser.close()


def _takeover(directory: Path, sessions, row, error, screenshot):
    return ai_run.request_takeover(directory, row, error, screenshot, sessions.page.url)
