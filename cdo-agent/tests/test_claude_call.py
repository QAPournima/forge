import json
import subprocess

import pytest

from cdo_agent.claude_call import ClaudeError, build_command, run_claude


class Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_build_command_has_model_effort_budget_tools_and_dirs():
    cmd = build_command("opus", "high", ("Read", "Grep"), ["/r/a", "/r/b"], 3.5)
    assert cmd[:2] == ["claude", "-p"]
    assert cmd[cmd.index("--model") + 1] == "opus"
    assert cmd[cmd.index("--effort") + 1] == "high"
    assert cmd[cmd.index("--max-budget-usd") + 1] == "3.50"
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,Grep"
    assert cmd.count("--add-dir") == 2
    assert "--effort" not in build_command("haiku", None, (), [], None)


def test_build_command_passes_the_deny_list():
    cmd = build_command("opus", None, ("Read",), [], None, disallowed_tools=("mcp__A__editJiraIssue", "Bash(git log *--output*)"))
    assert cmd[cmd.index("--disallowedTools") + 1] == "mcp__A__editJiraIssue,Bash(git log *--output*)"
    assert "--disallowedTools" not in build_command("opus", None, ("Read",), [], None)


def test_run_claude_sends_disallowed_tools(tmp_path):
    seen = []
    out = json.dumps({"result": "ok", "total_cost_usd": 0.1})
    run_claude("x", "m", cwd=tmp_path, disallowed_tools=("Bash(glab *)",),
               runner=lambda c, **k: seen.append(c) or Proc(stdout=out))
    assert seen[0][seen[0].index("--disallowedTools") + 1] == "Bash(glab *)"


def test_permission_denials_are_returned_as_tool_names(tmp_path):
    # shape seen from claude -p 2.1.287 --output-format json
    out = json.dumps({"result": "ok", "total_cost_usd": 0.1, "permission_denials": [
        {"tool_name": "Write", "tool_use_id": "t1", "tool_input": {"file_path": "/x"}},
        {"tool_name": "Bash", "tool_use_id": "t2", "tool_input": {"command": "rtk git log --output=x"}},
        "mcp__S__slack_send_message", {"no_name": 1}]})
    res = run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(stdout=out))
    assert res.denied_tools == ["Write", "Bash(rtk git log --output=x)", "mcp__S__slack_send_message"]


def test_a_refused_bash_command_is_kept_and_truncated(tmp_path):
    long = "yarn test " + "x" * 400
    out = json.dumps({"result": "ok", "total_cost_usd": 0.1, "permission_denials": [
        {"tool_name": "Bash", "tool_input": {"command": "yarn test x 2>&1 | tail -50"}},
        {"tool_name": "Bash", "tool_input": {"command": long}},
        {"tool_name": "Bash", "tool_input": {}},
        {"tool_name": "Bash", "tool_input": {"command": 7}},
        {"tool_name": "Read", "tool_input": {"command": "not bash"}}]})
    res = run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(stdout=out))
    assert res.denied_tools[0] == "Bash(yarn test x 2>&1 | tail -50)"
    assert res.denied_tools[1].startswith("Bash(yarn test xxx") and len(res.denied_tools[1]) <= 210
    assert res.denied_tools[2:] == ["Bash", "Bash", "Read"]


@pytest.mark.parametrize("denials", [None, "oops", 3, {}])
def test_missing_or_odd_permission_denials_mean_none(tmp_path, denials):
    data = {"result": "ok", "total_cost_usd": 0.1}
    if denials is not None:
        data["permission_denials"] = denials
    res = run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(stdout=json.dumps(data)))
    assert res.denied_tools == []


def test_prompt_goes_to_stdin_and_cost_is_parsed(tmp_path):
    seen = {}

    def runner(cmd, **kw):
        seen.update(kw)
        return Proc(stdout=json.dumps({"result": "ok", "total_cost_usd": 0.12, "is_error": False}))

    res = run_claude("hello", "haiku", cwd=tmp_path, runner=runner)
    assert (res.text, res.cost_usd) == ("ok", 0.12)
    assert seen["input"] == "hello" and seen["cwd"] == str(tmp_path)


def test_error_result_raises_and_keeps_cost(tmp_path):
    out = json.dumps({"result": "budget exceeded", "total_cost_usd": 0.4, "is_error": True})
    with pytest.raises(ClaudeError) as e:
        run_claude("x", "opus", cwd=tmp_path, runner=lambda c, **k: Proc(stdout=out))
    assert e.value.cost_usd == 0.4


def test_nonzero_exit_and_timeout_raise(tmp_path):
    with pytest.raises(ClaudeError, match="exited 1"):
        run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(returncode=1, stderr="boom"))

    def slow(c, **k):
        raise subprocess.TimeoutExpired(c, 1)

    with pytest.raises(ClaudeError, match="timed out"):
        run_claude("x", "m", cwd=tmp_path, runner=slow)


def test_nonzero_exit_keeps_cost_from_stdout(tmp_path):
    out = json.dumps({"result": "boom", "total_cost_usd": 0.7, "is_error": True})
    with pytest.raises(ClaudeError) as e:
        run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(returncode=1, stdout=out))
    assert e.value.cost_usd == 0.7


def test_timeout_charges_the_budget_limit(tmp_path):
    def slow(c, **k):
        raise subprocess.TimeoutExpired(c, 1)

    with pytest.raises(ClaudeError) as e:
        run_claude("x", "m", cwd=tmp_path, max_budget_usd=2.5, runner=slow)
    assert e.value.cost_usd == 2.5


def test_non_dict_json_raises_claude_error(tmp_path):
    with pytest.raises(ClaudeError) as e:
        run_claude("x", "m", cwd=tmp_path, max_budget_usd=1.5, runner=lambda c, **k: Proc(stdout="[1]"))
    assert e.value.cost_usd == 1.5


def test_success_with_unreadable_cost_charges_the_fallback(tmp_path):
    # Non-numeric total_cost_usd (string "abc")
    out = json.dumps({"result": "ok", "total_cost_usd": "abc", "is_error": False})
    res = run_claude("x", "m", cwd=tmp_path, max_budget_usd=3.0, runner=lambda c, **k: Proc(stdout=out))
    assert res.text == "ok"
    assert res.cost_usd == 3.0


def test_success_with_nan_cost_charges_the_fallback(tmp_path):
    # NaN in JSON (as raw text, will parse as NaN float)
    out = '{"result": "ok", "total_cost_usd": NaN, "is_error": false}'
    res = run_claude("x", "m", cwd=tmp_path, max_budget_usd=3.0, runner=lambda c, **k: Proc(stdout=out))
    assert res.text == "ok"
    assert res.cost_usd == 3.0


def test_build_command_always_pins_the_permission_mode():
    for cmd in (build_command("opus", "high", ("Read",), ["/r"], 1.0, ("Bash",)),
                build_command("haiku", None, (), [], None)):
        assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"


FULL = {"result": "ok", "total_cost_usd": 0.5, "num_turns": 7,
        "usage": {"input_tokens": 11, "output_tokens": 22, "cache_read_input_tokens": 33,
                  "cache_creation_input_tokens": 44},
        "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 11, "outputTokens": 22, "costUSD": 0.5}}}


def test_usage_is_parsed_from_the_result(tmp_path):
    res = run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(stdout=json.dumps(FULL)))
    assert (res.input_tokens, res.output_tokens) == (11, 22)
    assert (res.cache_read_input_tokens, res.cache_creation_input_tokens) == (33, 44)
    assert res.num_turns == 7
    assert res.model_usage == FULL["modelUsage"]  # kept as-is


def test_missing_usage_fields_are_tolerated(tmp_path):
    out = json.dumps({"result": "ok", "total_cost_usd": 0.1, "usage": "oops", "modelUsage": [1], "num_turns": "x"})
    res = run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(stdout=out))
    assert res.input_tokens is None and res.cache_read_input_tokens is None
    assert res.num_turns is None and res.model_usage is None
    res = run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(stdout='{"result": "ok"}'))
    assert res.output_tokens is None and res.cost_usd == 0.0


def test_error_keeps_usage(tmp_path):
    out = json.dumps({**FULL, "is_error": True})
    with pytest.raises(ClaudeError) as e:
        run_claude("x", "m", cwd=tmp_path, runner=lambda c, **k: Proc(stdout=out))
    assert e.value.usage["input_tokens"] == 11 and e.value.usage["num_turns"] == 7


def test_tool_less_calls_get_the_lean_flags():
    cmd = build_command("haiku", None, (), [], 0.1)
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and "--disable-slash-commands" in cmd
    assert "--allowedTools" not in cmd


def test_calls_with_tools_only_skip_slash_commands():
    cmd = build_command("sonnet", "high", ("Read", "mcp__A__getJiraIssue"), ["/r"], 4.0, ("Bash",))
    assert "--disable-slash-commands" in cmd
    assert "--strict-mcp-config" not in cmd and "--tools" not in cmd
    assert cmd[cmd.index("--allowedTools") + 1] == "Read,mcp__A__getJiraIssue"


def test_run_claude_sends_the_lean_flags(tmp_path):
    seen = []
    out = json.dumps({"result": "ok", "total_cost_usd": 0.01})
    run_claude("x", "haiku", cwd=tmp_path, runner=lambda c, **k: seen.append(c) or Proc(stdout=out))
    assert "--strict-mcp-config" in seen[0] and seen[0][seen[0].index("--tools") + 1] == ""
