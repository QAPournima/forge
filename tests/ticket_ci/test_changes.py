"""changes.py: a Jira issue and a GitLab MR as the planner reads them."""
from ticket_ci import changes


class FakeGitlab:
    def __init__(self, commits=(), notes=()):
        self.commits, self.notes = list(commits), notes

    def mr_changes(self, project, iid):
        return {"files": ["a.ts"], "diff": "d", "truncated": False, "hash": "h1"}

    def mr_commits(self, project, iid):
        return self.commits

    def mr_notes(self, project, iid):
        if isinstance(self.notes, Exception):
            raise self.notes
        return self.notes


MR = {"project": "g/p", "iid": 3, "title": "MES-000 fix"}


def test_bot_comments_are_detected_by_account_type_and_footer_tag():
    assert changes.is_bot_comment({"author": {"accountType": "app"}, "body": "x"})
    assert changes.is_bot_comment({"author": {"accountType": "atlassian"}, "body": "report \U0001F916 Verified"})
    assert not changes.is_bot_comment({"author": {"accountType": "atlassian"}, "body": "please retest"})


def test_ticket_from_issue_drops_bot_comments():
    issue = {"key": "MES-000", "fields": {"summary": "S", "comment": {"comments": [
        {"author": {"displayName": "A"}, "body": "hi"}, {"author": {"displayName": "B"}, "body": "report \U0001F916"}]}}}
    assert [c["author"] for c in changes.ticket_from_issue(issue)["comments"]] == ["A"]


def test_ticket_from_issue_keeps_the_comment_date():
    issue = {"key": "MES-000", "fields": {"summary": "S", "comment": {"comments": [
        {"author": {"displayName": "A"}, "body": "hi", "created": "2026-10-21T09:00:00.000+0000"}]}}}
    assert changes.ticket_from_issue(issue)["comments"] == [{"author": "A", "body": "hi", "created": "2026-10-21T09:00:00.000+0000"}]


def test_change_for_passes_the_description_commits_and_notes():
    mr = {**MR, "description": "MR says code"}
    ch = changes.change_for(mr, FakeGitlab([{"title": "t", "message": "m"}], [{"author": "Dev", "body": "n"}]))
    assert ch["description"] == "MR says code" and ch["commits"] == [{"title": "t", "message": "m"}]
    assert ch["notes"] == [{"author": "Dev", "body": "n"}] and ch["hash"] == "h1" and "context_unread" not in ch


def test_change_for_hash_ignores_description_commits_and_notes():
    base = changes.change_for(MR, FakeGitlab())["hash"]
    other = changes.change_for({**MR, "description": "new"}, FakeGitlab([{"title": "t"}], [{"body": "b"}]))["hash"]
    assert base == other


def test_change_for_survives_a_notes_fetch_error_and_names_it():
    ch = changes.change_for(MR, FakeGitlab(notes=RuntimeError("gitlab 500")))
    assert ch["notes"] == [] and ch["commits"] == [] and ch["context_unread"] == ["notes"]
