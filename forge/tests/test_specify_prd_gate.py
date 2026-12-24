"""Specify publishes a draft and re-reads it on Approve. Auto mode does not pause."""

from ondemand.app import handle_interaction
from ondemand.catalog import REVIEW_CHANNEL_ID
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack


def _start(svc, slack, spec_id, auto=False):
    selected = [{"value": "on"}] if auto else []
    return handle_interaction(svc, {
        "user": {"id": "U_ANA"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": slack.posts[-1]["ts"]},
        "actions": [{"action_id": "specify_start", "value": spec_id}],
        "state": {"values": {"auto_mode": {"auto_mode": {"selected_options": selected}}}},
    }, lambda *_: {})


def test_a_raw_prompt_pauses_until_approve_rereads_the_page(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "701.0"}, "Add a gift note on the cart")
    spec_id = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start(svc, slack, spec_id) is None
    row = svc.store.specification(int(spec_id))
    assert row["status"] == "WAITING_PRD_APPROVAL"
    assert row["prd_status"] == "DRAFT"
    assert row["confluence_page_id"]
    page = tmp_path / "state" / "confluence" / f"{row['confluence_page_id']}.md"
    page.write_text(page.read_text().replace("Add a gift note on the cart", "EDITED-RULE"))

    assert handle_interaction(svc, {
        "user": {"id": "U_ANA"},
        "channel": {"id": REVIEW_CHANNEL_ID},
        "message": {"ts": "701.0"},
        "actions": [{"action_id": "specify_yes", "value": spec_id}],
    }, lambda *_: {}) is None
    approved = svc.store.specification(int(spec_id))
    assert approved["prd_status"] == "APPROVED"
    assert "EDITED-RULE" in approved["ai_spec"]
    assert int(approved["confluence_version"]) >= 2


def test_auto_mode_waits_for_a_person_to_approve_the_prd(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack)
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "702.0"}, "Add a gift note on the cart")
    spec_id = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start(svc, slack, spec_id, auto=True) is None
    row = svc.store.specification(int(spec_id))
    assert row["prd_status"] == "DRAFT"
    assert row["status"] == "WAITING_PRD_APPROVAL"
    assert svc.specify_review("U_ANA", spec_id, "approve") is None
    approved = svc.store.specification(int(spec_id))
    assert approved["prd_status"] == "APPROVED"
    assert approved["status"] == "testing"


def test_a_prd_change_writes_the_next_version_of_the_same_page(tmp_path):
    slack = ChannelSlack()
    svc = Service(Store(tmp_path / "qh.sqlite"), FakeGitLab(), slack, public_url="http://127.0.0.1:8010")
    svc.begin_specify(REVIEW_CHANNEL_ID, {"user": "U_ANA", "ts": "703.0"}, "Add a gift note on the cart")
    spec_id = slack.posts[-1]["blocks"][-1]["elements"][0]["value"]
    assert _start(svc, slack, spec_id) is None
    first = svc.store.specification(int(spec_id))
    assert svc.specify_review("U_ANA", spec_id, "change", "Show the note under the price.") is None
    revised = svc.store.specification(int(spec_id))
    assert revised["confluence_page_id"] == first["confluence_page_id"]
    assert int(revised["confluence_version"]) == 2
    folder = tmp_path / "state" / "confluence"
    assert (folder / "versions" / first["confluence_page_id"] / "v1.md").is_file()
    assert "Show the note under the price." in (folder / f"{first['confluence_page_id']}.md").read_text()
    assert any("Same PRD, version 2" in reply["text"] for reply in slack.replies)
