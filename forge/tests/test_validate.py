"""'qualityhub validate <MR links / ticket keys> [data: ...]' in the channel: one card, matched tests run at once."""

import json

from ondemand.gitlab import GitLabError
from ondemand.service import Service
from ondemand.store import Store

from test_canary_poc import FakeGitLab
from test_keyword import ChannelSlack

MR = "https://ci.example.com/example/group/messages/-/merge_requests/2866"
PLAN = {
    "ticket": "NUM-6615", "summary": "Multi WABA templates", "test_data": "",
    "mrs": [{"project": "example/group/messages", "iid": 2866, "title": "NUM-6615 multi WABA", "url": MR}],
    "plan": {
        "ticket": "NUM-6615", "triage": {"decision": "test", "app": "storefront", "reason": "UI change"},
        "acs": [{"text": "Template send uses the line's WABA", "inferred": False, "source": "description"},
                {"text": "Old companies keep the shared AccountSid", "inferred": True, "source": "diff"}],
        "not_applicable": [{"category": "permissions", "reason": "no role change"}],
        "left_out": ["over the 8-scenario cap: [edge] Very long template"],
        "plan_incomplete": True,
        "scenarios": [
            {"category": "happy_path", "title": "Send a template from a WABA B line", "action": "run",
             "catalog_id": "send_whatsapp_template", "run_mode": "ui", "test": "tests/test_send_whatsapp_template_live.py"},
            {"category": "edge", "title": "Old company creates a new WABA", "action": "generate",
             "catalog_id": None, "run_mode": "ui", "limit": {"kind": "data", "reason": "no old company"}},
        ],
        "covered_elsewhere": ["Meta webhook retries: unit tests"],
        "cost_usd": 0.42, "blocked": None,
    },
}


class PlanGitLab(FakeGitLab):
    def __init__(self, plan=PLAN, job_status="success"):
        super().__init__()
        self.plan = plan
        self.job_status = job_status

    def get_pipeline_jobs(self, project, pipeline_id):
        return [{"id": 700, "name": "qualityhub-plan", "status": self.job_status,
                 "web_url": "https://ci.example.com/example/group/checks/-/jobs/700"}]

    def get_job_artifact(self, project, job_id, path):
        assert (job_id, path) == (700, "qualityhub-plan/plan.json")
        if self.plan is None:
            raise GitLabError(404, "404 Not Found")
        return json.dumps(self.plan).encode()


def watching(tmp_path, gitlab=None):
    slack, gitlab = ChannelSlack(), gitlab or PlanGitLab()
    svc = Service(store=Store(tmp_path / "qh.sqlite"), gitlab=gitlab, slack=slack)
    svc.watch_channel()
    svc._last_seen = "100.000000"
    return svc, gitlab, slack


def ask(svc, slack, text, ts="101.000001"):
    slack.inbox.append({"ts": ts, "user": "U_ANA", "text": text})
    svc.watch_channel()


def test_validate_starts_a_plan_pipeline_and_says_so_in_the_thread(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, f"qualityhub validate <{MR}> NUM-6615 data: line 49459 storefront web")
    assert gitlab.created[-1]["variables"] == {"QH_VALIDATE": f"{MR} NUM-6615 data: line 49459"}
    reply = slack.replies[-1]
    assert reply["thread_ts"] == "101.000001" and "Planning" in reply["text"] and "<@U_ANA>" in reply["text"]
    assert "Matched automated tests run right after." in reply["text"] and "Nothing will run" not in reply["text"]
    assert svc.store.planning()[0]["card_ts"] == "reply.ts"
    assert not [p for p in slack.posts if "Please configure" in p["text"]]


def test_plain_keyword_still_posts_the_form(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, "qualityhub")
    assert gitlab.created == [] and [p for p in slack.posts if "Please configure" in p["text"]]


PLAN_RUN = dict(PLAN, tests=["tests/test_group_creation_reduced_view_live.py"])


def finished(tmp_path, plan):
    svc, gitlab, slack = watching(tmp_path, PlanGitLab(plan))
    ask(svc, slack, f"qualityhub validate <{MR}> storefront web")
    gitlab.scripted = ["success"]
    svc.validator.poll()
    return svc, gitlab, slack


def test_matched_tests_start_a_queued_run_with_no_approval(tmp_path):
    svc, gitlab, slack = finished(tmp_path, PLAN_RUN)
    req = svc.store.by_form(svc.channel, "reply.ts")
    assert req.tests == ("tests/test_group_creation_reduced_view_live.py",) and req.plan_job_id == 700
    assert req.reply_ts == "101.000001" and "2 scenarios" in req.plan_note and "1 automated" in req.plan_note
    assert gitlab.created[-1]["variables"]["QH_PLAN_JOB"] == "700"
    assert svc.store.planning() == []


def test_slack_never_gets_the_plan_text_or_the_note(tmp_path):
    svc, gitlab, slack = finished(tmp_path, PLAN_RUN)
    said = " ".join(r["text"] for r in slack.replies) + json.dumps(slack.updates)
    assert "Acceptance criteria" not in said and "contact the team" not in said and "AI cost" not in said


def test_nothing_matched_links_the_plan_page_and_runs_nothing(tmp_path):
    svc, gitlab, slack = finished(tmp_path, dict(PLAN, tests=[]))
    card = slack.updates[-1]
    assert card["ts"] == "reply.ts" and "0 automated, nothing ran" in card["text"]
    assert "qualityhub-plan/index.html" in card["text"]
    assert len(gitlab.created) == 1  # only the plan pipeline


def test_plan_error_is_shown_on_the_card(tmp_path):
    svc, gitlab, slack = finished(tmp_path, {"error": "Only MES, NUM tickets can be planned, not ABC-1."})
    assert "Only MES, NUM tickets" in slack.updates[-1]["text"]
    assert svc.store.planning() == []


def test_card_text_from_a_plan_cannot_mention_or_link(tmp_path):
    bad = dict(PLAN, tests=[], ticket="<!channel>")
    svc, gitlab, slack = finished(tmp_path, bad)
    assert "<!channel>" not in slack.updates[-1]["text"]


def test_a_retry_after_a_failed_start_does_not_create_a_second_request(tmp_path):
    svc, gitlab, slack = watching(tmp_path, PlanGitLab(PLAN_RUN))
    ask(svc, slack, f"qualityhub validate <{MR}> storefront web")
    gitlab.scripted = ["success", "success"]
    real = svc.dispatch
    svc.dispatch = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    svc.validator.poll()
    assert len(svc.store.planning()) == 1
    svc.dispatch = real
    svc.validator.poll()
    assert svc.store.planning() == [] and len(svc.store.jobs(svc.store.by_form(svc.channel, "reply.ts").id)) == 1


def test_a_lost_planning_reply_and_a_failed_start_keep_one_card_and_one_run(tmp_path):
    svc, gitlab, slack = watching(tmp_path, PlanGitLab(PLAN_RUN))
    real_reply, replies = slack.reply, []

    def lost_first(channel, thread_ts, text):
        replies.append(text)
        if len(replies) == 1:
            raise RuntimeError("slack down")
        return real_reply(channel, thread_ts, text)

    slack.reply = lost_first
    ask(svc, slack, f"qualityhub validate <{MR}> storefront web")
    assert svc.store.planning()[0].get("card_ts") is None
    gitlab.scripted = ["success", "success"]
    real_dispatch = svc.dispatch

    def dispatch_fails_once():
        svc.dispatch = real_dispatch
        raise RuntimeError("boom")

    svc.dispatch = dispatch_fails_once
    svc.validator.poll()
    assert len(svc.store.planning()) == 1
    svc.validator.poll()
    assert svc.store.planning() == [] and len(svc.store.jobs(svc.store.by_form(svc.channel, "reply.ts").id)) == 1
    assert len(gitlab.created) == 2
    assert sum("Plan ready." in r["text"] for r in slack.replies) == 1


def test_the_plan_note_leads_the_summary_and_the_result_links_the_plan():
    from types import SimpleNamespace
    from ondemand.catalog import canary_suite
    from ondemand.slack_ui import build_summary, format_result
    req = Store(":memory:").create("U_ANA", "C1", "card.ts", None, canary_suite(), thread_ts="1.1",
                                   tests=("tests/a_live.py",), plan_job_id=700, plan_note="Planned 2 scenarios for K · 1 automated tests")
    assert build_summary(req, [])[0]["text"]["text"].startswith("Planned 2 scenarios for K")
    result = SimpleNamespace(status="passed", total=0, categories={}, reason=None, failures=[],
                             duration_seconds=0, report_url="https://x.example.io/-/p/-/jobs/1/artifacts/history/r/live.html", job_url=None)
    assert "View test plan & results" in format_result(req, result)


def test_running_plan_waits(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, f"qualityhub validate {MR} storefront web")
    gitlab.scripted = ["running"]
    svc.poll()
    assert not slack.updates and len(svc.store.planning()) == 1


def test_plan_error_from_the_job_is_shown(tmp_path):
    gitlab = PlanGitLab(plan={"error": "No MR link or ticket key found."})
    svc, gitlab, slack = watching(tmp_path, gitlab)
    ask(svc, slack, "qualityhub validate please storefront web")
    gitlab.scripted = ["success"]
    svc.poll()
    assert "No MR link or ticket key found." in slack.updates[-1]["text"]


def test_failed_job_without_a_plan_links_its_log(tmp_path):
    gitlab = PlanGitLab(plan=None, job_status="failed")
    svc, gitlab, slack = watching(tmp_path, gitlab)
    ask(svc, slack, f"qualityhub validate {MR} storefront web")
    gitlab.scripted = ["failed"]
    svc.poll()
    text = slack.updates[-1]["text"]
    assert "could not be planned" in text and "/-/jobs/700" in text


def test_a_plan_is_still_posted_after_a_restart(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, f"qualityhub validate {MR} storefront web")
    again = Service(store=Store(tmp_path / "qh.sqlite"), gitlab=gitlab, slack=slack)
    gitlab.scripted = ["success"]
    again.poll()
    assert "Planned 2 scenarios" in slack.updates[-1]["text"]


def test_gitlab_refusing_the_pipeline_is_said_in_the_thread(tmp_path):
    svc, gitlab, slack = watching(tmp_path, PlanGitLab())
    gitlab.create_status = 403
    ask(svc, slack, f"qualityhub validate {MR} storefront web")
    assert "could not start" in slack.replies[-1]["text"]


def test_a_temporary_artifact_error_is_retried(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, f"qualityhub validate {MR} storefront web")
    real = gitlab.get_job_artifact
    gitlab.get_job_artifact = lambda *a: (_ for _ in ()).throw(GitLabError(502, "bad gateway"))
    gitlab.scripted = ["success", "success"]
    svc.poll()
    assert not slack.updates
    gitlab.get_job_artifact = real
    svc.poll()
    assert "Planned 2 scenarios" in slack.updates[-1]["text"]


def test_a_bare_validate_explains_and_starts_nothing(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, "qualityhub validate")
    assert gitlab.created == [] and "qualityhub validate <MR links" in slack.replies[-1]["text"]


def test_a_validate_with_no_platform_or_application_asks_once_and_starts_nothing(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, "qualityhub validate MES-5235")
    assert gitlab.created == [] and svc.store.planning() == []
    assert len(slack.replies) == 1 and slack.replies[-1]["text"].count("?") == 1


def test_a_validate_for_a_phone_that_is_not_plugged_in_stores_no_plan(tmp_path):
    from ondemand.phone import FakePhone, Phone
    svc, gitlab, slack = watching(tmp_path)
    svc.phone = FakePhone(Phone("ios", "iPhone"))
    ask(svc, slack, "qualityhub validate MES-5235 storefront android")
    assert gitlab.created == [] and svc.store.planning() == []
    assert "iPhone" in slack.replies[-1]["text"]


def test_a_phone_validate_outside_storefront_replies_with_the_reason_and_does_not_start(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, "qualityhub validate MES-5235 overview ios")
    assert gitlab.created == [] and svc.store.planning() == []
    assert slack.replies[-1]["text"].endswith("Mobile is only for Storefront.")


def test_a_matching_phone_validate_waits_for_the_plan_job(tmp_path):
    from ondemand.phone import FakePhone, Phone
    svc, gitlab, slack = watching(tmp_path)
    svc.phone = FakePhone(Phone("ios", "iPhone"))
    ask(svc, slack, "qualityhub validate MES-5235 storefront ios")
    assert gitlab.created == [] and svc.store.planning() == []
    assert "plan job" in slack.replies[-1]["text"]


def test_a_local_plan_is_not_stopped_after_five(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    svc.validator.plan_locally = lambda text: {}
    for i in range(6):
        ask(svc, slack, f"qualityhub validate {MR} storefront web", ts=f"20{i + 1}.000001")
    assert gitlab.created == []
    assert not any("plans in the last hour" in reply["text"] for reply in slack.replies)


def test_a_sixth_plan_still_starts(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    for i in range(6):
        ask(svc, slack, f"qualityhub validate {MR} storefront web", ts=f"10{i + 1}.000001")
    assert len(gitlab.created) == 6
    assert not any("plans in the last hour" in reply["text"] for reply in slack.replies)


def test_a_store_error_after_the_pipeline_does_not_start_another(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    svc.store.add_plan = lambda *a: (_ for _ in ()).throw(RuntimeError("disk full"))
    ask(svc, slack, f"qualityhub validate {MR} storefront web")
    svc.watch_channel()
    assert len(gitlab.created) == 1


def test_a_lost_planning_reply_does_not_start_a_second_pipeline(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    slack.reply = lambda *args: (_ for _ in ()).throw(RuntimeError("slack down"))
    ask(svc, slack, f"qualityhub validate {MR} storefront web")
    svc.watch_channel()
    assert len(gitlab.created) == 1


def test_a_plan_whose_card_update_failed_is_retried_on_the_next_poll(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, f"qualityhub validate {MR} storefront web")
    gitlab.scripted = ["success", "success", "success"]
    real, calls = slack.update_message, []

    def down_once(channel, ts, text, blocks):
        calls.append(text)
        if len(calls) == 1:
            raise RuntimeError("slack down")
        return real(channel, ts, text, blocks)

    slack.update_message = down_once
    svc.poll()
    assert len(svc.store.planning()) == 1
    svc.poll()
    svc.poll()
    assert len(slack.updates) == 1 and svc.store.planning() == []


def test_one_broken_plan_does_not_block_the_others(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, f"qualityhub validate {MR} storefront web", ts="101.000001")
    ask(svc, slack, f"qualityhub validate {MR} storefront web", ts="102.000001")
    first = gitlab.get_pipeline

    def broken(project, pipeline_id):
        if pipeline_id == 101:
            raise RuntimeError("gitlab hiccup")
        return first(project, pipeline_id)

    gitlab.get_pipeline = broken
    gitlab.scripted = ["success"]
    svc.poll()
    assert [u["ts"] for u in slack.updates if "Planned" in u["text"]] == ["reply.ts"] and len(svc.store.planning()) == 1


def test_a_validate_request_keeps_its_thread_tests_and_plan(tmp_path):
    from ondemand.catalog import canary_suite
    store = Store(tmp_path / "qh.sqlite")
    req = store.create("U_ANA", "C1", "card.ts", None, canary_suite(), thread_ts="101.1",
                       tests=("tests/a_live.py",), plan_job_id=700, plan_note="Planned 3 scenarios · 1 automated")
    again = store.get(req.id)
    assert (again.reply_ts, again.tests, again.plan_job_id, again.plan_note) == (
        "101.1", ("tests/a_live.py",), 700, "Planned 3 scenarios · 1 automated")
    plan_id = store.add_plan("C1", "101.1", "U_ANA", "MES-000", 9)
    store.set_plan_card(plan_id, "card.ts")
    assert store.planning()[0]["card_ts"] == "card.ts"


def test_a_form_request_still_replies_under_its_form(tmp_path):
    from ondemand.catalog import canary_suite
    req = Store(tmp_path / "qh.sqlite").create("U_ANA", "C1", "form.ts", None, canary_suite())
    assert req.reply_ts == "form.ts" and req.tests == ()


def test_runner_passes_the_tests_and_plan_job(tmp_path):
    from ondemand.catalog import canary_suite
    from ondemand.runners import GitLabRunner
    gitlab = FakeGitLab()
    store = Store(tmp_path / "qh.sqlite")
    req = store.create("U_ANA", "C1", "card.ts", None, canary_suite(), thread_ts="101.1",
                       tests=("tests/test_group_creation_reduced_view_live.py",), plan_job_id=700)
    GitLabRunner(gitlab, canary_suite()).start(store.jobs(req.id)[0], req)
    v = gitlab.created[-1]["variables"]
    assert v["QH_TESTS"] == "tests/test_group_creation_reduced_view_live.py" and v["QH_PLAN_JOB"] == "700"


def test_runner_passes_the_requester_name_on_validate_runs(tmp_path):
    from ondemand.catalog import canary_suite
    from ondemand.runners import GitLabRunner
    gitlab = FakeGitLab()
    store = Store(tmp_path / "qh.sqlite")
    req = store.create("U_ANA", "C1", "card.ts", None, canary_suite(), plan_job_id=700)
    GitLabRunner(gitlab, canary_suite(), names={"U_ANA": "Ana"}.get).start(store.jobs(req.id)[0], req)
    assert gitlab.created[-1]["variables"]["QH_REQUESTED_BY"] == "Ana"


def test_a_plain_run_sends_no_test_variables(tmp_path):
    from ondemand.catalog import canary_suite
    from ondemand.runners import GitLabRunner
    gitlab = FakeGitLab()
    store = Store(tmp_path / "qh.sqlite")
    req = store.create("U_ANA", "C1", "card.ts", None, canary_suite())
    GitLabRunner(gitlab, canary_suite()).start(store.jobs(req.id)[0], req)
    assert "QH_TESTS" not in gitlab.created[-1]["variables"] and "QH_PLAN_JOB" not in gitlab.created[-1]["variables"]


def test_live_counts_use_only_the_requested_tests():
    from ondemand.catalog import canary_suite
    from ondemand.runners import GitLabRunner
    runner = GitLabRunner(FakeGitLab(), canary_suite())
    assert runner._live_files("", ("tests/test_group_creation_reduced_view_live.py",)) == [
        "tests/test_group_creation_reduced_view_live.py"]


def test_a_validate_run_replies_in_the_users_thread_and_updates_the_card(tmp_path):
    from ondemand.catalog import canary_suite
    from test_canary_poc import FakeSlack
    gitlab, slack = FakeGitLab(), FakeSlack()
    svc = Service(store=Store(tmp_path / "qh.sqlite"), gitlab=gitlab, slack=slack)
    svc.store.create("U_ANA", "C1", "card.ts", None, canary_suite(), thread_ts="101.1",
                     tests=("tests/test_group_creation_reduced_view_live.py",), plan_job_id=700)
    svc.dispatch()
    assert slack.replies[-1]["thread_ts"] == "101.1" and "Execution started" in slack.replies[-1]["text"]
    assert slack.updates and all(u["ts"] == "card.ts" for u in slack.updates)
    gitlab.status[101] = "success"
    svc.poll()
    assert slack.replies[-1]["thread_ts"] == "101.1" and "Execution started" not in slack.replies[-1]["text"]
    assert all(r["thread_ts"] == "101.1" for r in slack.replies)


def test_the_local_runner_validates_on_this_machine(tmp_path):
    from ondemand.runners import LocalRunner
    slack, gitlab = ChannelSlack(), PlanGitLab(PLAN_RUN)
    svc = Service(store=Store(tmp_path / "qh.sqlite"), gitlab=gitlab, slack=slack,
                  runner=LocalRunner(str(tmp_path), str(tmp_path / "runs"), "http://x", command=["/usr/bin/true"]))
    svc.watch_channel()
    svc._last_seen = "100.000000"
    ask(svc, slack, f"qualityhub validate <{MR}> storefront web")
    assert gitlab.created == []
    form = slack.posts[-1]
    assert "Run tests" in form["text"] and "Start the run" in str(form["blocks"])
    assert svc.store.validate_form(svc.channel, form["ts"])["requester"] == "U_ANA"


def test_a_failed_name_lookup_is_logged(tmp_path, caplog):
    from ondemand.catalog import canary_suite
    from ondemand.runners import GitLabRunner

    def broken(user_id):
        raise RuntimeError("slack down")
    gitlab = FakeGitLab()
    store = Store(tmp_path / "qh.sqlite")
    req = store.create("U_ANA", "C1", "card.ts", None, canary_suite(), plan_job_id=700)
    GitLabRunner(gitlab, canary_suite(), names=broken).start(store.jobs(req.id)[0], req)
    assert gitlab.created[-1]["variables"]["QH_REQUESTED_BY"] == "U_ANA"
    assert "Slack name lookup failed" in caplog.text


# --- validate title, counts, not-run titles, wording, link previews ---

PLAN_TITLES = dict(PLAN, ticket="MES-5235", tests=["tests/test_group_creation_reduced_view_live.py"])


def test_a_validate_request_keeps_its_ticket_scenario_count_and_not_run_titles(tmp_path):
    from ondemand.catalog import canary_suite
    store = Store(tmp_path / "qh.sqlite")
    req = store.create("U_ANA", "C1", "card.ts", None, canary_suite(), tests=("tests/a_live.py",), plan_job_id=700,
                       plan_ticket="MES-5235", plan_scenarios=8, not_run=("Old company <b>", "Edge"))
    again = store.get(req.id)
    assert (again.plan_ticket, again.plan_scenarios, again.not_run) == ("MES-5235", 8, ("Old company <b>", "Edge"))
    plain = store.create("U_ANA", "C1", "card2.ts", None, canary_suite())
    assert (plain.plan_ticket, plain.plan_scenarios, plain.not_run) == (None, None, ())


def test_starting_a_validate_run_stores_the_ticket_and_the_scenarios_that_will_not_run(tmp_path):
    plan = json.loads(json.dumps(PLAN_TITLES))
    plan["plan"]["scenarios"][0]["test"] = "tests/test_group_creation_reduced_view_live.py"
    svc, gitlab, slack = finished(tmp_path, plan)
    req = svc.store.by_form(svc.channel, "reply.ts")
    assert req.plan_ticket == "MES-5235" and req.plan_scenarios == 2
    assert len(req.not_run) == 1 and req.not_run[0].startswith("Old company creates a new WABA: Skipped: ")


def test_a_validate_run_is_titled_with_its_ticket():
    from types import SimpleNamespace
    from ondemand.runners import _run_title
    assert _run_title(SimpleNamespace(plan_ticket="MES-5235", test_type="x", environment="staging")) == \
        "MES-5235 validation · Staging"
    assert "validation" not in _run_title(SimpleNamespace(plan_ticket=None, test_type="regression", environment="staging"))


def test_card_and_queued_page_use_the_validate_title(tmp_path):
    from ondemand.catalog import canary_suite
    from ondemand.slack_ui import build_summary
    store = Store(tmp_path / "qh.sqlite")
    req = store.create("U_ANA", "C1", "card.ts", None, canary_suite(), tests=("tests/a_live.py",), plan_job_id=700,
                       plan_ticket="MES-5235 <b>", plan_scenarios=3, not_run=("x",))
    text = build_summary(req, [])[0]["text"]["text"]
    assert "Storefront – MES-5235 &lt;b&gt; validation" in text and "Full non-regression" not in text
    svc = Service(store=store, gitlab=FakeGitLab(), slack=ChannelSlack())
    job = store.jobs(req.id)[0]
    assert svc.queued_info(job.id)["title"] == f"{req.public_id} · MES-5235 <b> validation · Staging"


def test_the_final_reply_counts_automated_tests_and_not_run():
    from types import SimpleNamespace
    from ondemand.catalog import canary_suite
    from ondemand.slack_ui import format_result
    req = Store(":memory:").create("U_ANA", "C1", "card.ts", None, canary_suite(), tests=("a", "b", "c"),
                                   plan_job_id=700, plan_ticket="K", plan_scenarios=8,
                                   not_run=("1", "2", "3", "4", "5"))
    result = SimpleNamespace(status="passed", total=3, passed=3, failed=0, skipped=0, categories={}, reason=None,
                             failures=[], duration_seconds=0, report_url=None, job_url=None, by_test=True)
    assert "*3 passed · 0 failed · 0 skipped* (of 3 automated tests) · 5 not run" in format_result(req, result)
    plain = Store(":memory:").create("U_ANA", "C1", "c.ts", None, canary_suite())
    assert "(of 3)" in format_result(plain, result) and "not run" not in format_result(plain, result)


def test_a_poll_counts_the_finished_validate_run_by_test_file(tmp_path):
    from ondemand.catalog import canary_suite
    from test_live_page import NEW, OLD, LiveGitLab, live_service
    import io, zipfile
    files = ("tests/test_login_live.py", "tests/test_send_sms_live.py")
    rid = NEW["run_id"]
    results = [{"scenario_name": "a", "passed": True, "test_file": files[0]},
               {"scenario_name": "b", "passed": True, "test_file": files[0]},
               {"scenario_name": "c", "passed": False, "test_file": files[1]}]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("history/index.json", json.dumps([OLD, NEW]))
        zf.writestr(f"history/{rid}/results.json", json.dumps(results))
        zf.writestr(f"history/{rid}/report/index.html", "<html></html>")
    gitlab = LiveGitLab(index=[OLD, NEW], job_status="success", scripted=["success"])
    gitlab.archive = buf.getvalue()
    svc, gitlab, slack = live_service(tmp_path, gitlab)
    svc.store.create("U_ANA", "C1", "card.ts", None, canary_suite(), thread_ts="101.1", tests=files, plan_job_id=700,
                     plan_ticket="K", plan_scenarios=4, not_run=("x", "y"))
    svc.dispatch()
    svc.poll()
    said = slack.replies[-1]["text"]
    assert "*1 passed · 1 failed · 0 skipped* (of 2 automated tests) · 2 not run" in said


def test_planning_text_gives_the_realistic_wait(tmp_path):
    svc, gitlab, slack = watching(tmp_path)
    ask(svc, slack, f"qualityhub validate <{MR}> storefront web")
    text = slack.replies[-1]["text"]
    assert "about 2 min" not in text
    assert "This usually takes 2–5 min; big MRs or several tickets can take up to 15 min." in text
    assert "Matched automated tests run right after." in text


def test_slack_replies_and_updates_ask_for_no_link_previews():
    from unittest.mock import patch
    from ondemand.slack_api import SlackClient
    client = SlackClient("xoxb-test")
    with patch.object(client, "_api", return_value={"ts": "1.2"}) as api:
        client.reply("C1", "1.1", "t <https://x|y>")
        client.update_message("C1", "1.2", "t", [])
        client.post_message("C1", "t", [])
    for call in api.call_args_list:
        assert call.args[1]["unfurl_links"] is False and call.args[1]["unfurl_media"] is False


def _validate_reply(total, by_test, not_run=("1", "2")):
    from types import SimpleNamespace
    from ondemand.catalog import canary_suite
    from ondemand.slack_ui import format_result
    req = Store(":memory:").create("U_ANA", "C1", "card.ts", None, canary_suite(), tests=("a",),
                                   plan_job_id=700, plan_ticket="K", plan_scenarios=3, not_run=not_run)
    result = SimpleNamespace(status="passed", total=total, passed=total, failed=0, skipped=0, categories={},
                             reason=None, failures=[], duration_seconds=0, report_url=None, job_url=None,
                             by_test=by_test)
    return format_result(req, result)


def test_unread_per_test_counts_are_not_called_automated_tests():
    assert "(of 4 results) · 2 not run" in _validate_reply(4, by_test=False)


def test_a_run_with_no_finished_test_still_says_what_did_not_run():
    assert "No automated test finished · 2 not run" in _validate_reply(0, by_test=False)


def test_a_scenario_that_is_not_a_mapping_is_ignored(tmp_path):
    plan = json.loads(json.dumps(PLAN_TITLES))
    plan["plan"]["scenarios"][0]["test"] = "tests/test_group_creation_reduced_view_live.py"
    plan["plan"]["scenarios"].append("oops")
    svc, gitlab, slack = finished(tmp_path, plan)
    req = svc.store.by_form(svc.channel, "reply.ts")
    assert req.plan_scenarios == 2 and len(req.not_run) == 1 and req.not_run[0].startswith("Old company creates a new WABA")


def test_a_selected_test_that_recorded_nothing_still_counts(tmp_path):
    from ondemand.catalog import canary_suite
    from test_live_page import NEW, OLD, LiveGitLab, live_service
    import io, zipfile
    files = ("tests/test_login_live.py", "tests/test_send_sms_live.py", "tests/test_send_whatsapp_live.py")
    rid = NEW["run_id"]
    results = [{"scenario_name": "a", "passed": True, "test_file": files[0]},
               {"scenario_name": "c", "passed": False, "test_file": files[1]}]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("history/index.json", json.dumps([OLD, NEW]))
        zf.writestr(f"history/{rid}/results.json", json.dumps(results))
        zf.writestr(f"history/{rid}/report/index.html", "<html></html>")
    gitlab = LiveGitLab(index=[OLD, NEW], job_status="success", scripted=["success"])
    gitlab.archive = buf.getvalue()
    svc, gitlab, slack = live_service(tmp_path, gitlab)
    svc.store.create("U_ANA", "C1", "card.ts", None, canary_suite(), thread_ts="101.1", tests=files, plan_job_id=700,
                     plan_ticket="K", plan_scenarios=3)
    svc.dispatch()
    svc.poll()
    assert "*1 passed · 2 failed · 0 skipped* (of 3 automated tests)" in slack.replies[-1]["text"]
