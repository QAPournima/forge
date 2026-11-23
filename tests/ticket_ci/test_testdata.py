from pathlib import Path

import pytest

from ticket_ci import testdata

ROOT = Path(__file__).resolve().parents[2]
STAGING = ROOT / "test-data" / "staging.yaml"

ENV_OK = {
    "TD_SMS_AGENT_1_EMAIL": "a@example.invalid",
    "TD_SMS_AGENT_1_PASSWORD": "pw-one",
    "TD_WA_AGENT_1_EMAIL": "b@example.invalid",
    "TD_WA_AGENT_1_PASSWORD": "pw-two",
    "TD_MULTI_WABA_AGENT_1_EMAIL": "c@example.invalid",
    "TD_MULTI_WABA_AGENT_1_PASSWORD": "pw-three",
    "WHATSAPP_USERNAME_ONLY_CONVERSATION_ID": "123",
}
ENV_OK.update({v: "x" for v in testdata.load(STAGING).backend_vars})


def _write(tmp_path, text):
    p = tmp_path / "td.yaml"
    p.write_text(text)
    return p


def test_real_file_loads_and_has_three_accounts():
    td = testdata.load(STAGING)
    assert [a.label for a in td.accounts] == ["SMS_AGENT_1", "WA_AGENT_1", "MULTI_WABA_AGENT_1"]
    assert {a.agent_id for a in td.accounts} == {46667, 289335, 372164}


def test_real_file_has_only_known_kinds_and_no_duplicates():
    td = testdata.load(STAGING)
    assert testdata.validate(td, env=ENV_OK) == []


def test_env_var_names():
    td = testdata.load(STAGING)
    a = td.accounts[0]
    assert a.email_var == "TD_SMS_AGENT_1_EMAIL"
    assert a.password_var == "TD_SMS_AGENT_1_PASSWORD"


def test_accounts_with_kind():
    td = testdata.load(STAGING)
    assert [a.label for a in td.accounts_with("whatsapp_line")] == ["WA_AGENT_1", "MULTI_WABA_AGENT_1"]
    assert len(td.accounts_with("sms_agent")) == 2
    assert td.accounts_with("backend_api") == []


def test_kinds_present():
    td = testdata.load(STAGING)
    assert "sms_agent" in td.kinds()


def test_validate_missing_env_vars():
    td = testdata.load(STAGING)
    problems = testdata.validate(td, env={"TD_SMS_AGENT_1_EMAIL": "x"})
    msgs = " ".join(p.message for p in problems)
    assert "TD_SMS_AGENT_1_PASSWORD" in msgs
    assert "TD_WA_AGENT_1_EMAIL" in msgs
    assert all(p.kind == "missing_env" for p in problems)


def test_validate_never_prints_secret_values():
    td = testdata.load(STAGING)
    problems = testdata.validate(td, env={"TD_SMS_AGENT_1_EMAIL": "secret-email-xyz"})
    assert "secret-email-xyz" not in " ".join(str(p) for p in problems)


def test_validate_duplicate_labels_and_unknown_kind(tmp_path):
    p = _write(tmp_path, """
version: 1
accounts:
  - {label: A, kind: [sms_agent], agent_id: 1}
  - {label: A, kind: [bogus_kind], agent_id: 2}
""")
    td = testdata.load(p)
    problems = testdata.validate(td, env={})
    kinds = {x.kind for x in problems}
    assert {"duplicate_label", "unknown_kind"} <= kinds


def test_check_login_injected_failure_is_a_problem_without_secrets():
    td = testdata.load(STAGING)
    calls = []

    def check_login(email, password):
        calls.append(email)
        if email == "b@example.invalid":
            return False
        return True

    problems = testdata.validate(td, env=ENV_OK, check_login=check_login)
    assert len(calls) == 3
    assert [x.kind for x in problems] == ["login_failed"]
    assert "pw-two" not in str(problems[0]) and "b@example.invalid" not in str(problems[0])


def test_check_login_exception_is_a_problem():
    td = testdata.load(STAGING)

    def boom(email, password):
        raise RuntimeError("net down")

    problems = testdata.validate(td, env=ENV_OK, check_login=boom)
    assert {x.kind for x in problems} == {"login_failed"}


def test_check_login_skipped_when_env_missing():
    td = testdata.load(STAGING)
    called = []
    testdata.validate(td, env={}, check_login=lambda e, p: called.append(1) or True)
    assert called == []


def test_no_secret_like_keys_in_staging_yaml():
    text = STAGING.read_text().lower()
    for bad in ("password:", "token:", "@qualityhub.io"):
        assert bad not in text


def test_app_urls_loaded_from_staging_yaml():
    td = testdata.load(ROOT / "test-data" / "staging.yaml")
    assert td.app_url("storefront") == "https://app.example.com"
    assert td.app_url("overview") == "https://console.example.com"
    assert td.app_url("unknown_app") is None


def test_pyyaml_is_a_declared_dependency():
    reqs = (ROOT / "requirements.txt").read_text().lower()
    assert "pyyaml" in reqs


def test_validate_checks_conversation_id_var():
    td = testdata.load(STAGING)
    env = {k: v for k, v in ENV_OK.items() if k != "WHATSAPP_USERNAME_ONLY_CONVERSATION_ID"}
    problems = testdata.validate(td, env=env)
    assert [(p.kind, "WHATSAPP_USERNAME_ONLY_CONVERSATION_ID" in p.message) for p in problems] == [("missing_env", True)]
    assert "123" not in " ".join(str(p) for p in problems)


BACKEND_VARS = [
    "STAGING_PUBLIC_API_BASE_URL", "STAGING_PUBLIC_API_ID", "STAGING_PUBLIC_API_TOKEN",
    "STAGING_GRAPHQL_ENDPOINT", "STAGING_TEST_DESTINATION_NUMBER", "WEBHOOK_RECEIVER_UUID",
]


def test_backend_api_block_gives_backend_kind():
    td = testdata.load(STAGING)
    assert "backend_api" in td.kinds()
    assert set(BACKEND_VARS) <= set(td.backend_vars)


def test_validate_reports_missing_backend_var_by_name_only():
    td = testdata.load(STAGING)
    env = {**ENV_OK, **{v: "secret-value" for v in td.backend_vars}}
    del env["STAGING_PUBLIC_API_TOKEN"]
    problems = testdata.validate(td, env=env)
    assert [p.kind for p in problems] == ["missing_env"]
    assert "STAGING_PUBLIC_API_TOKEN" in problems[0].message
    assert "secret-value" not in str(problems[0])


def test_validate_accepts_b64_copy_of_a_short_value():
    td = testdata.load(STAGING)
    env = {k: v for k, v in ENV_OK.items() if k != "WHATSAPP_USERNAME_ONLY_CONVERSATION_ID"}
    env["WHATSAPP_USERNAME_ONLY_CONVERSATION_ID_B64"] = "MTIz"
    env.update({f"{v}_B64": "eA==" for v in td.backend_vars})
    assert testdata.validate(td, env=env) == []


def test_no_backend_block_means_no_backend_kind(tmp_path):
    td = testdata.load(_write(tmp_path, "accounts: []\n"))
    assert "backend_api" not in td.kinds()
    assert td.backend_vars == ()


def test_validate_accepts_b64_account_login():
    td = testdata.load(STAGING)
    env = {k: v for k, v in ENV_OK.items() if k != "TD_SMS_AGENT_1_PASSWORD"}
    env["TD_SMS_AGENT_1_PASSWORD_B64"] = "cHctMQ=="
    assert testdata.validate(td, env=env) == []


def test_every_kind_has_a_plain_description():
    kinds = testdata.load(STAGING).kinds() | set(testdata.KNOWN_KINDS)
    assert kinds <= set(testdata.KIND_DESCRIPTIONS)
    for text in testdata.KIND_DESCRIPTIONS.values():
        assert text and not any(ch.isdigit() for ch in text)
