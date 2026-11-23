from cdo_agent.jira import JiraClient, assignee_id, issue_brief
from tests.fakes import FakeResponse, FakeSession


def _client(*responses):
    s = FakeSession(responses)
    return JiraClient("https://jira.example/", "a@b.c", "tok", session=s), s


def test_search_follows_next_page_token():
    c, s = _client(
        FakeResponse(payload={"issues": [{"key": "MES-1"}], "nextPageToken": "p2", "isLast": False}),
        FakeResponse(payload={"issues": [{"key": "MES-2"}], "isLast": True}),
    )
    assert [i["key"] for i in c.search("project = MES")] == ["MES-1", "MES-2"]
    assert s.calls[1][2]["params"]["nextPageToken"] == "p2"
    assert s.calls[0][1] == "https://jira.example/rest/api/3/search/jql"
    assert s.auth == ("a@b.c", "tok")


def test_search_keeps_paging_when_islast_is_missing():
    c, s = _client(
        FakeResponse(payload={"issues": [{"key": "MES-1"}], "nextPageToken": "p2"}),
        FakeResponse(payload={"issues": [{"key": "MES-2"}]}),
    )
    assert [i["key"] for i in c.search("project = MES")] == ["MES-1", "MES-2"]


def test_transition_to_picks_transition_by_target_status():
    c, s = _client(
        FakeResponse(payload={"transitions": [{"id": "11", "to": {"name": "To Do"}},
                                              {"id": "21", "to": {"name": "In Progress"}}]}),
        FakeResponse(status=204),
    )
    assert c.transition_to("MES-1", "in progress") is True
    assert s.calls[1][2]["json"] == {"transition": {"id": "21"}}


def test_transition_to_returns_false_when_not_available():
    c, _ = _client(FakeResponse(payload={"transitions": []}))
    assert c.transition_to("MES-1", "In Progress") is False


def test_add_comment_and_assign():
    c, s = _client(FakeResponse(payload={"id": "777"}), FakeResponse(status=204))
    doc = {"type": "doc", "version": 1, "content": []}
    assert c.add_comment("MES-1", doc) == "777"
    c.assign("MES-1", "acc-1")
    assert s.calls[0][2]["json"] == {"body": doc}
    assert s.calls[1][0] == "PUT" and s.calls[1][2]["json"] == {"accountId": "acc-1"}


def test_assignee_id_and_brief():
    issue = {"key": "MES-1", "fields": {
        "summary": "Webhook id wrong", "issuetype": {"name": "CDO"}, "status": {"name": "To Do"},
        "labels": ["webhooks"], "description": "Steps...", "assignee": None,
        "comment": {"comments": [{"author": {"displayName": "Ann"}, "created": "2026-10-05T10:00:00.000+0000", "body": "same here"}]}}}
    assert assignee_id(issue) is None
    assert assignee_id({"fields": {"assignee": {"accountId": "x"}}}) == "x"
    brief = issue_brief(issue)
    assert "Summary: Webhook id wrong" in brief and "Comment by Ann" in brief and "same here" in brief


def test_brief_can_include_every_comment():
    comments = [{"author": {"displayName": f"P{i}"}, "created": "2026-10-01T10:00", "body": f"comment {i}"}
                for i in range(30)]
    issue = {"key": "MES-1", "fields": {"comment": {"comments": comments}}}
    brief = issue_brief(issue, max_comments=None)
    assert "comment 0" in brief and "comment 29" in brief


def test_brief_says_when_comments_were_left_out():
    comments = [{"author": {"displayName": "P"}, "created": "x", "body": f"c{i}"} for i in range(8)]
    brief = issue_brief({"key": "MES-1", "fields": {"comment": {"comments": comments}}}, max_comments=5)
    assert "3 earlier comments not shown" in brief


def test_brief_says_when_jira_returned_fewer_comments_than_exist():
    issue = {"key": "MES-1", "fields": {"comment": {"total": 60, "comments": [
        {"author": {"displayName": "P"}, "created": "x", "body": "c"}]}}}
    assert "59 more comments in Jira" in issue_brief(issue, max_comments=None)
