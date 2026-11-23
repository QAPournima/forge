from pathlib import Path

import pytest

from ticket_ci import catalog, testdata

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "catalog" / "scenarios.yaml"
STAGING = ROOT / "test-data" / "staging.yaml"
APPS = {"storefront", "overview", "settings_hub", "backend"}


def test_every_live_test_has_exactly_one_entry():
    cat = catalog.load(CATALOG)
    on_disk = {p.relative_to(ROOT).as_posix() for p in (ROOT / "tests").rglob("test_*_live.py")}
    entries = [s.test for s in cat.scenarios]
    assert len(entries) == len(set(entries)), "a test file is listed twice"
    assert set(entries) == on_disk


def test_every_entry_test_file_exists():
    for s in catalog.load(CATALOG).scenarios:
        assert (ROOT / s.test).is_file(), s.test


def test_schema_fields():
    cat = catalog.load(CATALOG)
    ids = [s.id for s in cat.scenarios]
    assert len(ids) == len(set(ids))
    for s in cat.scenarios:
        assert s.app in APPS, s.id
        assert s.title and s.tags, s.id
        assert isinstance(s.code_paths, tuple)
        for cp in s.code_paths:
            assert ":" in cp, f"{s.id}: {cp} must be repo:glob"
        assert s.confidence in ("low", "high"), s.id
        if not s.code_paths:
            assert s.confidence == "low", f"{s.id}: no paths cannot be high confidence"
        assert 0 <= len(s.code_paths) <= 8, s.id


def test_needs_are_known_kinds():
    cat = catalog.load(CATALOG)
    for s in cat.scenarios:
        for n in s.needs:
            assert n in testdata.KNOWN_KINDS, (s.id, n)


def test_needs_satisfiable_by_staging_data():
    td = testdata.load(STAGING)
    cat = catalog.load(CATALOG)
    for s in cat.scenarios:
        for n in s.needs:
            if n == "settings_hub_admin":
                continue
            assert td.accounts_with(n), (s.id, n)


def test_by_id_and_ids():
    cat = catalog.load(CATALOG)
    assert cat.by_id("send_sms").test == "tests/test_send_sms_live.py"
    assert "send_sms" in cat.ids()
    with pytest.raises(KeyError):
        cat.by_id("nope")


def test_smoke_set():
    cat = catalog.load(CATALOG)
    ws = {s.id for s in cat.smoke("storefront")}
    assert {"login", "send_sms", "send_whatsapp"} <= ws
    assert {s.id for s in cat.smoke("overview")} == {"whatsapp_template_crud"}
    assert cat.smoke("settings_hub") == []


def _mini(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("""
version: 1
scenarios:
  - {id: a, app: storefront, title: A, test: tests/a_live.py, tags: [x], code_paths: ["hydra:src/compose/*", "messaging:svc/sms/*"], needs: [], smoke: false}
  - {id: b, app: storefront, title: B, test: tests/b_live.py, tags: [x], code_paths: ["hydra:src/other/*"], needs: [], smoke: true}
""")
    return catalog.load(p)


def test_match_paths_by_repo(tmp_path):
    cat = _mini(tmp_path)
    assert [s.id for s in cat.match_paths(["src/compose/Foo.tsx"], "hydra")] == ["a"]
    assert cat.match_paths(["src/compose/Foo.tsx"], "messaging") == []
    assert [s.id for s in cat.match_paths(["svc/sms/send.py"], "messaging")] == ["a"]
    assert cat.match_paths([], "hydra") == []


def test_match_paths_no_duplicates(tmp_path):
    cat = _mini(tmp_path)
    got = cat.match_paths(["src/compose/a", "src/compose/b"], "hydra")
    assert [s.id for s in got] == ["a"]


def test_module_level_functions_exist():
    assert callable(catalog.load)


ALLOWED_REPOS = {"hydra", "messaging-extension", "messaging", "internal-api", "overview"}


def test_code_path_repo_prefixes_are_known():
    for s in catalog.load(CATALOG).scenarios:
        for cp in s.code_paths:
            repo, _, glob = cp.partition(":")
            assert repo in ALLOWED_REPOS, f"{s.id}: {cp}"
            assert glob and not glob.startswith("/"), f"{s.id}: {cp}"


def test_aima_runs_on_the_whatsapp_agent():
    s = catalog.load(CATALOG).by_id("aima_connect_number")
    assert s.requires_env == "AIMA_TESTS"
    assert "aima" in s.needs
    assert "aima" in testdata.KNOWN_KINDS
    td = testdata.load(STAGING)
    assert [a.label for a in td.accounts_with("aima")] == ["WA_AGENT_1"]


def test_whatsapp_template_crud_is_smoke():
    assert catalog.load(CATALOG).by_id("whatsapp_template_crud").smoke


def test_match_paths_real_catalog():
    cat = catalog.load(CATALOG)
    ids = {s.id for s in cat.match_paths(
        ["apps/aw-web/components/shared/group-messaging/utils.ts"], "hydra")}
    assert "send_group_message" in ids
