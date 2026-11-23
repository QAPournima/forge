from datetime import datetime, timedelta, timezone

import pytest

from cdo_agent import daily_status
from cdo_agent.config import ConfigError, load_config
from cdo_agent.runner import Ctx, run_once
from cdo_agent.state import StateStore, TicketState
from tests.conftest import make_config
from tests.test_config import ENV, _root

NOW = datetime(2026, 10, 12, 14, 0, tzinfo=timezone.utc)
ME = "me"


def comment(who, at, text="hello", mention=None, account="atlassian", acc_id=None):
    content = [{"type": "text", "text": text}]
    if mention:
        content.append({"type": "mention", "attrs": {"id": mention, "text": "@Me"}})
    return {"author": {"displayName": who, "accountId": acc_id or who, "accountType": account},
            "created": at.strftime("%Y-%m-%dT%H:%M:%S.000+0000"),
            "body": {"type": "doc", "content": [{"type": "paragraph", "content": content}]}}


def issue(key, comments=(), assignee=None, summary=None):
    return {"key": key, "fields": {"summary": summary or f"{key} summary", "assignee": assignee,
                                   "comment": {"comments": list(comments)}}}


def mine(at, text="my note"):
    return comment("Me", at, text, acc_id=ME)


def group_of(cfg, tmp_path, iss, st=None):
    return daily_status.classify(iss, st, ME, NOW)


H = timedelta(hours=1)


def test_mention_after_my_comment_needs_you(cfg, tmp_path):
    iss = issue("MES-1", [mine(NOW - 5 * H), comment("Daniel", NOW - H, "So this would cause", mention=ME)])
    g, why = group_of(cfg, tmp_path, iss)
    assert g == "needs_you" and "Daniel mentioned you 13:00" in why and "«So this would cause" in why


def test_mention_before_my_comment_does_not(cfg, tmp_path):
    iss = issue("MES-1", [comment("Daniel", NOW - 5 * H, "hi", mention=ME), mine(NOW - H)])
    assert group_of(cfg, tmp_path, iss) == ("quiet", "your comment is the latest")


def test_mention_of_someone_else_is_not_me(cfg, tmp_path):
    iss = issue("MES-1", [comment("Daniel", NOW - H, "hi", mention="other")])
    assert group_of(cfg, tmp_path, iss)[0] == "others"


def test_airbot_and_non_atlassian_comments_are_ignored(cfg, tmp_path):
    iss = issue("MES-1", [comment("Airbot", NOW - H, "noise", mention=ME),
                          comment("Some App", NOW - H, "app", account="app", mention=ME)])
    assert group_of(cfg, tmp_path, iss)[0] == "no_review"


@pytest.mark.parametrize("step", sorted(daily_status.WAITING_STEPS))
def test_bot_waiting_for_my_reply_needs_you(cfg, tmp_path, step):
    g, why = group_of(cfg, tmp_path, issue("MES-1", [mine(NOW - H)]), TicketState("MES-1", step=step))
    assert g == "needs_you" and why.startswith("bot ")


def test_dormant_is_not_waiting(cfg, tmp_path):
    st = TicketState("MES-1", step="dormant", history=[{"at": "x", "event": 'user replied to the plan "ok"'}])
    assert group_of(cfg, tmp_path, issue("MES-1"), st)[0] == "quiet"


def test_skipped_by_user_without_my_jira_comment(cfg, tmp_path):
    st = TicketState("MES-1", step="skipped_by_user")
    assert group_of(cfg, tmp_path, issue("MES-1"), st) == ("needs_you", "you skipped it in the bot, nothing in Jira")
    g, _ = group_of(cfg, tmp_path, issue("MES-1", [mine(NOW - H)]), st)
    assert g == "quiet"


def test_someone_elses_latest_comment_is_others_working(cfg, tmp_path):
    iss = issue("MES-1", [mine(NOW - 30 * H), comment("James Webster", NOW - 30 * H + 10 * H, "Update on the follow-ups")])
    g, why = group_of(cfg, tmp_path, iss)
    assert g == "others" and why.startswith("James Webster Sun 11 Oct ") and "«Update on the follow-ups»" in why


def test_no_comments_and_no_reply_is_no_review_yet(cfg, tmp_path):
    st = TicketState("MES-1", step="skipped_needs_human", reason="operational ask")
    assert group_of(cfg, tmp_path, issue("MES-1"), st) == ("no_review", "bot: needs a human (operational ask)")
    assert group_of(cfg, tmp_path, issue("MES-1"), None)[0] == "no_review"


def test_plan_ok_but_draft_unanswered_is_quiet(cfg, tmp_path):
    st = TicketState("MES-1", step="dormant", history=[{"at": "x", "event": 'user replied to the plan "ok"'}])
    assert group_of(cfg, tmp_path, issue("MES-1"), st) == ("quiet", "bot: dormant")


def test_query_covers_support_and_cdo_open_tickets_without_created_filter(cfg):
    q = daily_status.jira_query(cfg)
    assert 'issuetype IN ("Support Ticket", "CDO")' in q and 'status NOT IN ("Done", "Closed", "Won\'t Do")' in q
    assert "created" not in q


def test_message_groups_links_and_footer(cfg, tmp_path):
    store = StateStore(tmp_path / "s")
    issues = [issue("MES-2", [comment("Daniel", NOW - H, "ping", mention=ME)], summary="x" * 100),
              issue("MES-1", [comment("James", NOW - 2 * H, "an update")]), issue("MES-3")]
    text = daily_status.build_message(cfg, issues, store, ME, NOW)
    assert text.startswith(":sunrise: *CDO / support tickets — Mon 12 Oct* (3 open)")
    assert text.index("Needs you") < text.index("Others working") < text.index("No human review yet")
    assert "<https://jira.example/browse/MES-2|MES-2>" in text and "x" * 69 + "…" in text and "x" * 70 not in text
    assert text.endswith(daily_status.FOOTER)


def test_message_is_truncated_with_and_n_more(cfg, tmp_path):
    store = StateStore(tmp_path / "s")
    issues = [issue(f"MES-{i}", [comment("James", NOW - H, "y" * 200)], summary="s" * 70) for i in range(1000, 1060)]
    text = daily_status.build_message(cfg, issues, store, ME, NOW)
    assert len(text) <= 3500 and "…and " in text and " more" in text and text.endswith(daily_status.FOOTER)


def test_empty_case(cfg, tmp_path):
    assert (daily_status.build_message(cfg, [], StateStore(tmp_path / "s"), ME, NOW)
            == ":sunrise: CDO / support tickets — Mon 12 Oct: nothing open.")


# ---- once-per-day guard (through the runner)

class Jira:
    def __init__(self, issues):
        self.issues, self.queries = issues, []

    def myself(self):
        return {"accountId": ME}

    def search(self, jql, fields=("summary",)):
        self.queries.append((jql, tuple(fields)))
        return self.issues if "created" not in jql else []

    def get_issue(self, key):
        return {"key": key, "fields": {}}


class Slack:
    def __init__(self, fail=0):
        self.posts, self.fail = [], fail

    def lookup_user_id(self, email):
        return "U1"

    def usergroup_members(self, gid):
        return ["U1"]

    def post_dm(self, channel, text, thread_ts=None):
        if self.fail:
            self.fail -= 1
            raise RuntimeError("slack down")
        self.posts.append(text)
        return ("D1", "1.0")

    def __getattr__(self, name):  # anything else the run reads: nothing there
        return lambda *a, **k: []


def _run(tmp_path, now, jira=None, slack=None, meta=None, hhmm=(8, 0), dry=False):
    cfg = make_config(tmp_path, daily_status_time=hhmm)
    store = StateStore(cfg.state_dir)
    base = {"last_run_at": (now - timedelta(minutes=30)).isoformat(), "last_slack_read_at": now.isoformat(),
            "slack_user_id": "U1", "jira_account_id": ME, "control_read_ts": "1000.0"}
    store.write_meta({**base, **(meta or {})} if meta != "keep" else store.read_meta())
    ctx = Ctx(cfg=cfg, store=store, jira=jira or Jira([issue("MES-1")]), slack=slack or Slack(),
              claude=lambda *a, **k: None, now=now, dry_run=dry)
    run_once(ctx)
    return store, ctx


def _status_posts(slack):
    return [p for p in slack.posts if "CDO / support tickets" in p]


def test_posts_on_first_run_at_or_after_the_time_and_not_twice(tmp_path):
    slack, jira = Slack(), Jira([issue("MES-1")])
    store, _ = _run(tmp_path, NOW, jira, slack)
    assert len(_status_posts(slack)) == 1 and store.read_meta()["daily_status_date"] == "2026-10-12"
    assert jira.queries[-1][1] == daily_status.FIELDS
    cfg = make_config(tmp_path, daily_status_time=(8, 0))
    ctx = Ctx(cfg=cfg, store=store, jira=jira, slack=slack, claude=lambda *a, **k: None,
              now=NOW + timedelta(minutes=30), dry_run=False)
    run_once(ctx)
    assert len(_status_posts(slack)) == 1


def test_not_before_the_time(tmp_path):
    slack = Slack()
    store, _ = _run(tmp_path, NOW, slack=slack, hhmm=(14, 1))
    assert not _status_posts(slack) and "daily_status_date" not in store.read_meta()
    slack2 = Slack()
    _run(tmp_path / "b", NOW, slack=slack2, hhmm=(14, 0))
    assert len(_status_posts(slack2)) == 1


def test_a_new_day_posts_again(tmp_path):
    slack = Slack()
    _run(tmp_path, NOW, slack=slack, meta={"daily_status_date": "2026-10-11"})
    assert len(_status_posts(slack)) == 1


def test_failed_post_is_logged_not_marked_and_retried(tmp_path):
    slack = Slack(fail=1)
    store, ctx = _run(tmp_path, NOW, slack=slack)
    assert any("could not post the daily status" in m for m in ctx.log)
    assert "daily_status_date" not in store.read_meta() and not _status_posts(slack)
    assert store.read_meta()["last_run_at"] == NOW.isoformat()      # the run itself went on
    _run(tmp_path, NOW, slack=slack, meta="keep")
    assert len(_status_posts(slack)) == 1


def test_failing_jira_search_is_logged_and_retried(tmp_path):
    class Boom(Jira):
        def search(self, jql, fields=()):
            if "created" not in jql:
                raise RuntimeError("jira down")
            return []
    store, ctx = _run(tmp_path, NOW, jira=Boom([]))
    assert any("could not post the daily status" in m for m in ctx.log)
    assert "daily_status_date" not in store.read_meta()


def test_not_when_the_bot_is_stopped(tmp_path):
    slack = Slack()
    store, _ = _run(tmp_path, NOW, slack=slack, meta={"paused": True})
    assert not _status_posts(slack) and "daily_status_date" not in store.read_meta()
    cfg = make_config(tmp_path / "x")
    assert not daily_status._due(cfg, {"paused": True}, NOW)


def test_only_my_or_unassigned_tickets_are_listed(tmp_path):
    slack = Slack()
    _run(tmp_path, NOW, jira=Jira([issue("MES-1", assignee={"accountId": ME}), issue("MES-2", assignee={"accountId": "x"})]),
         slack=slack)
    text = _status_posts(slack)[0]
    assert "MES-1" in text and "MES-2" not in text and "(1 open)" in text


def test_dry_run_post_carries_the_dry_run_prefix(tmp_path):
    slack = Slack()
    _run(tmp_path, NOW, slack=slack, dry=True)
    assert "[DRY RUN]" in _status_posts(slack)[0]


# ---- config

def test_daily_status_time_default_and_parse(tmp_path, monkeypatch):
    import yaml
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    path = root / "config" / "settings.yaml"
    data = yaml.safe_load(path.read_text())
    assert load_config(root).daily_status_time == (8, 0)           # the shipped value
    data.pop("daily_status_time", None)
    path.write_text(yaml.safe_dump(data))
    assert load_config(root).daily_status_time == (8, 0)           # an older settings file
    data["daily_status_time"] = "07:45"
    path.write_text(yaml.safe_dump(data))
    assert load_config(root).daily_status_time == (7, 45)


@pytest.mark.parametrize("bad", ["8am", "24:00", "08:60", "", "0800", 8])
def test_daily_status_time_invalid_is_a_config_error(tmp_path, monkeypatch, bad):
    import yaml
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    path = root / "config" / "settings.yaml"
    data = yaml.safe_load(path.read_text())
    data["daily_status_time"] = bad
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError, match="daily_status_time"):
        load_config(root)


def test_text_keeps_paragraphs_apart():
    doc = {"type": "doc", "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "Update from "}, {"type": "text", "text": "Friday."}]},
        {"type": "paragraph", "content": [{"type": "text", "text": "Conversations done"}]}]}
    assert daily_status._clip(daily_status._text(doc), 90) == "Update from Friday. Conversations done"
