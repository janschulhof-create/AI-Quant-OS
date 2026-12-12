"""REAL, billed Claude API integration test (opt-in). Skipped unless AIQ_RUN_REAL_LLM_TESTS=1 and an Anthropic
credential is present. Spend is bounded by config/agents/llm.yaml caps (2 USD/day, 30 USD/month); a typical run of
this file costs well under 0.05 USD. Results are real model outputs, recorded in llm_usage like any agent call."""
import os

import pytest
from pydantic import BaseModel, ConfigDict

from aiq.agents.credentials import anthropic_credential
from aiq.agents.research_agents import ResearchAgents, StrategyCode
from aiq.agents.runtime import build_llm_gateway
from aiq.registry.db import make_session_factory
from aiq.research.sandbox import SandboxViolation, check_code
from tests.conftest import REPO

pytestmark = [pytest.mark.real_llm, pytest.mark.skipif(
    os.environ.get("AIQ_RUN_REAL_LLM_TESTS") != "1" or not anthropic_credential().present,
    reason="real Claude API test: set AIQ_RUN_REAL_LLM_TESTS=1 and provide ANTHROPIC_API_KEY")]


class Ping(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool
    answer: str


@pytest.fixture
def gw(tmp_path):
    return build_llm_gateway(REPO / "config", make_session_factory(f"sqlite:///{tmp_path / 'real.db'}"))


def test_real_connection_probe_and_structured_call(gw):
    a = gw.availability()
    assert a["status"] == "ACTIVE", a
    r = gw.run(agent="runtime_check", tier="cheap", schema=Ping, max_tokens=200, effort="low", use_cache=False,
               instructions="Health check.", task="Return ok=true and the word 'pong' as answer.")
    assert r.ok
    [u] = [x for x in gw.usage_by_agent() if x["status"] == "ok"]
    assert u["input_tokens"] > 0 and u["output_tokens"] > 0 and u["cost_usd"] > 0


def test_real_strategy_developer_writes_sandbox_compliant_code(gw):
    design = {"approach": "code", "symbol": "BTCUSDT", "timeframe": "1d",
              "features": [{"name": "dd", "definition": "close / rolling 60-bar max of close - 1"}],
              "entry_logic": "long when dd < -threshold", "exit_logic": "flat when dd > -threshold/3",
              "sizing_logic": "binary", "parameters": [{"name": "threshold", "values": [0.15, 0.25]}]}
    out = ResearchAgents(gw).develop(design)
    assert isinstance(out, StrategyCode)
    try:
        check_code(out.code)
    except SandboxViolation as exc:  # recorded, not hidden: the engine would retry with this error
        pytest.fail(f"real model code violated the sandbox contract: {exc}")
