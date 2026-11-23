from unittest.mock import MagicMock

import pytest

from ticket_ci import gitlab as gl
from ticket_ci.gitlab import GitlabClient, GitlabError


def resp(body, status=200):
    r = MagicMock()
    r.status_code = status
    r.ok = 200 <= status < 300
    r.text = "x"
    r.json.return_value = body
    return r


def client(*responses, routes=None):
    s = MagicMock()
    s.headers = {}
    if routes is not None:
        def req(method, url, **kw):
            for frag, body in routes.items():
                if frag in url:
                    return resp(body)
            return resp(None, 404)
        s.request.side_effect = req
    else:
        s.request.side_effect = list(responses)
    return GitlabClient("https://gl.example/api/v4", "tok", session=s), s


def test_token_header():
    c, s = client()
    assert s.headers["PRIVATE-TOKEN"] == "tok"


def test_error_on_non_2xx():
    c, _ = client(resp({"message": "no"}, 401))
    with pytest.raises(GitlabError):
        c.get_mr("a/b", 1)


def test_watched_projects_placeholder_list():
    assert "example/group/app" in gl.WATCHED_PROJECTS
    assert "example/group/service" in gl.WATCHED_PROJECTS
    assert "example/group/internal" in gl.WATCHED_PROJECTS
    assert "example/group/extension" in gl.WATCHED_PROJECTS
    assert gl.OVERVIEW_PROJECT in gl.WATCHED_PROJECTS


def test_find_mrs_whole_word_across_projects():
    mrs = {"hydra": [{"iid": 1, "title": "fix MES-12 bug", "source_branch": "x"},
                     {"iid": 2, "title": "other MES-123", "source_branch": "y"}],
           "messaging": [{"iid": 3, "title": "t", "source_branch": "fix/MES-12/z"}]}
    c, _ = client(routes={"hydra/merge_requests?": mrs["hydra"], "messaging/merge_requests?": mrs["messaging"]})
    out = c.find_mrs("MES-12", ["example/group/app", "example/group/service"])
    assert [(m["project"], m["iid"]) for m in out] == [("example/group/app", 1), ("example/group/service", 3)]


def test_get_mr_summary_and_is_merged():
    c, _ = client(resp({"iid": 4, "state": "merged", "sha": "s", "merge_commit_sha": "m", "web_url": "u",
                        "source_branch": "b", "author": {"id": 9, "username": "u"}}))
    mr = c.get_mr("a/b", 4)
    assert mr["project"] == "a/b" and mr["merge_commit_sha"] == "m"
    assert gl.is_merged(mr) and not gl.is_merged({"state": "opened"})


DIFF_A = "@@ -1,3 +1,4 @@\n line\n+new\n"
DIFF_A_SHIFTED = "@@ -10,3 +12,4 @@\n line\n+new\n"


def test_diff_hash_ignores_line_numbers_and_order():
    a = [{"new_path": "a.py", "diff": DIFF_A}, {"new_path": "b.py", "diff": "+x\n"}]
    b = [{"new_path": "b.py", "diff": "+x\n"}, {"new_path": "a.py", "diff": DIFF_A_SHIFTED}]
    assert gl.diff_hash(a) == gl.diff_hash(b)


def test_diff_hash_changes_with_content_and_path():
    base = [{"new_path": "a.py", "diff": DIFF_A}]
    assert gl.diff_hash(base) != gl.diff_hash([{"new_path": "a.py", "diff": DIFF_A.replace("new", "newer")}])
    assert gl.diff_hash(base) != gl.diff_hash([{"new_path": "c.py", "diff": DIFF_A}])
    assert len(gl.diff_hash(base)) == 64


def test_mr_changes():
    c, _ = client(resp([{"new_path": "a.py", "diff": "+x"}, {"new_path": "b.py", "diff": "+y"}]))
    ch = c.mr_changes("a/b", 4)
    assert ch["files"] == ["a.py", "b.py"] and "+x" in ch["diff"] and len(ch["hash"]) == 64


def test_mr_author_email_public_and_none():
    c, _ = client(resp({"public_email": "a@x.io", "commit_email": ""}),
                  resp({"public_email": "", "commit_email": None}))
    assert c.mr_author_email({"author": {"id": 9}}) == "a@x.io"
    assert c.mr_author_email({"author": {"id": 9}}) is None
    assert c.mr_author_email({}) is None


def test_preview_url_trusted_and_untrusted():
    notes = [{"body": "Airbot Preview https://evil.example/x"},
             {"body": "Airbot Preview https://pr-1--preview.example.com/."}]
    c, _ = client(resp(notes), resp(notes))
    allowed = [r"^[a-z0-9-]+--preview\.example\.com$"]
    assert c.preview_url("a/b", 1, "Airbot Preview", allowed) == ("https://pr-1--preview.example.com/", True)
    only_bad = [notes[0]]
    c2, _ = client(resp(only_bad))
    assert c2.preview_url("a/b", 1, "Airbot Preview", allowed) == ("https://evil.example/x", False)


@pytest.mark.parametrize("host,ok", [("https://u:p@pr--preview.example.com", False),
                                     ("http://pr--preview.example.com", False),
                                     ("https://pr--preview.example.com", True)])
def test_host_trusted(host, ok):
    assert gl.host_trusted(host, [r"^[a-z0-9-]+--preview\.example\.com$"]) is ok


def test_staging_deploy_status():
    c, _ = client(routes={"pipelines?sha=": [{"id": 5}], "pipelines/5/bridges": [], "pipelines/5/jobs": [{"name": "deploy", "status": "success"}]})
    assert c.staging_deploy_status("a/b", "sha", "deploy") == "success"
    c, _ = client(routes={"pipelines?sha=": [{"id": 5}], "pipelines/5/bridges": [], "pipelines/5/jobs": [{"name": "deploy", "status": "manual"}]})
    assert c.staging_deploy_status("a/b", "sha", "deploy") == "missing"
    c, _ = client(routes={"pipelines?sha=": [{"id": 5}], "pipelines/5/bridges": [], "pipelines/5/jobs": [{"name": "deploy", "status": "failed"}]})
    assert c.staging_deploy_status("a/b", "sha", "deploy") == "failed"
    c, _ = client(routes={"pipelines?sha=": []})
    assert c.staging_deploy_status("a/b", "sha", "deploy") == "missing"


def test_all_merged_and_deployed():
    mrs = [{"project": "p1", "iid": 1, "state": "merged", "merge_commit_sha": "m1"},
           {"project": "p2", "iid": 2, "state": "merged", "merge_commit_sha": "m2"}]
    jobs = {"p1": "deploy1", "p2": "deploy2"}
    status = {"p1": "success", "p2": "success"}
    ok, reasons = gl.all_merged_and_deployed(mrs, lambda p, sha, job: status[p], jobs)
    assert ok and reasons == []
    status["p2"] = "running"
    ok, reasons = gl.all_merged_and_deployed(mrs, lambda p, sha, job: status[p], jobs)
    assert not ok and "p2" in reasons[0]


def test_all_merged_and_deployed_open_and_empty():
    ok, reasons = gl.all_merged_and_deployed([{"project": "p", "iid": 1, "state": "opened"}], lambda *a: "success", {})
    assert not ok and "not merged" in reasons[0]
    ok, reasons = gl.all_merged_and_deployed([], lambda *a: "success", {})
    assert not ok and "no merge request" in reasons[0]


def test_deploy_job_unknown_is_not_deployed():
    mr = {"project": "p", "iid": 1, "state": "merged", "merge_commit_sha": "m"}
    for jobs in ({}, {"p": None}):
        ok, reasons = gl.all_merged_and_deployed([mr], lambda *a: "success", jobs)
        assert not ok and "deploy job unknown" in reasons[0]


def test_default_deploy_jobs_cover_watched_projects():
    assert set(gl.DEFAULT_DEPLOY_JOBS) == set(gl.WATCHED_PROJECTS)
    assert gl.DEFAULT_DEPLOY_JOBS["example/group/service"] == "deploy-staging: [us-west-2, pdx]"
    assert gl.DEFAULT_DEPLOY_JOBS["example/group/internal"] == "deploy-infra-staging-domains"
    assert gl.DEFAULT_DEPLOY_JOBS["example/group/extension"] == "deploy-staging"
    assert gl.DEFAULT_DEPLOY_JOBS[gl.OVERVIEW_PROJECT] is None
    mr = {"project": gl.OVERVIEW_PROJECT, "iid": 1, "state": "merged", "merge_commit_sha": "m"}
    ok, reasons = gl.all_merged_and_deployed([mr], lambda *a: "success")
    assert not ok and "deploy job unknown" in reasons[0]


@pytest.mark.parametrize("project,job", [("example/group/internal", "deploy-infra-staging-domains"),
                                         ("example/group/extension", "deploy-staging")])
def test_default_jobs_for_internal_api_and_messaging_extension_are_known(project, job):
    mr = {"project": project, "iid": 1, "state": "merged", "merge_commit_sha": "m"}
    seen = []
    ok, reasons = gl.all_merged_and_deployed([mr], lambda p, sha, j: seen.append(j) or "success")
    assert ok and reasons == [] and seen == [job]


def paged_client(handler):
    """handler(url) -> body; records requested urls."""
    s = MagicMock()
    s.headers = {}
    urls = []

    def req(method, url, **kw):
        urls.append(url)
        return resp(handler(url))
    s.request.side_effect = req
    return GitlabClient("https://gl.example/api/v4", "tok", session=s), urls


def _page(url):
    return int(url.split("&page=")[1].split("&")[0])


def test_mr_changes_paginates_until_short_page():
    def h(url):
        n = {1: 100, 2: 100, 3: 5}.get(_page(url), 0)
        return [{"new_path": f"f{_page(url)}_{i}.py", "diff": "+x"} for i in range(n)]
    c, urls = paged_client(h)
    ch = c.mr_changes("a/b", 4)
    assert len(ch["files"]) == 205 and ch["truncated"] is False
    assert all("/merge_requests/4/diffs?per_page=100&page=" in u for u in urls) and len(urls) == 3


def test_mr_changes_marks_truncated_at_hard_limit(monkeypatch):
    monkeypatch.setattr(gl, "MAX_DIFF_FILES", 150)
    c, _ = paged_client(lambda url: [{"new_path": f"{_page(url)}_{i}", "diff": ""} for i in range(100)])
    ch = c.mr_changes("a/b", 4)
    assert ch["truncated"] is True and len(ch["files"]) == 150


def test_find_mrs_paginates():
    def h(url):
        if _page(url) == 1:
            return [{"iid": i, "title": "noise", "source_branch": "x"} for i in range(100)]
        return [{"iid": 500, "title": "MES-12 fix", "source_branch": "y"}]
    c, urls = paged_client(h)
    out = c.find_mrs("MES-12", ["a/b"])
    assert [m["iid"] for m in out] == [500] and len(urls) == 2


def test_staging_deploy_status_paginates_pipelines_and_jobs():
    def h(url):
        if "pipelines?sha=" in url:
            return [{"id": i} for i in range(100)] if _page(url) == 1 else [{"id": 999}]
        if "/pipelines/999/jobs" in url:
            return [{"name": "deploy", "status": "success"}]
        if "/jobs" in url:
            return [{"name": "other", "status": "success"} for _ in range(3)]
        return []
    c, _ = paged_client(h)
    assert c.staging_deploy_status("a/b", "sha", "deploy") == "success"


def test_staging_deploy_status_follows_downstream_bridge():
    def h(url):
        if "pipelines?sha=" in url:
            return [{"id": 1}]
        if "projects/a%2Fb/pipelines/1/jobs" in url:
            return [{"name": "trigger", "status": "success"}]
        if "pipelines/1/bridges" in url:
            return [{"downstream_pipeline": {"id": 77, "project_id": 12}}]
        if "projects/12/pipelines/77/jobs" in url:
            return [{"name": "deploy", "status": "success"}]
        return []
    c, _ = paged_client(h)
    assert c.staging_deploy_status("a/b", "sha", "deploy") == "success"


@pytest.mark.parametrize("tail", [")", "]", "!", "?", ";", ":", ",", "."])
def test_preview_url_strips_trailing_punctuation_before_host_check(tail):
    notes = [{"body": f"Airbot Preview (https://pr-1--preview.example.com{tail}"}]
    c, _ = client(resp(notes))
    allowed = [r"^[a-z0-9-]+--preview\.example\.com$"]
    assert c.preview_url("a/b", 1, "Airbot Preview", allowed) == ("https://pr-1--preview.example.com", True)


def test_preview_url_reads_every_page_of_notes():
    # a busy MR: the preview comment is past the first 100 notes
    page1 = [{"body": f"review note {i}"} for i in range(100)]
    page2 = [{"body": "Airbot Preview https://pr-7--preview.example.com/"}]
    c, s = client(resp(page1), resp(page2))
    allowed = [r"^[a-z0-9-]+--preview\.example\.com$"]
    assert c.preview_url("a/b", 7, "Airbot Preview", allowed) == ("https://pr-7--preview.example.com/", True)


def test_from_env_token_fallback_order():
    env = {"GITLAB_READ_TOKEN": "a", "PROJECT_READ_TOKEN": "b", "GITLAB_TOKEN": "c"}
    assert gl.from_env(env).session.headers["PRIVATE-TOKEN"] == "a"
    assert gl.from_env({"PROJECT_READ_TOKEN": "b", "GITLAB_TOKEN": "c"}).session.headers["PRIVATE-TOKEN"] == "b"
    assert gl.from_env({"GITLAB_TOKEN": "c"}).session.headers["PRIVATE-TOKEN"] == "c"
    assert gl.from_env({"GITLAB_READ_TOKEN": "  ", "GITLAB_TOKEN": "c"}).session.headers["PRIVATE-TOKEN"] == "c"


def test_from_env_no_token_raises_without_values():
    with pytest.raises(GitlabError) as e:
        gl.from_env({})
    assert "GITLAB_READ_TOKEN" in str(e.value)


def test_summary_keeps_updated_at():
    s = GitlabClient._summary("a/b", {"iid": 1, "updated_at": "2026-10-21T10:00:00Z"})
    assert s["updated_at"] == "2026-10-21T10:00:00Z"


def _nested(depth, job_status="success"):
    """Pipeline 1 -> bridge -> pipeline 2 -> ... ; the deploy job sits in the pipeline `depth` levels down."""
    def h(url):
        if "pipelines?sha=" in url:
            return [{"id": 1}]
        for n in range(1, depth + 2):
            if f"pipelines/{n}/bridges" in url:
                return [{"downstream_pipeline": {"id": n + 1, "project_id": 12}}] if n <= depth else []
            if f"pipelines/{n}/jobs" in url:
                return [{"name": "deploy", "status": job_status}] if n == depth + 1 else [{"name": "trigger", "status": "success"}]
        return []
    return paged_client(h)[0]


def test_staging_deploy_status_follows_grandchild_pipeline():
    assert _nested(2).staging_deploy_status("a/b", "sha", "deploy") == "success"


def test_staging_deploy_status_depth_cap_is_three_levels():
    assert _nested(3).staging_deploy_status("a/b", "sha", "deploy") == "success"
    assert _nested(4).staging_deploy_status("a/b", "sha", "deploy") == "missing"


def test_staging_deploy_status_does_not_revisit_a_pipeline():
    def h(url):
        if "pipelines?sha=" in url:
            return [{"id": 1}]
        if "pipelines/1/bridges" in url:
            return [{"downstream_pipeline": {"id": 2, "project_id": 12}}]
        if "pipelines/2/bridges" in url:
            return [{"downstream_pipeline": {"id": 2, "project_id": 12}}]  # points at itself
        if "pipelines/2/jobs" in url:
            return [{"name": "deploy", "status": "running"}]
        return []
    c, urls = paged_client(h)
    assert c.staging_deploy_status("a/b", "sha", "deploy") == "running"
    assert sum("pipelines/2/jobs" in u for u in urls) == 1


def test_find_mrs_summary_carries_the_description():
    c, _ = client(routes={"merge_requests?": [{"iid": 1, "title": "MES-12", "source_branch": "x", "description": "Why: use code"}]})
    assert c.find_mrs("MES-12", ["a/b"])[0]["description"] == "Why: use code"


def test_mr_commits_title_and_message_capped_at_50():
    body = [{"title": f"t{i}", "message": f"t{i}\n\nbody {i}"} for i in range(60)]
    c, s = client(resp(body))
    out = c.mr_commits("a/b", 4)
    assert len(out) == 50 and out[0] == {"title": "t0", "message": "t0\n\nbody 0"}
    assert "merge_requests/4/commits" in s.request.call_args.args[1]


def test_mr_notes_skips_system_and_bot_notes_and_cuts_long_bodies():
    notes = [
        {"system": True, "body": "added 1 commit", "author": {"username": "dev1", "name": "Dev"}, "created_at": "2026-10-21T08:00:00Z"},
        {"system": False, "body": "qodo finding", "author": {"username": "qodo-merge-pro", "name": "Qodo"}, "created_at": "2026-10-21T08:30:00Z"},
        {"system": False, "body": "token note", "author": {"username": "project_12_bot_abc", "name": "token", "bot": True}, "created_at": "2026-10-21T08:40:00Z"},
        {"system": False, "body": "Please return code, not key. " + "x" * 3000, "author": {"username": "dev1", "name": "Dev One"},
         "created_at": "2026-10-21T09:00:00Z"},
    ]
    c, s = client(resp(notes))
    out = c.mr_notes("a/b", 4)
    assert [n["author"] for n in out] == ["Dev One"]
    assert out[0]["created_at"] == "2026-10-21T09:00:00Z" and len(out[0]["body"]) == 1500 and out[0]["body"].startswith("Please return code")
    assert "merge_requests/4/notes" in s.request.call_args.args[1] and "sort=desc" in s.request.call_args.args[1]


def test_mr_notes_reads_newest_first_so_system_notes_cannot_hide_a_late_human_note():
    human = {"system": False, "body": "final: use code", "author": {"username": "dev1", "name": "Dev One"},
             "created_at": "2026-10-20T09:00:00Z"}
    newer_system = [{"system": True, "body": f"added commit {i}", "author": {"username": "dev1"},
                     "created_at": f"2026-10-21T{i % 24:02d}:00:00Z"} for i in range(120)]
    newest_first = newer_system + [human]

    def h(url):
        p = _page(url)
        return newest_first[(p - 1) * 100:p * 100]
    c, urls = paged_client(h)
    out = c.mr_notes("a/b", 4)
    assert [n["body"] for n in out] == ["final: use code"]
    assert "sort=desc" in urls[0] and len(urls) == 2


def test_mr_notes_keeps_the_newest_50_in_oldest_first_order():
    newest_first = [{"system": False, "body": f"n{i}", "author": {"username": "dev1", "name": "Dev"},
                     "created_at": f"2026-10-{21 - i // 24:02d}T{23 - i % 24:02d}:00:00Z"} for i in range(70)]
    c, _ = paged_client(lambda url: newest_first[(_page(url) - 1) * 100:_page(url) * 100])
    out = c.mr_notes("a/b", 4)
    assert len(out) == 50 and out[-1]["body"] == "n0" and out[0]["body"] == "n49"


def _flaky_client(*outcomes):
    import requests
    s = MagicMock()
    s.headers = {}
    s.request.side_effect = list(outcomes)
    sleeps = []
    return GitlabClient("https://gl.example/api/v4", "tok", session=s, sleep=sleeps.append), s, sleeps


def test_get_retries_a_read_timeout_then_succeeds():
    import requests
    c, s, sleeps = _flaky_client(requests.ReadTimeout("slow"), resp({"iid": 1, "web_url": "u"}))
    c._get("projects/x")
    assert s.request.call_count == 2 and len(sleeps) == 1


@pytest.mark.parametrize("code", [502, 503, 504])
def test_get_retries_gateway_errors(code):
    c, s, _ = _flaky_client(resp(None, code), resp({"ok": 1}))
    assert c._get("p") == {"ok": 1}
    assert s.request.call_count == 2


def test_get_gives_up_after_three_attempts():
    import requests
    c, s, _ = _flaky_client(*[requests.ConnectionError("down")] * 5)
    with pytest.raises(requests.ConnectionError):
        c._get("p")
    assert s.request.call_count == 3


def test_get_does_not_retry_a_client_error():
    c, s, _ = _flaky_client(resp({"message": "no"}, 404), resp({"ok": 1}))
    with pytest.raises(GitlabError):
        c._get("p")
    assert s.request.call_count == 1
