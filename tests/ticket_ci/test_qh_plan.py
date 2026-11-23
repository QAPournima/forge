"""QualityHub validate: MR links and/or ticket keys in, a plan-only JSON out (nothing runs, nothing is posted)."""

import json

from ticket_ci import qh_plan

MR1 = "https://ci.example.com/example/group/service/-/merge_requests/2866"
MR2 = "https://ci.example.com/example/group/service/-/merge_requests/2883/diffs"


class FakeGitlab:
    def __init__(self):
        self.mrs = {
            ("example/group/service", 2866): {"project": "example/group/service", "iid": 2866,
                                                    "title": "NUM-6615 multi WABA templates", "state": "merged"},
            ("example/group/service", 2883): {"project": "example/group/service", "iid": 2883,
                                                    "title": "NUM-7619 send with WABA", "state": "merged"},
        }

    def get_mr(self, project, iid):
        return dict(self.mrs[(project, iid)], description="desc")

    def find_mrs(self, key):
        return [dict(m, description="desc") for m in self.mrs.values() if key in m["title"]]

    def mr_changes(self, project, iid):
        return {"files": [f"f{iid}.ts"], "diff": f"diff {iid}", "hash": f"h{iid}", "truncated": False}

    def mr_commits(self, project, iid):
        return []

    def mr_notes(self, project, iid):
        return []


class FakeJira:
    def get_issue(self, key):
        return {"key": key, "fields": {"summary": f"{key} summary", "description": f"{key} text",
                                       "issuetype": {"name": "Story"}, "labels": []}}


def test_parse_finds_mr_links_keys_and_test_data():
    refs = qh_plan.parse(f"qualityhub validate {MR1} {MR2} MES-12 data: line 49459, company 220239")
    assert refs.mrs == [("example/group/service", 2866), ("example/group/service", 2883)]
    assert refs.keys == ["MES-12"]
    assert refs.test_data == "line 49459, company 220239"


def test_parse_ignores_repeats_and_has_no_data_by_default():
    refs = qh_plan.parse(f"{MR1} {MR1} MES-12 MES-12")
    assert len(refs.mrs) == 1 and refs.keys == ["MES-12"] and refs.test_data == ""


def test_inputs_from_mr_links_use_the_keys_in_their_titles():
    ticket, mrs, changes = qh_plan.collect(qh_plan.parse(f"{MR1} {MR2}"), FakeGitlab(), FakeJira())
    assert ticket["key"] == "NUM-6615+NUM-7619"
    assert "NUM-6615 summary" in ticket["summary"] and "NUM-7619 text" in ticket["description"]
    assert [c["hash"] for c in changes] == ["h2866", "h2883"] and len(mrs) == 2


def test_inputs_from_a_key_find_its_mrs_once():
    ticket, mrs, changes = qh_plan.collect(qh_plan.parse(f"NUM-6615 {MR1}"), FakeGitlab(), FakeJira())
    assert ticket["key"] == "NUM-6615" and [c["hash"] for c in changes] == ["h2866"]


def test_given_test_data_goes_to_the_planner():
    ticket, _, _ = qh_plan.collect(qh_plan.parse(f"{MR1} data: use line 49459"), FakeGitlab(), FakeJira())
    assert ticket["comments"][-1]["body"] == "Test data from the requester: use line 49459"


def test_run_writes_the_plan_and_never_posts(tmp_path):
    seen = {}

    def make_plan(ticket, changes, catalog, testdata, env=None):
        seen["ticket"] = ticket["key"]
        return type("P", (), {"to_dict": lambda self: {"ticket": ticket["key"], "scenarios": [], "cost_usd": 0.12}, "scenarios": []})()

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=None, testdata=None)
    qh_plan.run({"QH_VALIDATE": MR1}, tmp_path, deps)
    out = json.loads((tmp_path / "plan.json").read_text())
    assert seen["ticket"] == "NUM-6615" and out["plan"]["cost_usd"] == 0.12
    assert out["mrs"] == [{"project": "example/group/service", "iid": 2866, "title": "NUM-6615 multi WABA templates",
                           "url": "https://ci.example.com/example/group/service/-/merge_requests/2866"}]


class FakeCatalog:
    def by_id(self, id):
        return type("S", (), {"test": f"tests/test_{id}_live.py"})()


def test_plan_lists_the_test_files_of_matched_scenarios(tmp_path):
    def make_plan(ticket, changes, catalog, testdata, env=None):
        rows = [{"category": "fix", "title": "a", "catalog_id": "group_creation_reduced_view"},
                {"category": "regression", "title": "b", "catalog_id": "group_creation_reduced_view"},
                {"category": "edge", "title": "c", "catalog_id": None},
                {"category": "smoke", "title": "d", "catalog_id": "send_sms"}]
        return type("P", (), {"to_dict": lambda self: {"scenarios": rows, "cost_usd": 0}, "scenarios": rows})()

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=FakeCatalog(), testdata=None)
    out = qh_plan.run({"QH_VALIDATE": MR1}, tmp_path, deps)
    assert out["tests"] == ["tests/test_group_creation_reduced_view_live.py"]


def test_run_with_nothing_to_read_writes_an_error(tmp_path):
    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=None, catalog=None, testdata=None)
    qh_plan.run({"QH_VALIDATE": "hello"}, tmp_path, deps)
    assert "No MR link or ticket key" in json.loads((tmp_path / "plan.json").read_text())["error"]


def test_a_failing_read_writes_its_cause(tmp_path):
    class DownJira(FakeJira):
        def get_issue(self, key):
            raise RuntimeError("Jira GET issue -> 503")

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=DownJira(), make_plan=None, catalog=None, testdata=None)
    qh_plan.run({"QH_VALIDATE": f"{MR1} NUM-6615"}, tmp_path, deps)
    assert json.loads((tmp_path / "plan.json").read_text())["error"] == "Planning failed: Jira GET issue -> 503"


def test_test_data_works_with_a_structured_jira_description():
    class AdfJira(FakeJira):
        def get_issue(self, key):
            issue = super().get_issue(key)
            issue["fields"]["description"] = {"type": "doc", "content": []}
            return issue

    ticket, _, _ = qh_plan.collect(qh_plan.parse(f"{MR1} data: line 49459"), FakeGitlab(), AdfJira())
    assert ticket["comments"][-1]["body"] == "Test data from the requester: line 49459"


def test_a_key_repeated_in_titles_is_read_once():
    class CountingJira(FakeJira):
        reads = []

        def get_issue(self, key):
            self.reads.append(key)
            return super().get_issue(key)

    gl = FakeGitlab()
    gl.mrs[("example/group/service", 2866)]["title"] = "NUM-6615 part 1 (NUM-6615)"
    jira = CountingJira()
    ticket, _, _ = qh_plan.collect(qh_plan.parse(MR1), gl, jira)
    assert jira.reads == ["NUM-6615"] and ticket["key"] == "NUM-6615"


def test_a_key_from_any_project_is_read_when_no_allow_list_is_set(tmp_path):
    class CountingJira(FakeJira):
        reads = []

        def get_issue(self, key):
            self.reads.append(key)
            return super().get_issue(key)

    jira = CountingJira()
    ticket, _, _ = qh_plan.collect(qh_plan.parse("ABC-1"), FakeGitlab(), jira)
    assert jira.reads == ["ABC-1"] and ticket["key"] == "ABC-1"


def test_allow_list_refuses_keys_from_other_projects(tmp_path):
    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=None, catalog=None, testdata=None)
    qh_plan.run({"QH_VALIDATE": "ABC-1", "QH_JIRA_PROJECTS": "MES"}, tmp_path, deps)
    assert "Only MES tickets can be planned, not ABC-1." in json.loads((tmp_path / "plan.json").read_text())["error"]


def test_keys_from_other_projects_in_mr_titles_are_skipped_with_an_allow_list():
    gl = FakeGitlab()
    gl.mrs[("example/group/service", 2866)]["title"] = "NUM-6615 with SEC-9"
    ticket, _, _ = qh_plan.collect(qh_plan.parse(MR1), gl, FakeJira(), ("NUM",))
    assert ticket["key"] == "NUM-6615"


def test_keys_in_mr_titles_are_read_when_no_allow_list_is_set():
    gl = FakeGitlab()
    gl.mrs[("example/group/service", 2866)]["title"] = "NUM-6615 with SEC-9"
    ticket, _, _ = qh_plan.collect(qh_plan.parse(MR1), gl, FakeJira())
    assert ticket["key"] == "NUM-6615+SEC-9"


def test_a_title_key_jira_cannot_read_is_skipped():
    class NoSha256Jira(FakeJira):
        def get_issue(self, key):
            if key == "SHA-256":
                raise RuntimeError("Jira GET issue -> 404")
            return super().get_issue(key)

    gl = FakeGitlab()
    gl.mrs[("example/group/service", 2866)]["title"] = "Bump SHA-256 lib for MES-1"
    ticket, _, _ = qh_plan.collect(qh_plan.parse(MR1), gl, NoSha256Jira())
    assert ticket["key"] == "MES-1"


def test_a_typed_key_jira_cannot_read_still_fails_the_plan(tmp_path):
    class NoMes1Jira(FakeJira):
        def get_issue(self, key):
            if key == "MES-1":
                raise RuntimeError("Jira GET issue -> 404")
            return super().get_issue(key)

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=NoMes1Jira(), make_plan=None, catalog=None, testdata=None)
    qh_plan.run({"QH_VALIDATE": "MES-1"}, tmp_path, deps)
    assert json.loads((tmp_path / "plan.json").read_text())["error"].startswith("Planning failed")


def test_an_mr_in_any_gitlab_project_is_planned():
    gl = FakeGitlab()
    gl.mrs[("example/team-repo", 5)] = {"project": "example/team-repo", "iid": 5, "title": "Fix it", "state": "opened"}
    ticket, mrs, changes = qh_plan.collect(qh_plan.parse("https://ci.example.com/example/team-repo/-/merge_requests/5"), gl, FakeJira())
    assert [m["project"] for m in mrs] == ["example/team-repo"] and changes[0]["repo"] == "example/team-repo"


def test_plan_without_catalog_ids_lists_no_tests(tmp_path):
    def make_plan(ticket, changes, catalog, testdata, env=None):
        rows = [{"category": "edge", "title": "c", "catalog_id": None}]
        return type("P", (), {"to_dict": lambda self: {"scenarios": rows, "cost_usd": 0}, "scenarios": rows})()

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=FakeCatalog(), testdata=None)
    out = qh_plan.run({"QH_VALIDATE": MR1}, tmp_path, deps)
    assert out["tests"] == []


def test_an_unknown_catalog_id_fails_the_plan_cleanly(tmp_path):
    class MissingCatalog:
        def by_id(self, id):
            raise KeyError(id)

    def make_plan(ticket, changes, catalog, testdata, env=None):
        rows = [{"category": "smoke", "title": "d", "catalog_id": "not_in_catalog"}]
        return type("P", (), {"to_dict": lambda self: {"scenarios": rows, "cost_usd": 0}, "scenarios": rows})()

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=MissingCatalog(), testdata=None)
    out = qh_plan.run({"QH_VALIDATE": MR1}, tmp_path, deps)
    written = json.loads((tmp_path / "plan.json").read_text())
    assert out == written
    assert written["error"].startswith("Planning failed") and "tests" not in written


def test_each_matched_scenario_names_its_test_file(tmp_path):
    def make_plan(ticket, changes, catalog, testdata, env=None):
        rows = [{"category": "regression", "title": "a", "catalog_id": "send_sms"},
                {"category": "edge", "title": "c", "catalog_id": None}]
        return type("P", (), {"to_dict": lambda self: {"scenarios": rows}, "scenarios": rows})()

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=FakeCatalog(), testdata=None)
    out = qh_plan.run({"QH_VALIDATE": MR1}, tmp_path, deps)
    assert out["plan"]["scenarios"][0]["test"] == "tests/test_send_sms_live.py"
    assert "test" not in out["plan"]["scenarios"][1]


def test_run_writes_context_json_for_the_generator(tmp_path):
    def make_plan(ticket, changes, catalog, testdata, env=None):
        return type("P", (), {"to_dict": lambda self: {"scenarios": [], "cost_usd": 0.5}, "scenarios": [], "cost_usd": 0.5})()

    class BigGitlab(FakeGitlab):
        def mr_changes(self, project, iid):
            return {"files": ["a"], "diff": "d" * 20000, "hash": "h", "truncated": False}

    class BigJira(FakeJira):
        def get_issue(self, key):
            issue = super().get_issue(key)
            issue["fields"]["description"] = "t" * 9000
            return issue

    deps = qh_plan.Deps(gitlab=BigGitlab(), jira=BigJira(), make_plan=make_plan, catalog=FakeCatalog(), testdata=None)
    result = qh_plan.run({"QH_VALIDATE": MR1}, tmp_path, deps)
    ctx = json.loads((tmp_path / "context.json").read_text())
    assert ctx["ticket"]["key"] == result["ticket"] and ctx["ticket"]["summary"] and len(ctx["ticket"]["description"]) == 8000
    mr = result["mrs"][0]
    assert ctx["changes"] == [{"repo": mr["project"], "mr": mr["iid"], "diff": "d" * 12000}]


def test_a_failing_context_write_keeps_the_plan(tmp_path, monkeypatch):
    def make_plan(ticket, changes, catalog, testdata, env=None):
        return type("P", (), {"to_dict": lambda self: {"scenarios": []}, "scenarios": [], "cost_usd": 0.0})()

    monkeypatch.setattr(qh_plan, "_write_context", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=FakeCatalog(), testdata=None)
    result = qh_plan.run({"QH_VALIDATE": MR1, "QA_VALIDATE_CAP_USD": "not-a-number"}, tmp_path, deps)
    assert "error" not in result and result["plan"] == {"scenarios": []}


def test_a_scenario_with_a_limit_is_never_given_a_test(tmp_path):
    rows = [{"category": "fix", "title": "a", "catalog_id": "send_sms", "limit": {"kind": "app", "reason": "r"}},
            {"category": "edge", "title": "b", "catalog_id": "send_sms"}]

    def make_plan(ticket, changes, catalog, testdata, env=None):
        return type("P", (), {"to_dict": lambda self: {"scenarios": rows, "cost_usd": 0}, "scenarios": rows})()

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=FakeCatalog(), testdata=None)
    out = qh_plan.run({"QH_VALIDATE": MR1}, tmp_path, deps)
    assert "test" not in out["plan"]["scenarios"][0] and out["plan"]["scenarios"][1]["test"] == "tests/test_send_sms_live.py"


def test_new_plan_fields_pass_through_and_spend_is_recorded(tmp_path):
    d = {"scenarios": [], "cost_usd": 0.42, "qa_thinking": {"intent": "i"}, "hypothesis": "h", "setup": [{"id": "SETUP-1"}]}

    def make_plan(ticket, changes, catalog, testdata, env=None):
        return type("P", (), {"to_dict": lambda self: d, "scenarios": [], "cost_usd": 0.42})()

    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=FakeCatalog(), testdata=None)
    out = qh_plan.run({"QH_VALIDATE": MR1}, tmp_path, deps)
    assert out["plan"]["hypothesis"] == "h" and out["plan"]["setup"] == [{"id": "SETUP-1"}]
    cost = json.loads((tmp_path / "cost.json").read_text())
    assert cost["entries"][0]["stage"] == "plan" and cost["entries"][0]["usd"] == 0.42 and cost["entries"][0]["model"]


# ---- Qodo: planning obeys the shared validation budget

def _planned_cap(tmp_path, env, spent=0.0):
    seen = {}

    def make_plan(ticket, changes, catalog, testdata, env=None):
        seen["cap"] = float(env["QA_RUN_COST_CAP_USD"])
        return type("P", (), {"to_dict": lambda self: {"scenarios": [], "cost_usd": 0}, "scenarios": []})()

    if spent:
        (tmp_path / "cost.json").write_text(json.dumps({"entries": [{"stage": "plan", "model": "m", "usd": spent}]}))
    deps = qh_plan.Deps(gitlab=FakeGitlab(), jira=FakeJira(), make_plan=make_plan, catalog=None, testdata=None)
    qh_plan.run({"QH_VALIDATE": MR1, **env}, tmp_path, deps)
    return seen["cap"]


def test_the_planner_gets_the_plan_stage_cap_by_default(tmp_path):
    assert _planned_cap(tmp_path, {}) == 3.0


def test_a_small_validation_cap_limits_the_planner(tmp_path):
    assert _planned_cap(tmp_path, {"QA_VALIDATE_CAP_USD": "0.5"}) == 0.5


def test_the_env_var_still_overrides_the_plan_stage_cap_but_never_the_run_cap(tmp_path):
    assert _planned_cap(tmp_path, {"QA_RUN_COST_CAP_USD": "1"}) == 1.0
    assert _planned_cap(tmp_path / "b", {"QA_RUN_COST_CAP_USD": "20", "QA_VALIDATE_CAP_USD": "2"}) == 2.0


def test_what_is_already_spent_in_cost_json_is_taken_off(tmp_path):
    assert _planned_cap(tmp_path, {"QA_VALIDATE_CAP_USD": "4"}, spent=3.5) == 0.5
