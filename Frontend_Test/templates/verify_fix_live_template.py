"""Template for the qa-validation-in-dev skill's Playwright verification
script -- copy this to the scratchpad, fill in the TODOs, run it.

Same target script works for BOTH stages:
- Pre-MR:  BASE_URL = local dev server (e.g. "http://localhost:3006")
- Post-MR: BASE_URL = the live preview URL from the MR's deploy-preview comment

Reuses frontend_test's existing login/credential/video infra -- do not
write a new login flow or account system.
"""

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_REPO_ROOT, "src"))

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

load_dotenv(os.path.join(_REPO_ROOT, ".env"))

from frontend_test import login as login_module
from frontend_test.credentials import get_agent_account

# --- TODO: fill these in for the ticket you're verifying ---
AGENT_ID = 289335  # 46667 = Twilio SMS/MMS/group, 289335 = Bandwidth SMS/MMS + WhatsApp
BASE_URL = "http://localhost:3006"  # swap to the preview URL for the post-MR run
SCRATCH_DIR = os.path.join(_REPO_ROOT, "tmp-artifacts", "verify-fix-live")  # override if you'd rather use your session's scratchpad
TICKET = "MES-XXXX"
# ------------------------------------------------------------

os.makedirs(SCRATCH_DIR, exist_ok=True)

account = get_agent_account(AGENT_ID, label=f"{TICKET}_verify")

with sync_playwright() as p:
    browser = p.chromium.launch()
    context = browser.new_context(
        permissions=["microphone"],
        viewport={"width": 1280, "height": 900},  # narrow this if the bug is viewport-specific
        record_video_dir=f"{SCRATCH_DIR}/{TICKET}_video",
        record_video_size={"width": 1280, "height": 900},
    )
    page = context.new_page()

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

    # --- TODO: reproduce the ticket's exact repro steps here ---
    # e.g. page.locator('[data-test="..."]').click()

    # --- TODO: assert the SPECIFIC bug symptom is gone, not just "no crash" ---
    # e.g. assert page.get_by_text("No conversation selected").count() == 0

    page.screenshot(path=f"{SCRATCH_DIR}/{TICKET}_final.png")
    page.wait_for_timeout(1500)  # hold the final frame for the video
    context.close()  # finalizes the video file to disk
    browser.close()

print(f"Done. Screenshot: {SCRATCH_DIR}/{TICKET}_final.png")
print(f"Video dir: {SCRATCH_DIR}/{TICKET}_video/")

# --- Upload evidence to GitLab (run separately, after confirming the script passed) ---
# TOKEN=$(rtk proxy glab config get token --host ci.example.com | tr -d '\n')
# curl -s -X POST -H "Authorization: Bearer $TOKEN" \
#   --form "file=@<screenshot_path>" \
#   "https://ci.example.com/api/v4/projects/<project_id>/uploads"
# -> returns {"markdown": "![...](...)"} -- embed that markdown in the MR
#    description's Demo section (pre-MR) or a new `glab mr note` comment (post-MR).
