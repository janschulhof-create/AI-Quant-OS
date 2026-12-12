from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from aiq.agents.llm import (
    AnthropicProvider,
    BudgetExceeded,
    FatalProviderError,
    LLMDisabled,
    LLMGateway,
    LLMPolicy,
    LLMUnavailable,
    ProviderResponse,
    TransientProviderError,
    UsageRow,
)
from aiq.config import load_yaml
from aiq.registry.db import make_session_factory
from tests.conftest import REPO


class Answer(BaseModel):
    value: int


class FakeProvider:
    """Deterministic scripted provider for tests. No network."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def complete(self, *, model, system, user, schema, max_tokens, effort):
        self.calls.append(model)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return ProviderResponse(schema.model_validate(step), 1000, 200, model)


def policy(**over):
    p = load_yaml(REPO / "config" / "agents" / "llm.yaml")
    p["enabled"] = True
    p.update(over)
    return LLMPolicy(**p)


@pytest.fixture
def sf(tmp_path):
    return make_session_factory(f"sqlite:///{tmp_path / 'llm.db'}")


def gw(sf, script, **over):
    prov = FakeProvider(script)
    return LLMGateway(policy(**over), prov, sf, runtime_enabled=True, sleep=lambda s: None), prov


def run(g, **kw):
    return g.run(agent="alpha_discovery", tier="reasoning", instructions="i", task="t", schema=Answer,
                 max_tokens=kw.pop("max_tokens", 1000), **kw)


def test_owner_budget_is_configured():
    p = policy()
    assert p.budgets["daily_usd"] == 2.0 and p.budgets["monthly_usd"] == 30.0


def test_disabled_by_default(sf):
    g = LLMGateway(LLMPolicy(**load_yaml(REPO / "config" / "agents" / "llm.yaml")), FakeProvider([]), sf,
                   runtime_enabled=True)
    with pytest.raises(LLMDisabled):
        run(g)
    g2, prov = gw(sf, [{"value": 1}])
    g2.enabled = False
    with pytest.raises(LLMDisabled):
        run(g2)
    assert prov.calls == []


def test_usage_accounting_and_cache(sf):
    g, prov = gw(sf, [{"value": 7}])
    assert run(g).value == 7
    assert run(g).value == 7                     # served from cache, provider not called again
    assert prov.calls == ["claude-opus-5-5"]
    with sf() as s:
        rows = s.query(UsageRow).order_by(UsageRow.id).all()
    assert [r.status for r in rows] == ["ok", "cached"]
    assert rows[0].cost_usd == pytest.approx(1000 / 1e6 * 4 + 200 / 1e6 * 20)
    assert rows[1].cost_usd == 0


def test_daily_spending_cap_blocks_before_sending(sf):
    g, prov = gw(sf, [{"value": 1}] * 10)
    with sf.begin() as s:
        s.add(UsageRow(ts=datetime.now(UTC), agent="x", model="claude-opus-5-5", status="ok", cost_usd=1.99,
                       request_hash="h"))
    with pytest.raises(BudgetExceeded, match="daily cap"):
        run(g, max_tokens=8000)                  # worst case 8000 out tokens * $20/M = $0.16 > remaining $0.01
    assert prov.calls == []


def test_monthly_spending_cap(sf):
    g, prov = gw(sf, [{"value": 1}])
    with sf.begin() as s:
        s.add(UsageRow(ts=datetime.now(UTC) - timedelta(days=1), agent="x", model="m", status="ok",
                       cost_usd=29.999, request_hash="h"))
    if datetime.now(UTC).day == 1:
        pytest.skip("yesterday belongs to the previous month on the 1st")
    with pytest.raises(BudgetExceeded, match="monthly cap"):
        run(g)
    assert prov.calls == []


def test_per_agent_token_budget(sf):
    g, prov = gw(sf, [{"value": 1}], budgets={"daily_usd": 100, "monthly_usd": 1000,
                                               "per_agent_daily_tokens": {"default": 500}})
    with pytest.raises(BudgetExceeded, match="token budget"):
        run(g)
    assert prov.calls == []


def test_transient_errors_retry_then_fallback_model(sf):
    g, prov = gw(sf, [TransientProviderError("overloaded")] * 3 + [{"value": 5}])
    assert run(g).value == 5
    assert prov.calls == ["claude-opus-5-5"] * 3 + ["claude-sonnet-5-5"]


def test_provider_outage_raises_unavailable_and_is_recorded(sf):
    g, prov = gw(sf, [TransientProviderError("down")] * 6)
    with pytest.raises(LLMUnavailable):
        run(g)
    assert len(prov.calls) == 6                  # bounded: (1 + 2 retries) x 2 models
    with sf() as s:
        assert s.query(UsageRow).filter(UsageRow.status == "transient_error").count() == 6


def test_fatal_error_and_invalid_output_skip_to_next_model(sf):
    g, prov = gw(sf, [FatalProviderError("refusal: cyber"), {"value": "not-an-int"}])
    with pytest.raises(LLMUnavailable):
        run(g)
    assert prov.calls == ["claude-opus-5-5", "claude-sonnet-5-5"]


def test_unknown_model_pricing_fails_closed(sf):
    g, _ = gw(sf, [{"value": 1}], tiers={"reasoning": ["some-unpriced-model"]})
    with pytest.raises(FatalProviderError, match="no pricing"):
        run(g)


def test_anthropic_provider_maps_request_and_refusal():
    captured = {}

    class Msgs:
        def __init__(self, resp):
            self.resp = resp

        def parse(self, **kw):
            captured.update(kw)
            return self.resp

    ok = SimpleNamespace(stop_reason="end_turn", parsed_output=Answer(value=3), model="claude-opus-5-5",
                         usage=SimpleNamespace(input_tokens=10, output_tokens=5), stop_details=None)
    p = AnthropicProvider(client=SimpleNamespace(messages=Msgs(ok)))
    r = p.complete(model="claude-opus-5-5", system="s", user="u", schema=Answer, max_tokens=100, effort="high")
    assert r.parsed.value == 3 and captured["output_format"] is Answer
    assert captured["output_config"] == {"effort": "high"} and captured["messages"][0]["role"] == "user"
    refusal = SimpleNamespace(stop_reason="refusal", parsed_output=None, model="m",
                              usage=SimpleNamespace(input_tokens=1, output_tokens=0),
                              stop_details=SimpleNamespace(category="cyber"))
    with pytest.raises(FatalProviderError, match="refusal"):
        AnthropicProvider(client=SimpleNamespace(messages=Msgs(refusal))).complete(
            model="m", system="s", user="u", schema=Answer, max_tokens=1, effort="low")
