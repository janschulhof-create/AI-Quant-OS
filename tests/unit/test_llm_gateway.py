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


def test_disabled_without_master_switch_or_runtime_flag(sf):
    g = LLMGateway(policy(enabled=False), FakeProvider([]), sf, runtime_enabled=True)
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


def _msg(stop, text, out=5, rid="msg_x"):
    return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text=text)], model="claude-opus-5-5",
                           id=rid, _request_id="req_x", usage=SimpleNamespace(input_tokens=10, output_tokens=out),
                           stop_details=SimpleNamespace(category="cyber"))


class _Msgs:
    def __init__(self, resp, captured=None):
        self.resp, self.captured = resp, captured if captured is not None else {}

    def create(self, **kw):
        self.captured.update(kw)
        return self.resp


def test_anthropic_provider_maps_request_and_refusal():
    captured = {}
    p = AnthropicProvider(client=SimpleNamespace(messages=_Msgs(_msg("end_turn", '{"value": 3}'), captured)))
    r = p.complete(model="claude-opus-5-5", system="s", user="u", schema=Answer, max_tokens=100, effort="high")
    assert r.parsed.value == 3 and r.request_id == "msg_x | req_x"
    cfg = captured["output_config"]
    assert cfg["effort"] == "high" and cfg["format"]["type"] == "json_schema" and captured["messages"][0]["role"] == "user"
    with pytest.raises(FatalProviderError, match="refusal"):
        AnthropicProvider(client=SimpleNamespace(messages=_Msgs(_msg("refusal", "")))).complete(
            model="m", system="s", user="u", schema=Answer, max_tokens=1, effort="low")


def test_schema_violating_output_is_billed_with_request_id(sf):
    # Regression (real run 2026-12-12): a reply violating maxLength raised inside the SDK and its billed tokens were
    # recorded as 0. Now the provider validates itself and the gateway records the real usage before falling back.
    with pytest.raises(FatalProviderError) as ei:
        AnthropicProvider(client=SimpleNamespace(messages=_Msgs(_msg("end_turn", '{"value": "x"}', out=7)))).complete(
            model="m", system="s", user="u", schema=Answer, max_tokens=50, effort="low")
    assert "schema validation" in str(ei.value) and ei.value.usage[:2] == (10, 7) and "msg_x" in ei.value.usage[3]


# ---------------------------------------------------------------- availability: automatic pause / resume
class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)

    def __call__(self):
        return self.now


class ProbeProvider(FakeProvider):
    def __init__(self, script, probe_ok=True):
        super().__init__(script)
        self.probe_ok, self.probes = probe_ok, 0

    def probe(self, model):
        self.probes += 1
        if self.probe_ok is True:
            return model
        raise self.probe_ok


def test_budget_pause_and_automatic_resume_next_day(sf):
    clock = Clock()
    g = LLMGateway(policy(), ProbeProvider([]), sf, runtime_enabled=True, clock=clock, sleep=lambda s: None)
    assert g.availability()["status"] == "ACTIVE"
    g._record(agent="critic", model="claude-opus-5-5", status="ok", request_hash="x", cost_usd=1.97)
    a = g.availability()
    assert a["status"] == "PAUSED_BUDGET" and not a["available"]
    clock.now += timedelta(days=1)
    assert g.availability()["status"] == "ACTIVE"
    assert [e["status"] for e in reversed(g.recent_events())] == ["ACTIVE", "PAUSED_BUDGET", "ACTIVE"]


def test_monthly_cap_pauses(sf):
    clock = Clock()
    g = LLMGateway(policy(), ProbeProvider([]), sf, runtime_enabled=True, clock=clock)
    clock.now = clock.now.replace(day=2)
    g._record(agent="critic", model="claude-opus-5-5", status="ok", request_hash="x", cost_usd=29.99)
    clock.now = clock.now.replace(day=5)
    assert g.availability()["status"] == "PAUSED_BUDGET"


def test_provider_outage_pauses_then_probe_resumes(sf):
    clock = Clock()
    prov = ProbeProvider([TransientProviderError("overloaded")] * 6, probe_ok=TransientProviderError("down"))
    g = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None)
    with pytest.raises(LLMUnavailable):
        run(g)
    assert g.availability()["status"] == "PAUSED_PROVIDER" and prov.probes == 0   # inside the cool-down
    clock.now += timedelta(seconds=g.p.provider_cooldown_seconds + 1)
    assert g.availability()["status"] == "PAUSED_PROVIDER" and prov.probes == 1   # probe failed -> new cool-down
    clock.now += timedelta(seconds=g.p.provider_cooldown_seconds + 1)
    prov.probe_ok = True
    assert g.availability()["status"] == "ACTIVE" and prov.probes == 2


def test_auth_error_pauses_without_retry_storm(sf):
    from aiq.agents.llm import AuthError
    clock = Clock()
    prov = ProbeProvider([AuthError("HTTP 401")])
    g = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None)
    with pytest.raises(LLMUnavailable):
        run(g)
    assert len(prov.calls) == 1                       # no retries, no fallback model on a bad key
    assert g.availability()["status"] == "PAUSED_AUTH"


def test_model_choice_by_agent_and_per_agent_accounting(sf):
    g, prov = gw(sf, [{"value": 1}, {"value": 2}])
    g.run_agent("strategy_developer", instructions="i", task="t1", schema=Answer)
    g.run_agent("research_orchestrator", instructions="i", task="t2", schema=Answer)
    assert prov.calls == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    by = {r["agent"]: r for r in g.usage_by_agent()}
    assert by["strategy_developer"]["cost_usd"] > by["research_orchestrator"]["cost_usd"] > 0


def test_escalation_tier(sf):
    g, prov = gw(sf, [{"value": 1}])
    g.run_agent("strategy_developer", escalate=True, instructions="i", task="t", schema=Answer)
    assert prov.calls == ["claude-opus-5-5"]


def test_concurrent_reservations_never_exceed_the_daily_cap(tmp_path):
    """20 threads ask at the same time for a call whose worst case is 0.16 USD+. While all are in flight, the open
    reservations must never exceed the 2 USD cap, so at most 12 may start; the rest are refused before sending."""
    import threading
    sf2 = make_session_factory(f"sqlite:///{tmp_path / 'conc.db'}")
    started, refused, ok = [], [], []
    release = threading.Event()

    class Blocking(FakeProvider):
        def complete(self, **kw):
            started.append(1)
            release.wait(timeout=20)
            return ProviderResponse(Answer(value=1), 1000, 200, kw["model"], "msg_test | req_test")

    g = LLMGateway(policy(), Blocking([]), sf2, runtime_enabled=True, sleep=lambda s: None)

    def one(i):
        try:
            g.run(agent="critic", tier="reasoning", instructions="i", task=f"t{i}", schema=Answer, max_tokens=8000,
                  use_cache=False)
            ok.append(i)
        except BudgetExceeded:
            refused.append(i)
    ts = [threading.Thread(target=one, args=(i,)) for i in range(20)]
    [t.start() for t in ts]
    import time as _t
    deadline = _t.time() + 20
    while len(started) + len(refused) < 20 and _t.time() < deadline:
        _t.sleep(0.02)
    in_flight = len(started)
    release.set()
    [t.join() for t in ts]
    worst = g.cost("claude-opus-5-5", 0, 8000)
    assert in_flight <= int(2.0 // worst) and len(refused) == 20 - in_flight, (in_flight, len(refused))
    from sqlalchemy import select
    with sf2() as s:
        rows = list(s.scalars(select(UsageRow).where(UsageRow.status == "ok")))
    assert len(rows) == in_flight and all(r.request_id == "msg_test | req_test" for r in rows)
    assert not [r for r in g.usage_by_agent() if r["status"] == "reserved"]


def test_probe_maps_401_to_auth_error():
    # Found while testing a real invalid key on 2026-12-12: the free Models API probe mapped 401 to a provider error.
    import anthropic
    import httpx

    class Models:
        def retrieve(self, model):
            req = httpx.Request("GET", "https://api.anthropic.com/v1/models/x")
            raise anthropic.AuthenticationError("invalid x-api-key", response=httpx.Response(401, request=req), body=None)

    from aiq.agents.llm import AuthError
    with pytest.raises(AuthError):
        AnthropicProvider(client=SimpleNamespace(models=Models())).probe("claude-haiku-5-5")


def test_invalid_output_on_every_model_does_not_pause_ai_research(sf):
    # Regression (real run 2026-12-12 21:21 UTC): schema-invalid designs from both models were recorded as an outage
    # and paused AI research for the provider cooldown.
    from aiq.agents.llm import LLMOutputRejected, LLMUnavailable
    bad = FatalProviderError("structured output failed schema validation", (100, 50, "m", "msg_a | req_a"))
    g, _ = gw(sf, [bad, FatalProviderError("refusal: x", (10, 1, "m", "msg_b | req_b"))])
    with pytest.raises(LLMOutputRejected) as ei:
        run(g)
    assert isinstance(ei.value, LLMUnavailable)  # callers keep retrying it like before
    assert g.availability(probe=False)["status"] == "ACTIVE"


def test_exhausted_credit_balance_pauses_ai_research_without_fallback_storm(sf):
    # Real check 2026-12-13: HTTP 400 "Your credit balance is too low" was treated as an unusable OUTPUT, every
    # fallback model was tried and AI research stayed ACTIVE. It is an account (billing) problem: pause.
    import anthropic
    import httpx

    from aiq.agents.llm import BillingError

    class Messages:
        calls = 0

        def create(self, **kw):
            Messages.calls += 1
            req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
            raise anthropic.BadRequestError("Your credit balance is too low to access the Anthropic API.",
                                            response=httpx.Response(400, request=req), body=None)
    with pytest.raises(BillingError):
        AnthropicProvider(client=SimpleNamespace(messages=Messages())).complete(
            model="claude-haiku-5-5", system="s", user="u", schema=Answer, max_tokens=10, effort="low")
    clock = Clock()
    prov = ProbeProvider([BillingError("HTTP 400: no credit")])
    g = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None)
    with pytest.raises(LLMUnavailable):
        run(g)
    assert len(prov.calls) == 1                       # no fallback model on an empty account
    a = g.availability()
    assert a["status"] == "PAUSED_BILLING" and a["available"] is False


def test_billing_pause_recovers_automatically_after_top_up(sf):
    # Owner topped up the account (2026-12-13): no restart, no manual step. After the cool-down the next
    # availability check probes, goes ACTIVE, and the next real call succeeds.
    from aiq.agents.llm import BillingError
    clock = Clock()
    prov = ProbeProvider([BillingError("HTTP 400: no credit"), {"value": 7}])
    g = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None)
    with pytest.raises(LLMUnavailable):
        run(g)
    assert g.availability()["status"] == "PAUSED_BILLING"
    clock.now += timedelta(seconds=g.p.auth_cooldown_seconds + 1)
    assert g.availability()["status"] == "ACTIVE" and prov.probes == 1
    assert run(g).value == 7
    assert [e["status"] for e in reversed(g.recent_events())][-2:] == ["PAUSED_BILLING", "ACTIVE"]


def test_replaced_key_skips_auth_cooldown_but_same_key_waits(sf):
    """After an invalid key is replaced, the new key is probed at once; the old key keeps its cool-down."""
    from aiq.agents.llm import AuthError
    clock = Clock()
    prov = ProbeProvider([AuthError("HTTP 401")])
    g = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None,
                   credential_source="file:/run/secrets/anthropic_api_key (fingerprint aaaa1111)")
    with pytest.raises(LLMUnavailable):
        run(g)
    assert g.availability()["status"] == "PAUSED_AUTH" and prov.probes == 0
    # same credential after a restart: still inside the cool-down, no probe
    same = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None,
                      credential_source="file:/run/secrets/anthropic_api_key (fingerprint aaaa1111)")
    assert same.availability()["status"] == "PAUSED_AUTH" and prov.probes == 0
    # replaced key (new fingerprint): probed immediately and resumes when valid
    prov.probe_ok = True
    new = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None,
                     credential_source="file:/run/secrets/anthropic_api_key (fingerprint bbbb2222)")
    assert new.availability()["status"] == "ACTIVE" and prov.probes == 1


def test_replaced_key_that_is_also_invalid_pauses_again(sf):
    from aiq.agents.llm import AuthError
    clock = Clock()
    prov = ProbeProvider([AuthError("HTTP 401")], probe_ok=AuthError("HTTP 401"))
    g = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None,
                   credential_source="env:ANTHROPIC_API_KEY (fingerprint aaaa1111)")
    with pytest.raises(LLMUnavailable):
        run(g)
    new = LLMGateway(policy(), prov, sf, runtime_enabled=True, clock=clock, sleep=lambda s: None,
                     credential_source="env:ANTHROPIC_API_KEY (fingerprint cccc3333)")
    assert new.availability()["status"] == "PAUSED_AUTH" and prov.probes == 1
    assert new.availability()["status"] == "PAUSED_AUTH" and prov.probes == 1   # now in its own cool-down


# ---------------------------------------------------------------- laptop check 2026-12-28: 11 cut-off + 4 schema failures
def _event(**kw):
    return {"item_ids": [1], "fact": "f", "interpretation": "i", "category": "macro", "impact": "low",
            "instruments": ["BTCUSDT"], **kw}


def _assessment(**kw):
    return {"sentiment": 0, "uncertainty": 0.5, "regime_view": "mixed", "key_events": [_event()], "upcoming_events": [],
            "risk_warnings": [], "speculation": [], "possible_prompt_injection": False, "summary": "s", **kw}


def _provider(text, stop="end_turn"):
    return AnthropicProvider(client=SimpleNamespace(messages=_Msgs(_msg(stop, text))))


def _complete(p, schema):
    return p.complete(model="m", system="s", user="u", schema=schema, max_tokens=50, effort="low").parsed


def test_overlong_descriptive_text_is_shortened_not_rejected():
    import json

    from aiq.agents.prose import MARK
    from aiq.intelligence.analyst import IntelAssessment
    raw = _assessment(key_events=[_event(fact="word " * 100)] + [_event(fact=f"n{i}") for i in range(12)])
    out = _complete(_provider(json.dumps(raw)), IntelAssessment)
    assert len(out.key_events) == 12 and out.key_events[-1].fact == "n10"      # the first 12 of 13 are kept
    fact = out.key_events[0].fact
    assert len(fact) <= 400 and fact.endswith("word" + MARK)
    assert IntelAssessment.model_validate(out.model_dump()) == out              # the gateway validates twice
    exact = _assessment(summary="x" * 1200)
    assert IntelAssessment.model_validate(exact).summary == "x" * 1200          # at the limit: unchanged
    assert len(IntelAssessment.model_validate(_assessment(summary="x" * 1201)).summary) <= 1200


def test_executable_and_rule_fields_are_never_shortened():
    import json

    from aiq.agents.research_agents import StrategyCode, StrategyDesign
    with pytest.raises(FatalProviderError, match="code: String should have at most 20000"):
        _complete(_provider(json.dumps({"code": "x" * 20001, "causality_argument": "a" * 30})), StrategyCode)
    design = {"approach": "code", "symbol": "BTCUSDT", "timeframe": "1d", "entry_logic": "e", "exit_logic": "x",
              "sizing_logic": "s", "expected_time_in_market": "half", "novelty_vs_memory": "n"}
    assert StrategyDesign.model_validate({**design, "reject_reason": "r " * 500}).reject_reason.endswith("[…]")
    for bad in ({"entry_logic": "e" * 1201}, {"exit_logic": "e" * 1201}, {"sizing_logic": "e" * 601},
                {"parameters": [{"name": "n", "values": [1, 2, 3, 4, 5, 6, 7]}]}):
        with pytest.raises(FatalProviderError, match="too|at most"):
            _complete(_provider(json.dumps({**design, **bad})), StrategyDesign)


def test_schema_failure_detail_lists_every_field_without_the_input():
    import json

    from aiq.intelligence.analyst import IntelAssessment
    bad = _assessment(sentiment=9, uncertainty=9, regime_view="SECRET-INPUT", summary=5)
    with pytest.raises(FatalProviderError) as ei:
        _complete(_provider(json.dumps(bad)), IntelAssessment)
    msg = str(ei.value)
    assert all(f in msg for f in ("sentiment:", "uncertainty:", "regime_view:", "summary:")) and "SECRET" not in msg


def test_cut_off_reply_is_billed_and_the_fallback_thinks_less(sf):
    from aiq.agents.llm import OutputTruncated
    efforts = []

    class P(FakeProvider):
        def complete(self, **kw):
            efforts.append(kw["effort"])
            return super().complete(**kw)
    with pytest.raises(OutputTruncated) as ei:
        _complete(_provider('{"value": 1', stop="max_tokens"), Answer)
    g = LLMGateway(policy(), P([ei.value, {"value": 4}]), sf, runtime_enabled=True, sleep=lambda s: None)
    assert run(g, effort="high").value == 4 and efforts == ["high", "medium"]
    g2 = LLMGateway(policy(), P([FatalProviderError("HTTP 400"), {"value": 4}]), sf, runtime_enabled=True)
    efforts.clear()
    run(g2, effort="high", use_cache=False)
    assert efforts == ["high", "high"]                                          # other failures keep the effort
    with sf() as s:
        assert s.query(UsageRow).filter(UsageRow.status == "fatal_error").first().output_tokens == 5


def test_output_limits_leave_headroom_and_fit_the_budgets():
    """Largest successful replies in production until 2026-12-28; failures stood exactly at the old limits."""
    p = policy()
    for agent, largest_ok in {"market_intelligence": 2453, "strategy_developer": 4749, "quant_research": 4463}.items():
        assert p.agents[agent]["max_tokens"] >= 1.75 * largest_ok, agent
    # 4 market runs per UTC day at P95 usage must still fit the unchanged 60 000-token agent budget
    mi = p.budgets["per_agent_daily_tokens"]["market_intelligence"]
    assert mi == 60000 and 3 * (11127 + 2294) + 11127 + p.agents["market_intelligence"]["max_tokens"] <= mi
    # one failed model plus its fallback is answered long before the reservation expires
    assert p.request_timeout_seconds * (p.retries_per_model + 1) < p.reservation_ttl_seconds
