"""Per-stage model table and token pricing for the AI validate flow."""

from __future__ import annotations

import os

MODELS: dict[str, str] = {
    "plan": "claude-sonnet-5-5",
    "generate": "claude-sonnet-5-5",
    "agent": "claude-sonnet-5-5",
    "classify": "claude-haiku-4-5-20251001",
    "summary": "claude-opus-5-5",
}

LEGACY_STAGES = ("plan", "generate")  # the old QA_MODEL env still overrides these

# USD per million tokens: (base input, output), from platform.claude.com/docs/en/about-claude/pricing
# (checked 2026-10-21). Update when prices change or a model is added.
PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-haiku-4-5-20251001": (1.0, 5.0),
}


def model_for(stage: str, env=os.environ) -> str:
    default = MODELS[stage]
    override = env.get(f"QA_MODEL_{stage.upper()}")
    if override:
        return override
    if stage in LEGACY_STAGES and env.get("QA_MODEL"):
        return env["QA_MODEL"]
    return default


def price(model: str) -> tuple[float, float]:
    # gateways name models "<provider>/<model>[:<region>]", e.g. anthropic/claude-sonnet-5-5
    base = model.rsplit("/", 1)[-1].split(":", 1)[0]
    if base in PRICES_USD_PER_MTOK:
        return PRICES_USD_PER_MTOK[base]
    return max(PRICES_USD_PER_MTOK.values())  # unknown model: assume the dearest, so the cap stays safe


def cost(model: str, in_tok: int, out_tok: int) -> float:
    pin, pout = price(model)
    return (in_tok * pin + out_tok * pout) / 1_000_000
