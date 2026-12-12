"""Demo Confluence writes a local page and never opens a socket."""

from ondemand.prd_doc import render_prd
from ondemand.providers import create_confluence_page, get_confluence_page, update_confluence_page


def _body() -> str:
    return render_prd(
        "QH-9", "SPEC-12", "U_ANA",
        spec_reference="SPEC-12",
        title="Public shop visit on amazon.com",
        live=["Shoppers open the amazon.com shop and browse.", "No order is placed."],
    )


def test_demo_mode_writes_and_reads_without_the_network(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("network")

    monkeypatch.setattr("ondemand.providers.urlopen", boom)
    env = {
        "JIRA_API_TOKEN": "dummy-jira-token",
        "CONFLUENCE_BASE_URL": "https://example.atlassian.net/wiki",
        "DUMMY_CONFLUENCE": "true",
    }
    created = create_confluence_page("PRD", _body(), "QH-9", env=env, state_dir=tmp_path)
    assert created["page_id"] == "QH-9"
    assert created["version"] == 1
    assert created["url"].startswith("file:")
    assert (tmp_path / "QH-9.md").is_file()

    fetched = get_confluence_page("QH-9", env=env, state_dir=tmp_path)
    assert "Problem Statement" in fetched["human_markdown"]
    assert fetched["ai_spec"]["ai_execution_spec"]["acceptance_criteria"][0]["id"] == "AC-1"
    assert fetched["human_markdown"]
    assert "ai_execution_spec" in fetched["ai_spec"]

    revised = update_confluence_page("QH-9", _body(), env=env, state_dir=tmp_path)
    assert revised["version"] == 2
    assert revised["page_id"] == "QH-9"
    assert revised["versions"] == [1, 2]
    assert (tmp_path / "versions" / "QH-9" / "v1.md").is_file()


def test_html_target_does_not_call_confluence_or_google(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("network")

    monkeypatch.setattr("ondemand.providers.urlopen", boom)
    monkeypatch.setattr("ondemand.prd_target.urlopen", boom)
    env = {
        "PRD_TARGET": "html",
        "JIRA_API_TOKEN": "live-jira-token",
        "CONFLUENCE_BASE_URL": "https://acme.atlassian.net/wiki",
        "CONFLUENCE_EMAIL": "ada@acme.test",
        "CONFLUENCE_API_TOKEN": "live-confluence-token",
        "CONFLUENCE_SPACE_KEY": "ENG",
        "GDOCS_ACCESS_TOKEN": "live-gdocs-token",
    }
    created = create_confluence_page("PRD", _body(), "QH-9", env=env, state_dir=tmp_path)
    assert created["target"] == "html"
    assert created["url"].startswith("file:")


def test_gdocs_target_updates_the_same_document(tmp_path, monkeypatch):
    calls = []

    def fake_open(request, timeout=20):
        calls.append(request.full_url)
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                if request.full_url.endswith("/documents"):
                    return b'{"documentId":"doc-1"}'
                if ":batchUpdate" in request.full_url:
                    return b"{}"
                return b'{"body":{"content":[{"endIndex":12}]}}'

        return Response()

    monkeypatch.setattr("ondemand.prd_target.urlopen", fake_open)
    env = {"PRD_TARGET": "gdocs", "GDOCS_ACCESS_TOKEN": "live-gdocs-token", "DUMMY_CONFLUENCE": "true"}
    created = create_confluence_page("PRD", _body(), "QH-9", env=env, state_dir=tmp_path)
    revised = update_confluence_page("QH-9", _body(), env=env, state_dir=tmp_path)
    assert created["url"] == "https://docs.google.com/document/d/doc-1/edit"
    assert revised["url"] == created["url"]
    assert revised["version"] == 2
    assert revised["versions"] == [1, 2]
    assert any(url.endswith("/documents") for url in calls)
    assert not any("/documents" == url.rsplit("/", 1)[-1] and url.count("documents") > 1 for url in calls[1:])
