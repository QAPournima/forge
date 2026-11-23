from unittest.mock import MagicMock

import pytest

from ticket_ci.jira import JiraClient, JiraError, adf_mention, from_env


def resp(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.ok = 200 <= status < 300
    r.text = "x" if body is not None else ""
    r.json.return_value = body
    return r


def client(*responses):
    s = MagicMock()
    s.headers = {}
    s.request.side_effect = list(responses)
    return JiraClient("https://j.example/", "me@x.io", "tok", session=s), s


def test_basic_auth_set():
    c, s = client()
    assert s.auth == ("me@x.io", "tok")
    assert c.base_url == "https://j.example"


def test_search_paginates():
    c, s = client(resp(body={"issues": [{"key": "A-1"}], "nextPageToken": "t"}),
                  resp(body={"issues": [{"key": "A-2"}], "isLast": True}))
    out = c.search("project = A", fields=("summary", "status"))
    assert [i["key"] for i in out] == ["A-1", "A-2"]
    first = s.request.call_args_list[0]
    assert first.args[:2] == ("GET", "https://j.example/rest/api/3/search/jql")
    assert first.kwargs["params"]["fields"] == "summary,status"
    assert s.request.call_args_list[1].kwargs["params"]["nextPageToken"] == "t"


def test_get_issue():
    c, s = client(resp(body={"key": "A-1"}))
    assert c.get_issue("A-1") == {"key": "A-1"}
    assert "/rest/api/2/issue/A-1" in s.request.call_args.args[1]


def test_add_comment_returns_id():
    c, s = client(resp(201, {"id": "77"}))
    assert c.add_comment("A-1", {"type": "doc"}) == "77"
    assert s.request.call_args.kwargs["json"] == {"body": {"type": "doc"}}


def test_current_status():
    c, _ = client(resp(body={"fields": {"status": {"name": "Assigned to QA"}}}))
    assert c.current_status("A-1") == "Assigned to QA"


def test_get_transitions():
    c, _ = client(resp(body={"transitions": [{"id": "5"}]}))
    assert c.get_transitions("A-1") == [{"id": "5"}]


def test_transition_to_picks_by_target_name():
    c, s = client(resp(body={"transitions": [{"id": "1", "to": {"name": "Done"}},
                                             {"id": "2", "to": {"name": "Ready for production"}}]}),
                  resp(204, None))
    assert c.transition_to("A-1", "Ready For Production") is True
    post = s.request.call_args_list[1]
    assert post.args[0] == "POST" and post.kwargs["json"] == {"transition": {"id": "2"}}


def test_transition_to_no_match_does_not_post():
    c, s = client(resp(body={"transitions": [{"id": "1", "to": {"name": "Done"}}]}))
    assert c.transition_to("A-1", "Nope") is False
    assert s.request.call_count == 1


def test_user_by_email_found_and_none():
    c, s = client(resp(body=[{"accountId": "abc", "emailAddress": "a@x.io"}]), resp(body=[]))
    assert c.user_by_email("a@x.io") == "abc"
    assert s.request.call_args.kwargs["params"] == {"query": "a@x.io"}
    assert c.user_by_email("b@x.io") is None


def test_user_by_email_prefers_exact_match():
    c, _ = client(resp(body=[{"accountId": "1", "emailAddress": "other@x.io"},
                             {"accountId": "2", "emailAddress": "A@x.io"}]))
    assert c.user_by_email("a@x.io") == "2"


def test_user_by_email_blank():
    c, s = client()
    assert c.user_by_email("") is None
    assert s.request.call_count == 0


def test_error_on_non_2xx():
    c, _ = client(resp(403, {"errorMessages": ["no"]}))
    with pytest.raises(JiraError) as e:
        c.get_issue("A-1")
    assert e.value.status == 403


def test_adf_mention():
    assert adf_mention("abc", "Pia") == {"type": "mention", "attrs": {"id": "abc", "text": "@Pia"}}


def test_from_env(monkeypatch):
    monkeypatch.setenv("JIRA_EMAIL", "e")
    monkeypatch.setenv("JIRA_API_TOKEN", "t")
    monkeypatch.delenv("JIRA_BASE_URL", raising=False)
    assert from_env().base_url == "https://jira.example.com"


def test_from_env_missing(monkeypatch):
    monkeypatch.delenv("JIRA_EMAIL", raising=False)
    monkeypatch.delenv("JIRA_API_TOKEN", raising=False)
    with pytest.raises(JiraError):
        from_env()


def test_credentials_fallback_and_missing():
    from ticket_ci.jira import JiraError, credentials
    assert credentials({"JIRA_EMAIL": "a", "JIRA_API_TOKEN": "b"})[1:] == ("a", "b")
    assert credentials({"ATLASSIAN_EMAIL": "c", "ATLASSIAN_API_TOKEN": "d"})[1:] == ("c", "d")
    assert credentials({"JIRA_EMAIL": "a", "JIRA_API_TOKEN": "b", "ATLASSIAN_EMAIL": "c", "ATLASSIAN_API_TOKEN": "d"})[1:] == ("a", "b")
    with pytest.raises(JiraError, match="JIRA_EMAIL"):
        credentials({})


def test_credentials_never_mix_pairs():
    from ticket_ci.jira import JiraError, credentials
    assert credentials({"JIRA_EMAIL": "a", "ATLASSIAN_EMAIL": "c", "ATLASSIAN_API_TOKEN": "d"})[1:] == ("c", "d")
    assert credentials({"JIRA_API_TOKEN": "b", "ATLASSIAN_EMAIL": "c", "ATLASSIAN_API_TOKEN": "d"})[1:] == ("c", "d")
    with pytest.raises(JiraError, match="JIRA_EMAIL"):
        credentials({"JIRA_EMAIL": "a", "ATLASSIAN_API_TOKEN": "d"})
