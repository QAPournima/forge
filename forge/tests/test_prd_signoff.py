"""Sign-off marks the page VERIFIED only when every AC has a passing check."""

from ondemand.prd_doc import html_page, render_prd
from ondemand.prd_signoff import apply_signoff, cross_verify, signoff_text
from ondemand.providers import create_confluence_page, get_confluence_page, update_confluence_page


def _page(tmp_path):
    body = render_prd(
        "QH-8", "Gift note", "U_ANA",
        title="Gift note",
        live=["The cart has no gift note.", "A shopper can add a one-line note."],
    )
    env = {"JIRA_API_TOKEN": "dummy-jira-token", "DUMMY_CONFLUENCE": "true"}
    return create_confluence_page("PRD", body, "QH-8", env=env, state_dir=tmp_path), env


def test_every_passing_criterion_verifies_the_page(tmp_path):
    created, env = _page(tmp_path)
    spec = created["ai_spec"]
    mrs = [
        {"ticket_key": "QH-8-1", "mr_url": "mr-1", "acceptance_criteria_ids": ["AC-1"]},
        {"ticket_key": "QH-8-2", "mr_url": "mr-2", "acceptance_criteria_ids": ["AC-2"]},
    ]
    scenarios = [
        {"ac_id": "AC-1", "name": "note absent", "status": "passed"},
        {"ac_id": "AC-2", "name": "note added", "status": "passed"},
    ]
    result = cross_verify(spec, mrs, scenarios)
    assert result["verdict"] == "VERIFIED"
    assert result["missing"] == []
    body = apply_signoff(created["body"], result)
    update_confluence_page(created["page_id"], body, env=env, state_dir=tmp_path)
    fetched = get_confluence_page("QH-8", env=env, state_dir=tmp_path)
    assert "`VERIFIED`" in fetched["human_markdown"]
    assert "AC-1" in fetched["human_markdown"]
    assert "PASS" in fetched["human_markdown"]


def test_a_missing_criterion_stays_incomplete(tmp_path):
    created, _env = _page(tmp_path)
    result = cross_verify(
        created["ai_spec"],
        [{"ticket_key": "QH-8-1", "mr_url": "mr-1", "acceptance_criteria_ids": ["AC-1"]}],
        [{"ac_id": "AC-1", "name": "note absent", "status": "passed"}],
    )
    assert result["verdict"] == "INCOMPLETE"
    assert result["missing"] == ["AC-2"]
    assert "AC-2" in signoff_text(result, "QH-8")
    body = apply_signoff(created["body"], result)
    assert "`INCOMPLETE`" in body


def test_the_prd_page_renders_as_a_document(tmp_path):
    created, _env = _page(tmp_path)
    page = html_page(created["body"], "QH-8")
    assert "<table>" in page
    assert "<th>" in page
    assert "**" not in page
    assert "<li>" in page
    assert "Execution spec" in page
    assert 'href="http://127.0.0.1:8010/prd/QH-8"' in page
    assert "1 version" in page


def test_a_change_keeps_the_same_prd_and_adds_a_version(tmp_path):
    from ondemand.prd_doc import apply_revision

    created, env = _page(tmp_path)
    revised_body = apply_revision(created["body"], "Show the note under the price.")
    revised = update_confluence_page(created["page_id"], revised_body, env=env, state_dir=tmp_path)
    assert revised["page_id"] == "QH-8"
    assert revised["versions"] == [1, 2]
    assert "Show the note under the price." in revised["human_markdown"]
    assert "Show the note under the price." not in (tmp_path / "versions" / "QH-8" / "v1.md").read_text()
