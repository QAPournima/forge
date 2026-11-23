"""Template for the qa-validation-in-dev skill's Playwright verification
script -- copy this to the scratchpad, fill in the TODOs, run it.

If you copy this outside the repo (e.g. a per-ticket scratchpad), set CANARY_REPO_ROOT to the
Frontend_Test checkout (the one with .env) so imports and .env resolve.

Same script for every stage; only BASE_URL / STAGE change (STAGE is read from the CANARY_STAGE env var):
- Local:    BASE_URL = local dev server (e.g. "http://localhost:3006"), STAGE = "local"
- Preview:  BASE_URL = the MR's validated preview URL,                  STAGE = "preview"
- Staging:  BASE_URL = the real staging app,                           STAGE = "staging"

Writes <OUT_DIR>/results.json. Then:
    .venv/bin/python scripts/post_validation.py <OUT_DIR>/results.json          # draft, review it
    .venv/bin/python scripts/post_validation.py <OUT_DIR>/results.json --post   # after approval is written in progress.md

Reuses frontend_test's login/credential/video infra -- do not write a new
login flow or account system.
"""

import datetime
import glob
import os
import sys

import pytest


def _find_repo_root(start, env_root=None):
    """Repo root = CANARY_REPO_ROOT if set, else the nearest parent holding src/frontend_test.

    Lets you copy this template anywhere (e.g. a per-ticket scratchpad) and still import
    frontend_test and find .env.
    """
    if env_root:
        return os.path.abspath(env_root)
    here = os.path.abspath(start)
    while True:
        if os.path.isdir(os.path.join(here, "src", "frontend_test")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            raise RuntimeError("Repo root not found: set CANARY_REPO_ROOT to the Frontend_Test checkout")
        here = parent


_REPO_ROOT = _find_repo_root(os.path.dirname(os.path.abspath(__file__)), os.environ.get("CANARY_REPO_ROOT"))
sys.path.insert(0, os.path.join(_REPO_ROOT, "src"))

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

load_dotenv(os.path.join(_REPO_ROOT, ".env"))

from frontend_test import login as login_module
from frontend_test.credentials import get_agent_account
from frontend_test.evidence import browser_label, capture_finding
from frontend_test.runner import _fix_video_duration, launch_browser
from frontend_test.validation_report import BLOCKED, FAIL, PARTIAL, PASS, AcResult, Evidence, Finding, ProbeResult, Scenario, ValidationReport

# --- TODO: fill these in for the ticket you're verifying ---
TICKET = "MES-XXXX"
TICKET_TITLE = "TODO: ticket summary"
STAGE = os.environ.get("CANARY_STAGE", "local")  # local | preview | staging
APP = "storefront"  # storefront | overview | settings_hub
BUILD = os.environ.get("CANARY_BUILD", "TODO: commit SHA under test")
MR_URL = os.environ.get("CANARY_MR_URL", "")  # used as the video fallback link if Jira rejects the video
AGENT_ID = 289335  # 46667 = Twilio SMS/MMS/group, 289335 = Bandwidth SMS/MMS + WhatsApp
BASE_URL = os.environ.get("CANARY_BASE_URL", "http://localhost:3006")
# One folder per run, so a rerun never picks up an earlier run's video or screenshots.
# CANARY_* lets the cdo agent rerun this same script against preview and staging.
OUT_DIR = os.environ.get("CANARY_OUT_DIR") or os.path.join(
    _REPO_ROOT, "tmp-artifacts", "verify-fix-live", TICKET, STAGE, datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
VIEWPORT = {"width": 1440, "height": 900}  # narrow this if the bug is viewport-specific
# ------------------------------------------------------------

os.makedirs(OUT_DIR, exist_ok=True)
account = get_agent_account(AGENT_ID, label=f"{TICKET}_verify")
acs, findings, probes, scenarios = [], [], [], []
tested_on = "n/a"  # replaced once the browser has launched
AC_TITLES = {"AC1": "TODO: what the AC says"}  # one entry per AC you record below


def run_setup(screen, step):
    """Run login / navigation / reaching the screen under test. An error here is BLOCKED (the behaviour was never
    reached), not a failed AC: every AC is recorded as blocked, results.json is saved, and the test ends with
    pytest.skip so a run that never reached the screen can not pass. Only assertions on the expected behaviour
    may record FAIL."""
    try:
        step()
        return True
    except Exception as e:  # noqa: BLE001
        shot = f"{OUT_DIR}/blocked.png"
        try:  # where setup stopped, for whoever reads the report
            page.screenshot(path=shot)
            evidence = [Evidence(path=shot, caption=f"Where setup stopped ({screen})")]
        except Exception:  # noqa: BLE001 - no page yet, or it is gone
            evidence = []
        try:  # the trace shows each step setup took before it stopped (kept only for a blocked setup)
            context.tracing.stop(path=f"{OUT_DIR}/blocked-trace.zip")
            evidence.append(Evidence(kind="text", caption="Playwright trace",
                                     text="blocked-trace.zip in the job artifacts (open with: playwright show-trace)"))
        except Exception:  # noqa: BLE001 - no context yet, or tracing was not started
            pass
        for ac_id, title in AC_TITLES.items():
            acs.append(AcResult(ac_id=ac_id, title=title, status=BLOCKED, evidence=list(evidence),
                                actual=f"BLOCKED, setup did not reach {screen}: {type(e).__name__}: {e}"[:400]))
        try:  # the skip below ends the run before the final report is built: save the blocked results first
            ValidationReport(ticket_key=TICKET, ticket_title=TICKET_TITLE, stage=STAGE, app=APP, build=BUILD,
                             tested_on=tested_on, date=datetime.date.today().isoformat(),
                             acs=acs, mr_url=MR_URL).save(f"{OUT_DIR}/results.json")
        except Exception:  # noqa: BLE001 - the skip message still carries the reason
            pass
        try:
            opened = (context, browser)
        except NameError:  # setup failed before the browser was open
            opened = ()
        for res in opened:  # the skip jumps past the normal close: finalize the video, free the browser
            try:
                res.close()
            except Exception:  # noqa: BLE001
                pass
        pytest.skip(f"BLOCKED, setup did not reach {screen}: {type(e).__name__}: {e}"[:400], allow_module_level=True)


with sync_playwright() as p:
    browser, fallback_reason = launch_browser(p)  # Google Chrome first, Chromium fallback
    tested_on = browser_label(browser, fallback_reason)
    context = browser.new_context(
        permissions=["microphone"],
        viewport=VIEWPORT,
        record_video_dir=f"{OUT_DIR}/video",
        record_video_size=VIEWPORT,
    )
    context.tracing.start(screenshots=True, snapshots=True)  # saved only if setup is blocked; dropped on close otherwise
    page = context.new_page()

    def login():
        # The page is logged in once, here. Never log in again later: the Overview reuses this session.
        page.goto(BASE_URL, timeout=30000)
        page.wait_for_timeout(1500)
        page.get_by_text("Sign in to QualityHub", exact=False).click()
        page.wait_for_timeout(2500)
        page.fill("input[type='email']", account.email)
        page.fill("input[name='password']", account.password)
        page.click("button[type='submit']")
        page.wait_for_timeout(3000)

        login_module.handle_all_onboarding(page)
        login_module.dismiss_tutorial_modal(page)
        page.wait_for_timeout(1200)

    def open_screen():
        # --- TODO: reach the screen under test with the shown helpers (for example the Overview template form:
        # open_template_create_form(page, OVERVIEW_URL, line_number)). Use only selectors from the code shown.
        pass

    # Everything below runs only when login and navigation worked; otherwise the ACs are already recorded as blocked.
    if run_setup("the logged-in app", login) and run_setup("the screen under test", open_screen):

        # --- TODO: one block per AC: do the steps, check the SPECIFIC behaviour, record it ---
        # page.locator('[data-test="..."]').click()
        # ok = page.get_by_text("No conversation selected").count() == 0
        # shot = f"{OUT_DIR}/ac1.png"; page.screenshot(path=shot)
        # acs.append(AcResult(ac_id="AC1", title="What the AC says", status=PASS if ok else FAIL,
        #                     actual="What actually happened, with real values", evidence=[Evidence(path=shot)],
        #                     # required when it fails: how a dev reproduces it without asking
        #                     preconditions="Env, agent/line, the data state that triggers it",
        #                     steps=["Open ...", "Click ...", "Look at ..."], expected="What should happen"))

        # --- TODO (optional): before/after layout. With at least one Scenario the Jira comment shows a
        # "before vs after" table; without scenarios the standard layout is used. Example:
        # s1_shot = f"{OUT_DIR}/s1.png"; page.screenshot(path=s1_shot)
        # scenarios.append(Scenario(
        #     number="1", title="Send audio with a caption", data="conversation 100001",
        #     before="Caption is lost", after="Caption is delivered", status=PASS,
        #     evidence=[Evidence(path=s1_shot)],
        #     # required when status=FAIL: why it fails and how a dev reproduces it
        #     # why="...", steps=["Open ...", "Click ..."], expected="What should happen",
        # ))
        # And an AC can carry a short note next to its status: AcResult(..., note="2 of 2 checks pass")

        # --- TODO: every finding beyond the ACs: annotate the exact element(s), write it out in full ---
        # findings.append(Finding(
        #     severity="ux",  # bug | risk | ux | copy | observation | question
        #     title="Short statement of the problem", where="Page / panel / component",
        #     steps=["Step 1", "Step 2"], expected="...", actual="... (measured values / responses)",
        #     why="Why it matters to a real user", fix="Concrete suggestion",
        #     evidence=[capture_finding(page, f"{OUT_DIR}/finding1",
        #                               [(page.locator('[data-test="..."]'), "What is wrong with this element")],
        #                               title="Finding: short statement")]))

        # --- TODO (optional): exploratory checks ---
        # probes.append(ProbeResult(title="Double-click Send", status=PASS, detail="one request sent"))

        pass  # TODO: replace with the AC blocks above (kept so the file parses while they are comments)

    page.wait_for_timeout(1500)  # hold the final frame for the video
    context.close()  # finalizes the video file to disk
    browser.close()

videos = []
for raw in glob.glob(f"{OUT_DIR}/video/*.webm"):
    _fix_video_duration(raw)  # real duration + VP9 compression, so Jira can play it
    videos.append(Evidence(path=raw, kind="video", caption=f"Full test run ({STAGE})"))

report = ValidationReport(
    ticket_key=TICKET, ticket_title=TICKET_TITLE, stage=STAGE, app=APP, build=BUILD, tested_on=tested_on,
    date=datetime.date.today().isoformat(), acs=acs, findings=findings, probes=probes, videos=videos, mr_url=MR_URL,
    # Optional, only used when scenarios is non-empty:
    # summary="One line: what passed and what did not", what_changed="What the dev changed since the last test",
    # next_step="What happens next", before_label="", after_label="",  # blank labels use the stage defaults
    scenarios=scenarios,
)
report.save(f"{OUT_DIR}/results.json")
print(f"{report.verdict_line} -- results: {OUT_DIR}/results.json")
print(f"Draft the Jira comment: .venv/bin/python scripts/post_validation.py {OUT_DIR}/results.json")
