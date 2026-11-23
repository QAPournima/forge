import json
import subprocess

import pytest

from cdo_agent import gitlab


def fake_api(routes):
    calls = []

    def api(path):
        calls.append(path)
        for prefix, value in routes.items():
            if path.startswith(prefix):
                return value
        raise AssertionError(f"unexpected GET {path}")
    api.calls = calls
    return api


P = "qualityhub%2Fshared%2Fhydra"
MR = {"iid": 7, "web_url": "https://ci.example.com/mr/7", "state": "opened", "sha": "abc",
      "merge_commit_sha": None, "title": "fix: [MES-1234] thing", "source_branch": "fix/MES-1234-x",
      "head_pipeline": {"status": "success"}}


def test_find_mr_matches_the_key_in_title_or_branch_and_reads_the_pipeline():
    api = fake_api({f"projects/{P}/merge_requests?": [{"iid": 9, "title": "other MES-12345", "source_branch": "x"},
                                                        {"iid": 7, "title": MR["title"], "source_branch": MR["source_branch"]}],
                    f"projects/{P}/merge_requests/7": MR})
    mr = gitlab.find_mr(api, "example/group/app", "MES-1234")
    assert mr == {"iid": 7, "source_branch": MR["source_branch"], "web_url": MR["web_url"], "state": "opened", "sha": "abc",
                  "merge_commit_sha": None, "pipeline": "success"}


def test_find_mr_returns_none_without_a_match():
    api = fake_api({f"projects/{P}/merge_requests?": [{"iid": 9, "title": "MES-12345", "source_branch": "x"}]})
    assert gitlab.find_mr(api, "example/group/app", "MES-1234") is None


def test_preview_url_is_trusted_only_for_allowed_hosts():
    notes = [{"body": "🤖 Airbot Preview\n- https://evil.example.com/login"},
             {"body": "🤖 Airbot Preview\n- https://fix-x--hubspot-cti.netlify.app\n- https://fix-x--preview.example.com"}]
    api = fake_api({f"projects/{P}/merge_requests/7/notes": notes})
    allowed = (r"^[a-z0-9-]+--preview\.example\.com$",)
    assert gitlab.preview_url(api, "example/group/app", 7, "Airbot Preview", allowed) == (
        "https://fix-x--preview.example.com", True)
    api2 = fake_api({f"projects/{P}/merge_requests/7/notes": notes[:1]})
    assert gitlab.preview_url(api2, "example/group/app", 7, "Airbot Preview", allowed) == (
        "https://evil.example.com/login", False)
    api3 = fake_api({f"projects/{P}/merge_requests/7/notes": []})
    assert gitlab.preview_url(api3, "example/group/app", 7, "Airbot Preview", allowed) == (None, False)


def test_staging_status_reads_the_named_job_on_the_merge_commit_pipeline():
    job = "deploy-aw-web-staging: [/storefront]"
    api = fake_api({f"projects/{P}/pipelines?sha=m1": [{"id": 5}],
                    f"projects/{P}/pipelines/5/jobs": [{"name": "deploy-aw-web-preview", "status": "success"},
                                                       {"name": job, "status": "waiting_for_resource"}]})
    assert gitlab.staging_status(api, "example/group/app", "m1", job) == "running"
    for status, expected in (("success", "success"), ("failed", "failed"), ("canceled", "missing")):
        api = fake_api({f"projects/{P}/pipelines?sha=m1": [{"id": 5}],
                        f"projects/{P}/pipelines/5/jobs": [{"name": job, "status": status}]})
        assert gitlab.staging_status(api, "example/group/app", "m1", job) == expected
    api = fake_api({f"projects/{P}/pipelines?sha=m1": []})
    assert gitlab.staging_status(api, "example/group/app", "m1", job) == "missing"


def test_only_get_paths_are_ever_requested():
    api = fake_api({f"projects/{P}/merge_requests?": []})
    gitlab.find_mr(api, "example/group/app", "MES-1")
    assert all(not c.startswith("-X") for c in api.calls)


ALLOWED = (r"^[a-z0-9-]+--preview\.example\.com$",)


@pytest.mark.parametrize("url,trusted", [
    ("https://abc-123--preview.example.com/path", True),
    ("https://evil.com\\@x--preview.example.com", False),
    ("https://user@x--preview.example.com", False),
    ("https://x--preview.example.com.evil.com", False),
])
def test_preview_url_host_trust(url, trusted):
    api = fake_api({f"projects/{P}/merge_requests/7/notes": [{"body": f"Airbot Preview\n- {url}"}]})
    got, ok = gitlab.preview_url(api, "example/group/app", 7, "Airbot Preview", ALLOWED)
    assert ok is trusted


@pytest.mark.parametrize("status,expected", [
    ("success", "success"), ("failed", "failed"), ("canceled", "missing"),
    ("manual", "missing"), ("skipped", "missing"),
    ("created", "running"), ("pending", "running"), ("running", "running"), ("scheduled", "running"),
    ("waiting_for_resource", "running"), ("preparing", "running"),
])
def test_staging_status_job_states(status, expected):
    api = fake_api({f"projects/{P}/pipelines?sha=m1": [{"id": 5}],
                    f"projects/{P}/pipelines/5/jobs": [{"name": "j", "status": status}]})
    assert gitlab.staging_status(api, "example/group/app", "m1", "j") == expected


def _run_returning(stdout="", returncode=0):
    def run(*a, **k):
        return subprocess.CompletedProcess(a, returncode, stdout, "")
    return run


def test_glab_api_non_json_raises(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _run_returning("not json"))
    with pytest.raises(gitlab.GitlabError):
        gitlab.glab_api("projects/1")


def test_glab_api_nonzero_exit_raises(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _run_returning("", 1))
    with pytest.raises(gitlab.GitlabError):
        gitlab.glab_api("projects/1")


def test_glab_api_missing_binary_raises(monkeypatch):
    def run(*a, **k):
        raise FileNotFoundError("glab")
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(gitlab.GitlabError):
        gitlab.glab_api("projects/1")


def test_glab_api_timeout_raises(monkeypatch):
    def run(*a, **k):
        raise subprocess.TimeoutExpired("glab", 60)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(gitlab.GitlabError):
        gitlab.glab_api("projects/1")


def test_glab_api_returns_parsed_json(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _run_returning(json.dumps({"a": 1})))
    assert gitlab.glab_api("projects/1") == {"a": 1}


@pytest.mark.parametrize("title,branch,found", [
    ("x", "hotfix-MES-1234", True), ("XMES-1234", "y", False), ("MES-12345", "y", False), (None, None, False),
])
def test_find_mr_key_boundaries(title, branch, found):
    api = fake_api({f"projects/{P}/merge_requests?": [{"iid": 7, "title": title, "source_branch": branch}],
                    f"projects/{P}/merge_requests/7": MR})
    assert (gitlab.find_mr(api, "example/group/app", "MES-1234") is not None) is found


@pytest.mark.parametrize("url,want", [
    ("https://ci.example.com/example/group/app/-/merge_requests/6443", ("example/group/app", 6443)),
    ("https://ci.example.com/example/group/service/-/merge_requests/12/diffs?commit_id=abc", ("example/group/service", 12)),
    ("https://ci.example.com/example/group/service/-/merge_requests/12#note_1", ("example/group/service", 12)),
])
def test_parse_mr_url(url, want):
    assert gitlab.parse_mr_url(url) == want


@pytest.mark.parametrize("url", ["", "https://evil.com/qualityhub/x/-/merge_requests/1", "http://ci.example.com/a/b/-/merge_requests/1",
                                 "https://ci.example.com/a/../b/-/merge_requests/1", "https://ci.example.com/a/b/-/issues/1",
                                 "https://ci.example.com/a/b/-/merge_requests/x"])
def test_parse_mr_url_rejects_anything_else(url):
    assert gitlab.parse_mr_url(url) is None


def test_mr_brief_reads_the_mr_and_its_diffs_with_get_only_and_cuts_long_diffs():
    mr = {**MR, "author": {"username": "dev1"}, "target_branch": "main", "description": "Fixes the group thread."}
    diffs = [{"new_path": "src/a.ts", "diff": "@@ -1 +1 @@\n-x\n+y\n", "new_file": False},
             {"new_path": "src/b.ts", "diff": "z" * 500, "new_file": True}]
    api = fake_api({f"projects/{P}/merge_requests/7/diffs": diffs, f"projects/{P}/merge_requests/7": mr})
    text = gitlab.mr_brief(api, "example/group/app", 7, max_diff_chars=100)
    assert "MR !7 in example/group/app: fix: [MES-1234] thing" in text and "pipeline: success" in text
    assert "author dev1" in text and "Fixes the group thread." in text
    assert "- src/a.ts\n- src/b.ts (new)" in text and "+y" in text
    assert "z" * 500 not in text and "diff cut at 100 characters" in text
    assert api.calls == [f"projects/{P}/merge_requests/7", f"projects/{P}/merge_requests/7/diffs?per_page=100"]


def test_find_mr_can_be_limited_to_one_source_branch():
    mrs = [{"iid": 9, "title": "MES-1234 theirs", "source_branch": "someone/MES-1234"},
           {"iid": 7, "title": "MES-1234 ours", "source_branch": "fix/MES-1234-x"}]
    api = fake_api({f"projects/{P}/merge_requests?": mrs, f"projects/{P}/merge_requests/9": {**MR, "iid": 9,
                    "source_branch": "someone/MES-1234"}, f"projects/{P}/merge_requests/7": MR})
    assert gitlab.find_mr(api, "example/group/app", "MES-1234")["iid"] == 9
    mine = gitlab.find_mr(api, "example/group/app", "MES-1234", source_branch="fix/MES-1234-x")
    assert mine["iid"] == 7 and mine["source_branch"] == "fix/MES-1234-x"
    assert gitlab.find_mr(api, "example/group/app", "MES-1234", source_branch="nope") is None
