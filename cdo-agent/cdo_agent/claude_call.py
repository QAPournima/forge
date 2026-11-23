"""Run one headless Claude Code session and return its text and cost."""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


class ClaudeError(Exception):
    def __init__(self, msg: str, cost_usd: float = 0.0, usage: dict | None = None):
        super().__init__(msg)
        self.cost_usd = cost_usd
        self.usage = usage or {}  # token counts etc. when the session got far enough to report them


@dataclass
class ClaudeResult:
    text: str
    cost_usd: float
    denied_tools: list[str] = field(default_factory=list)  # hint only: tools the session tried but was refused
    # Usage from the JSON result; None when the field was missing.
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None
    num_turns: int | None = None
    model_usage: dict | None = None  # per-model breakdown, kept as the CLI reports it

    @property
    def usage(self) -> dict:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read_input_tokens": self.cache_read_input_tokens,
                "cache_creation_input_tokens": self.cache_creation_input_tokens,
                "num_turns": self.num_turns, "model_usage": self.model_usage}


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _usage(data) -> dict:
    """Token counts, turns and per-model usage from a result; None for anything missing or odd."""
    if not isinstance(data, dict):
        return {}
    u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    mu = data.get("modelUsage")
    return {"input_tokens": _count(u.get("input_tokens")), "output_tokens": _count(u.get("output_tokens")),
            "cache_read_input_tokens": _count(u.get("cache_read_input_tokens")),
            "cache_creation_input_tokens": _count(u.get("cache_creation_input_tokens")),
            "num_turns": _count(data.get("num_turns")), "model_usage": mu if isinstance(mu, dict) else None}


def _denied_tools(data: dict) -> list[str]:
    raw = data.get("permission_denials")
    if not isinstance(raw, list):
        return []
    names = []
    for d in raw:
        name = d.get("tool_name") if isinstance(d, dict) else d
        if not (isinstance(name, str) and name):
            continue
        cmd = (d.get("tool_input") or {}).get("command") if isinstance(d, dict) and isinstance(d.get("tool_input"), dict) else None
        if name == "Bash" and isinstance(cmd, str) and cmd.strip():
            name = f"Bash({cmd.strip()[:200]})"   # which command was refused, not just that Bash was
        names.append(name)
    return names


def build_command(model, effort, allowed_tools, add_dirs, max_budget_usd, disallowed_tools=()) -> list[str]:
    # dontAsk: anything not allowed is refused, whatever defaultMode the person set
    cmd = ["claude", "-p", "--model", model, "--output-format", "json", "--permission-mode", "dontAsk"]
    if effort:
        cmd += ["--effort", effort]
    if max_budget_usd is not None:
        cmd += ["--max-budget-usd", f"{max_budget_usd:.2f}"]
    if allowed_tools:
        cmd += ["--allowedTools", ",".join(allowed_tools)]
    if disallowed_tools:
        cmd += ["--disallowedTools", ",".join(disallowed_tools)]  # deny wins over any allow rule
    for d in add_dirs:
        cmd += ["--add-dir", str(d)]
    # Lean session: the harness preamble (skills, MCP tool lists, built-in tools) is most of a small call's cost.
    cmd += ["--disable-slash-commands"]  # no skills needed in any headless call
    if not allowed_tools:
        cmd += ["--tools", "", "--strict-mcp-config"]  # nothing to call: no built-in tools, no MCP servers
    return cmd


def run_claude(prompt: str, model: str, *, effort=None, allowed_tools=(), disallowed_tools=(), add_dirs=(),
               cwd: Path, max_budget_usd=None, timeout_s: int = 1800, runner=subprocess.run) -> ClaudeResult:
    cmd = build_command(model, effort, allowed_tools, add_dirs, max_budget_usd, disallowed_tools)
    # Unknown cost after a failure: charge the call's budget limit (deliberate safe over-estimate).
    fallback = max_budget_usd if max_budget_usd is not None else 0.0
    try:
        proc = runner(cmd, input=prompt, capture_output=True, text=True, cwd=str(cwd), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        raise ClaudeError(f"claude timed out after {timeout_s}s", fallback)
    try:
        data = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError):
        data = None
    cost = fallback
    if isinstance(data, dict):
        raw = data.get("total_cost_usd")
        if raw is None:
            cost = 0.0 if proc.returncode == 0 else fallback
        elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
            cost_float = float(raw)
            # Unreadable cost (NaN/inf/negative) on success charges fallback on purpose.
            if math.isfinite(cost_float) and cost_float >= 0:
                cost = cost_float
    if proc.returncode != 0:
        raise ClaudeError(f"claude exited {proc.returncode}: {proc.stderr[-500:]}", cost, _usage(data))
    if not isinstance(data, dict):
        raise ClaudeError(f"claude output was not a JSON object: {str(proc.stdout)[:300]}", cost)
    if data.get("is_error"):
        raise ClaudeError(f"claude error: {str(data.get('result'))[:300]}", cost, _usage(data))
    return ClaudeResult(str(data.get("result", "")), cost, _denied_tools(data), **_usage(data))
