import pytest

from ticket_ci import models, planner


def test_default_model_per_stage():
    for stage in models.MODELS:
        assert models.model_for(stage, {}) == models.MODELS[stage]


def test_env_override_per_stage():
    assert models.model_for("agent", {"QA_MODEL_AGENT": "my-model"}) == "my-model"
    assert models.model_for("plan", {"QA_MODEL_AGENT": "my-model"}) == models.MODELS["plan"]


def test_legacy_qa_model_overrides_plan_and_generate_only():
    env = {"QA_MODEL": "legacy"}
    assert models.model_for("plan", env) == "legacy"
    assert models.model_for("generate", env) == "legacy"
    assert models.model_for("agent", env) == models.MODELS["agent"]


def test_stage_env_beats_legacy():
    assert models.model_for("plan", {"QA_MODEL": "legacy", "QA_MODEL_PLAN": "new"}) == "new"


def test_unknown_stage_raises():
    with pytest.raises(KeyError):
        models.model_for("nope", {})


def test_cost_known_and_unknown_model():
    assert models.cost("claude-sonnet-5-5", 1_000_000, 0) == pytest.approx(2.0)
    assert models.cost("anthropic/claude-sonnet-5-5:us", 0, 1_000_000) == pytest.approx(10.0)
    assert models.cost("some-new-model", 1_000_000, 0) == pytest.approx(4.0)  # dearest


def test_planner_keeps_aliases():
    assert planner._cost is models.cost
    assert planner.PRICES_USD_PER_MTOK is models.PRICES_USD_PER_MTOK
    assert planner.DEFAULT_MODEL == models.MODELS["plan"]


def test_stage_models_match_the_agreed_routing():
    assert models.MODELS == {"plan": "claude-sonnet-5-5", "generate": "claude-sonnet-5-5", "agent": "claude-sonnet-5-5",
                             "classify": "claude-haiku-4-5-20251001", "summary": "claude-opus-5-5"}
