import shutil
from pathlib import Path

import pytest

from cdo_agent.config import ConfigError, load_config

REPO = Path(__file__).resolve().parents[1]
ENV = {"JIRA_BASE_URL": "https://jira.example", "ATLASSIAN_EMAIL": "a@b.c",
       "ATLASSIAN_API_TOKEN": "t", "SLACK_BOT_TOKEN": "xoxb"}


def _root(tmp_path, email="me@qualityhub.io"):
    (tmp_path / "config").mkdir()
    shutil.copy(REPO / "config" / "settings.yaml", tmp_path / "config" / "settings.yaml")
    text = (REPO / "config" / "profile.example.yaml").read_text().replace("your.name@qualityhub.io", email)
    (tmp_path / "config" / "profile.yaml").write_text(text)
    return tmp_path


def test_loads_profile_settings_and_env(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(_root(tmp_path))
    assert cfg.email == "me@qualityhub.io"
    assert cfg.jira_project == "MES"
    assert cfg.slack_channels[0] == ("qa-support", "CC23SB3SS")
    assert cfg.model_for("investigate") == ("claude-sonnet-5-5", "high")
    assert cfg.model_for("classify") == ("claude-haiku-4-5-20251001", None)
    assert cfg.state_dir == tmp_path / "state"
    assert cfg.daily_cap_usd == 20
    assert cfg.connectors == {"atlassian": "mcp__claude_ai_Atlassian_Rovo_2", "datadog": "mcp__claude_ai_Datadog",
                              "slack": "mcp__claude_ai_Slack"}


def test_missing_env_var_is_named(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SLACK_BOT_TOKEN")
    with pytest.raises(ConfigError, match="SLACK_BOT_TOKEN"):
        load_config(_root(tmp_path))


def test_placeholder_email_is_rejected(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ConfigError, match="person.email"):
        load_config(_root(tmp_path, email="your.name@qualityhub.io"))


def test_missing_profile_says_run_install(tmp_path):
    (tmp_path / "config").mkdir()
    with pytest.raises(ConfigError, match="install.sh"):
        load_config(tmp_path)


def test_review_channel_is_optional_and_read_from_the_profile(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    assert load_config(root).review_channel_id is None
    profile = root / "config" / "profile.yaml"
    profile.write_text(profile.read_text().replace("review_channel_id:", "review_channel_id: C0EXAMPLE1", 1))
    assert load_config(root).review_channel_id == "C0EXAMPLE1"


def test_repo_paths_override_where_a_repo_lives(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    (tmp_path / "repos" / "All" / "messaging").mkdir(parents=True)
    (tmp_path / "repos" / "hydra").mkdir(parents=True)
    profile = root / "config" / "profile.yaml"
    profile.write_text(profile.read_text()
                       .replace("repos_root: ~/Documents/Messaging-dev", f"repos_root: {tmp_path / 'repos'}")
                       .replace("repo_paths: {}", f"repo_paths: {{messaging: '{tmp_path / 'repos' / 'All' / 'messaging'}'}}", 1))
    cfg = load_config(root)
    assert cfg.repo_path("messaging") == tmp_path / "repos" / "All" / "messaging"
    assert cfg.repo_path("hydra") == tmp_path / "repos" / "hydra"
    from cdo_agent.investigate import add_dirs
    assert add_dirs(cfg) == [tmp_path / "repos" / "All" / "messaging", tmp_path / "repos" / "hydra"]



def test_attention_and_checkins_have_safe_defaults_and_are_validated(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    cfg = load_config(root)
    assert cfg.attention == {"jira_comment": "always_ask"} and cfg.checkins == ("plan",)
    profile = root / "config" / "profile.yaml"
    profile.write_text(profile.read_text() + "attention:\n  jira_comment: just_tell_me\ncheckins: []\n")
    cfg = load_config(root)
    assert cfg.attention["jira_comment"] == "just_tell_me" and cfg.checkins == ()
    profile.write_text(profile.read_text().replace("just_tell_me", "yolo"))
    with pytest.raises(ConfigError, match="attention"):
        load_config(root)


def test_validation_settings_load_with_real_project_values(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(_root(tmp_path))
    v = cfg.validation
    assert v.projects["hydra"]["path"] == "example/group/app"
    assert v.projects["hydra"]["preview_marker"] == "Airbot Preview"
    assert v.projects["messaging"]["preview_marker"] is None          # backend: no preview stage
    assert v.projects["messaging"]["staging_job"] == "deploy-staging: [us-west-2, pdx]"
    assert v.max_wait_hours == 48 and v.check_timeout_minutes == 15
    assert cfg.attention.get("validation_report", "always_ask") == "always_ask"


def _set_validation(root, edit):
    import yaml
    path = root / "config" / "settings.yaml"
    data = yaml.safe_load(path.read_text())
    edit(data["validation"])
    path.write_text(yaml.safe_dump(data))


def test_auto_watch_is_off_in_the_shipped_settings(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    assert "auto_watch: false" in (root / "config" / "settings.yaml").read_text()
    assert load_config(root).validation.auto_watch is False
    _set_validation(root, lambda v: v.update(auto_watch=True))
    assert load_config(root).validation.auto_watch is True


def test_bad_preview_host_regex_is_a_config_error(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    _set_validation(root, lambda v: v["projects"]["hydra"].update(preview_hosts=["^[a-z+$"]))
    with pytest.raises(ConfigError, match="hydra.*preview_hosts"):
        load_config(root)


def test_project_without_path_is_a_config_error(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    _set_validation(root, lambda v: v["projects"]["messaging"].pop("path"))
    with pytest.raises(ConfigError, match="messaging.*path"):
        load_config(root)


def test_non_bool_auto_watch_is_a_config_error(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    _set_validation(root, lambda v: v.update(auto_watch="sometimes"))
    with pytest.raises(ConfigError, match="auto_watch"):
        load_config(root)


def test_task_models_and_settings_come_from_settings_yaml(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(_root(tmp_path))
    assert cfg.model_for("task_plan") == ("claude-sonnet-5-5", "medium")
    assert cfg.model_for("task_work") == ("claude-sonnet-5-5", "high")
    assert cfg.model_for("task_rework") == ("claude-sonnet-5-5", "low")
    assert cfg.task_staging_url == "https://app.example.com"
    assert cfg.task_followup_days == 3


def test_task_models_fall_back_to_the_investigation_models(tmp_path):
    from tests.conftest import make_config
    cfg = make_config(tmp_path)  # models has no task_* entries, like an older settings.yaml
    assert cfg.model_for("task_plan") == cfg.model_for("investigate")
    assert cfg.model_for("task_work") == cfg.model_for("investigate")
    assert cfg.model_for("task_rework") == cfg.model_for("rework")
    with pytest.raises(KeyError):
        cfg.model_for("nope")


@pytest.mark.parametrize("url", ["http://app.example.com", "https://app.example.com",
                                 "https://evil.example/staging", "staging.example.com", "https://"])
def test_task_staging_url_must_be_an_https_staging_host(tmp_path, monkeypatch, url):
    import yaml
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    path = root / "config" / "settings.yaml"
    data = yaml.safe_load(path.read_text())
    data["tasks"]["staging_url"] = url
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError, match="staging_url"):
        load_config(root)


def test_step_caps_default_and_override_from_settings(tmp_path, monkeypatch):
    import yaml
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    cfg = load_config(root)
    assert cfg.step_caps_usd == {"classify": 0.10, "slack_intake": 0.15, "plan": 1.0, "investigate": 4.0,
                                 "investigate_deep": 7.0, "rework_text": 0.30, "rework": 1.5, "task_plan": 1.0,
                                 "task_work": 3.0, "task_rework": 1.0, "fix_plan": 1.0, "fix": 6.0, "fix_deep": 7.0,
                                 "fix_rework": 2.0, "canary_promote": 2.0, "reply_intent": 0.05, "answer": 0.5}
    path = root / "config" / "settings.yaml"
    data = yaml.safe_load(path.read_text())
    data.pop("step_caps_usd", None)
    path.write_text(yaml.safe_dump(data))                      # an older settings file: defaults apply
    assert load_config(root).step_caps_usd["investigate"] == 4.0
    data["step_caps_usd"] = {"investigate": 2.5}
    path.write_text(yaml.safe_dump(data))
    cfg = load_config(root)
    assert cfg.step_caps_usd["investigate"] == 2.5 and cfg.step_caps_usd["classify"] == 0.10


def test_idle_and_ack_hours_default_load_and_are_validated(tmp_path, monkeypatch):
    import yaml
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    cfg = load_config(root)
    assert (cfg.idle_hours, cfg.ack_watch_hours) == (3, 3)
    path = root / "config" / "settings.yaml"
    data = yaml.safe_load(path.read_text())
    data.pop("idle_hours"), data.pop("ack_watch_hours")
    path.write_text(yaml.safe_dump(data))                      # an older settings file: defaults apply
    assert load_config(root).idle_hours == 3
    data.update(idle_hours=4.5, ack_watch_hours=1)
    path.write_text(yaml.safe_dump(data))
    cfg = load_config(root)
    assert (cfg.idle_hours, cfg.ack_watch_hours) == (4.5, 1)
    data["idle_hours"] = 0
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError, match="idle_hours"):
        load_config(root)


def test_model_tiers_per_step(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(_root(tmp_path))
    haiku, sonnet, opus = "claude-haiku-4-5-20251001", "claude-sonnet-5-5", "claude-opus-5-5"
    assert {s: cfg.model_for(s) for s in cfg.models} == {
        "slack_intake": (haiku, None), "classify": (haiku, None), "reply_intent": (haiku, None), "plan": (sonnet, "medium"),
        "investigate": (sonnet, "high"), "investigate_deep": (opus, "high"), "rework_text": (sonnet, "low"),
        "rework": (sonnet, "medium"), "task_plan": (sonnet, "medium"), "task_work": (sonnet, "high"),
        "task_rework": (sonnet, "low"), "fix_plan": (sonnet, "medium"), "fix": (sonnet, "high"),
        "fix_deep": (opus, "high"), "fix_rework": (sonnet, "medium"), "canary_promote": (sonnet, "medium"),
            "answer": (sonnet, "low")}


def test_new_steps_fall_back_for_old_settings_files(tmp_path):
    from tests.conftest import make_config
    cfg = make_config(tmp_path)  # only slack_intake, classify, investigate, rework
    assert cfg.model_for("plan") == cfg.model_for("investigate")
    assert cfg.model_for("investigate_deep") == cfg.model_for("investigate")
    assert cfg.model_for("rework_text") == cfg.model_for("rework")


def _edit_settings(root, fn):
    import yaml
    path = root / "config" / "settings.yaml"
    data = yaml.safe_load(path.read_text())
    fn(data)
    path.write_text(yaml.safe_dump(data))


def test_daily_spending_cap_new_name_and_old_name(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    assert load_config(root).daily_cap_usd == 20                       # shipped file uses the new name
    _edit_settings(root, lambda d: (d.pop("daily_spending_cap", None), d.update(daily_cap_usd=15)))
    assert load_config(root).daily_cap_usd == 15                       # old name still accepted
    _edit_settings(root, lambda d: d.update(daily_spending_cap=15))    # both, same value
    assert load_config(root).daily_cap_usd == 15
    _edit_settings(root, lambda d: d.update(daily_spending_cap=25))
    with pytest.raises(ConfigError, match="daily_spending_cap"):
        load_config(root)
    _edit_settings(root, lambda d: (d.pop("daily_spending_cap"), d.pop("daily_cap_usd")))
    with pytest.raises(ConfigError, match="daily_spending_cap"):
        load_config(root)


def test_review_comment_watch_days_is_the_default_followup_days(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    cfg = load_config(root)
    assert cfg.review_comment_watch_days == 3 and cfg.task_followup_days == 3
    _edit_settings(root, lambda d: (d.update(review_comment_watch_days=5), d["tasks"].pop("followup_days")))
    cfg = load_config(root)
    assert cfg.review_comment_watch_days == 5 and cfg.task_followup_days == 5
    _edit_settings(root, lambda d: d["tasks"].update(followup_days=2))
    assert load_config(root).task_followup_days == 2                   # explicit setting wins


def test_profile_can_switch_phase3_on_for_one_person(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    profile = root / "config" / "profile.yaml"
    profile.write_text(profile.read_text() + "validation:\n  auto_watch: true\n  canary_root: ~/my-canary\n")
    cfg = load_config(root)
    assert cfg.validation.auto_watch is True
    assert cfg.validation.canary_root == Path("~/my-canary").expanduser()
    assert "hydra" in cfg.validation.projects  # the shared projects still come from settings.yaml


def test_profile_validation_takes_only_personal_keys(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    profile = root / "config" / "profile.yaml"
    profile.write_text(profile.read_text() + "validation:\n  projects: {}\n")
    with pytest.raises(ConfigError, match="projects"):
        load_config(root)


@pytest.mark.parametrize("block", ["validation: true\n", "validation: [auto_watch]\n"])
def test_profile_validation_must_be_a_mapping(tmp_path, monkeypatch, block):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    profile = root / "config" / "profile.yaml"
    profile.write_text(profile.read_text() + block)
    with pytest.raises(ConfigError, match="validation"):
        load_config(root)


def test_a_blank_personal_canary_root_keeps_the_shared_one(tmp_path, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    root = _root(tmp_path)
    shared = load_config(root).validation.canary_root
    profile = root / "config" / "profile.yaml"
    profile.write_text(profile.read_text() + "validation:\n  auto_watch: true\n  canary_root:\n")
    cfg = load_config(root)
    assert cfg.validation.canary_root == shared and cfg.validation.auto_watch is True
