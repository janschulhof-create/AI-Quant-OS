"""Regressions for the full-code review of 2026-12-23 (docs/evidence/CODE_REVIEW_2026-12-23.md). SYNTHETIC data only."""
from __future__ import annotations

import math
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import numpy as np
import pandas as pd
import pytest

from aiq.agents.llm import AnthropicProvider, BudgetExceeded, LLMGateway, LLMUnavailable, UsageRow
from aiq.config import REPO_ROOT, load_yaml
from aiq.market_data.integrity import IntegrityPolicy, check_bars
from aiq.market_data.live_feed import FrameFeed
from aiq.market_data.rest_feed import BinancePublicRestFeed, FailoverFeed
from aiq.orchestration.orchestrator import HandlerResult, Orchestrator, PermanentError
from aiq.orchestration.task_store import LeaseLost, TaskStore
from aiq.registry.db import make_session_factory
from aiq.registry.lifecycle import Actor, State
from aiq.research.loop import CandidateRow
from aiq.research.sandbox import SandboxedStrategy, SandboxError, SandboxViolation, SandboxWorker
from aiq.risk.engine import MarketState, Mode, OrderIntent, PortfolioState, RiskEngine, RiskLimits
from aiq.risk.persistence import PersistentKillSwitch
from aiq.security.owner_auth import OwnerAuthError, OwnerVerifier
from aiq.validation.lookahead import check_lookahead
from tests.conftest import signed_reinstatement, synthetic_ohlcv
from tests.integration.test_research_loop import make_env
from tests.integration.test_strategy_replacement import _setup
from tests.paper_support import PARAMS, SPEC, bar_close, hourly, make_paper_strategy, stack
from tests.unit.test_llm_gateway import Answer, policy

POLICY = IntegrityPolicy(min_bars=50, gap_window=50, max_bar_return=0.35, max_reference_deviation=0.02)


def _klines(df: pd.DataFrame):
    """Binance's documented 12-field kline rows."""
    def h(req: httpx.Request):
        end, limit = int(req.url.params.get("endTime", 10**15)), int(req.url.params["limit"])
        rows = [[int(t.value // 10**6), str(r.open), str(r.high), str(r.low), str(r.close), str(r.volume),
                 int(t.value // 10**6) + 3_599_999, str(r.quote_volume), 100, "0", "0", "0"]
                for t, r in df.iterrows() if t.value // 10**6 <= end][-limit:]
        return httpx.Response(200, json=rows)
    return httpx.Client(transport=httpx.MockTransport(h))


# ---- 1. primary REST feed ------------------------------------------------------------------------------------------
def test_paper_engine_trades_on_the_primary_rest_feed(tmp_path):
    df = hourly()
    feed = FailoverFeed([BinancePublicRestFeed(client=_klines(df))], POLICY)
    p = stack(tmp_path, df, feed=feed)
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 299), -0.2)
    for i in range(300, 340):
        p["engine"].step(bar_close(df, i))
    assert feed.last_provider == "binance_public_rest" and p["engine"].tracker.fills(sid)


@pytest.mark.parametrize("column", ["quote_volume", "volume"])
def test_bars_without_a_required_column_fail_the_integrity_gate_and_fail_over(column):
    df = hourly()
    now = bar_close(df, len(df) - 1)
    res = check_bars(df.drop(columns=column), "1h", now, POLICY)
    assert not res.ok and column in res.issues[0]
    bad, good = FrameFeed({("BTCUSDT", "1h"): df.drop(columns=column)}), FrameFeed({("BTCUSDT", "1h"): df})
    bad.name, good.name = "bad", "good"
    feed = FailoverFeed([bad, good], POLICY)
    feed.closed_bars("BTCUSDT", "1h", now, 300)
    assert feed.last_provider == "good"


# ---- 2. audit window -----------------------------------------------------------------------------------------------
def test_auditor_loads_the_whole_forward_window_for_an_hourly_strategy(tmp_path):
    """90 days of 1h bars (2160) exceed the engine's decision lookback (2000)."""
    df = hourly(n=300 + 24 * 92, vol=0.004)
    p = stack(tmp_path, df)
    sid = make_paper_strategy(p["reg"])
    p["engine"].enrol(sid, SPEC, PARAMS, bar_close(df, 299), -0.9)
    res = p["auditor"].audit(bar_close(df, len(df) - 1))["strategies"][sid]
    looks = res["prospective"]["evaluated"]
    assert looks[0]["look"] == 0 and looks[0]["status"] != "DATA_INCOMPLETE" and looks[0]["data"]["missing_bars"] == 0
    assert res["forward_validation"]["forward_days"] > 90


# ---- 3. sandbox state ----------------------------------------------------------------------------------------------
LEAK = '''
import pandas as pd
PARAMS = {"n": [1, 2]}
CACHE = {}
def signal(df, **params):
    up = (df["close"].shift(-1) > df["close"]).astype(float)
    for t, v in zip(df.index[:-1], up.iloc[:-1]):
        CACHE.setdefault(t, v)
    return pd.Series([CACHE.get(t, 0.0) for t in df.index], index=df.index)
'''


def test_module_level_cache_cannot_hide_look_ahead():
    df = synthetic_ohlcv(n=400, seed=1)
    w = SandboxWorker(LEAK, df)
    try:
        assert not check_lookahead(SandboxedStrategy(w, n=1), df)["passed"]
    finally:
        w.close()


ESCAPES = {
    "string-dispatched eval": """pd.DataFrame({"a": [1]}).apply("eval", args=("@p.read_csv('/etc/passwd')",),
                                                                   local_dict={"p": pd})""",
    "string-dispatched writer": """df.agg("to_csv", 0, "/tmp/aiq-review-escape.csv")""",
    "native library": """np.ctypeslib.load_library("libc.so.6", "/usr/lib/x86_64-linux-gnu").getpid()""",
    "computed method name": """df.apply("ev" + "al", args=("close + 1",))""",
}


@pytest.mark.parametrize("name", ESCAPES)
@pytest.mark.parametrize("at_load", [False, True])
def test_sandbox_escapes_are_blocked(name, at_load):
    head = "import numpy as np\nimport pandas as pd\nPARAMS = {'n': [1]}\ndf = pd.DataFrame({'close': [1.0]})\n"
    line = f"x = {ESCAPES[name]}"
    body = "def signal(df, **params):\n    " + ("" if at_load else line + "\n    ") + \
           "return pd.Series(1.0, index=df.index)\n"
    df = synthetic_ohlcv(n=60, seed=1)
    with pytest.raises((SandboxError, SandboxViolation), match="blocked|not allowed"):
        w = SandboxWorker(head + (line + "\n" if at_load else "") + body, df)
        try:
            w.exposure({"n": 1}, 60)
        finally:
            w.close()


def test_no_dataset_is_written_for_the_worker():
    w = SandboxWorker(LEAK, synthetic_ohlcv(n=60, seed=1))
    try:
        assert sorted(p.name for p in w.dir.iterdir()) == ["code.py", "runner.py"]
    finally:
        w.close()


def test_noisy_strategies_do_not_fill_a_pipe():
    code = """
import numpy as np
import pandas as pd
PARAMS = {"n": [1]}
def signal(df, **params):
    df.info()
    x = np.log(np.zeros(3) - 1)
    return pd.Series(1.0, index=df.index)
"""
    w = SandboxWorker(code, synthetic_ohlcv(n=60, seed=1), request_timeout=10)
    try:
        for _ in range(200):
            assert w.exposure({"n": 1}, 60).sum() == 60
    finally:
        w.close()


def test_sandbox_cpu_budget_is_shared_by_all_requests():
    code = '''
import pandas as pd
PARAMS = {"n": [1]}
def signal(df, **params):
    x = 0
    for i in range(20000000):
        x = x + i
    return pd.Series(1.0, index=df.index)
'''
    df = synthetic_ohlcv(n=50, seed=1)
    w = SandboxWorker(code, df, cpu_seconds=3)
    try:
        with pytest.raises(SandboxError, match="CPU budget|died|exited"):
            for _ in range(20):
                w.exposure({"n": 1}, 50)
    finally:
        w.close()


# ---- 4. risk engine fails closed -----------------------------------------------------------------------------------
NOW = datetime(2026, 12, 1, tzinfo=UTC)
NAN = float("nan")


def _evaluate(**over):
    a = {"price": 100.0, "equity": 1e5, "cash": 1e5, "day": 1e5, "peak": 1e5, "positions": {}, "bar": NOW} | over
    lim = RiskLimits(**load_yaml(next((REPO_ROOT / "config" / "risk").glob("*.yaml"))))
    o = OrderIntent(client_order_id="review-0001", strategy_id="s", strategy_version=1, environment="paper",
                    symbol="BTCUSDT", side="buy", quantity=20, stop_price=95, timeframe="1h")
    o = o.model_copy(update=over.get("order", {}))
    p = PortfolioState(equity=a["equity"], cash=a["cash"], positions=a["positions"],
                       prices={"BTCUSDT": a["price"]}, day_start_equity=a["day"], peak_equity=a["peak"])
    return RiskEngine(lim).evaluate(o, p, MarketState(last_bar_close_time={"BTCUSDT": a["bar"]}), NOW)


def test_risk_engine_baseline_is_approved():
    assert _evaluate().approved


def test_a_non_finite_stop_or_quantity_is_rejected():
    assert not _evaluate(order={"stop_price": NAN}).approved
    assert not _evaluate(order={"quantity": NAN}).approved
    assert not _evaluate(order={"limit_price": math.inf}).approved


@pytest.mark.parametrize("over", [
    {"price": NAN}, {"price": math.inf}, {"equity": NAN}, {"cash": NAN}, {"day": NAN}, {"peak": NAN}, {"day": 0.0},
    {"peak": 0.0}, {"positions": {"ETHUSDT": 1000.0}}, {"positions": {"BTCUSDT": NAN}},
    {"bar": NOW + timedelta(days=30)},
])
def test_unusable_risk_inputs_are_rejected(over):
    d = _evaluate(**over)
    assert not d.approved, over


# ---- 5. monitor ----------------------------------------------------------------------------------------------------
def test_monitor_survives_a_validated_ai_strategy_and_isolates_failures(tmp_path, monkeypatch, owner):
    env = make_env(tmp_path, monkeypatch)
    _, loop, reg, _, sid = _setup(env)
    ai = "ai_x:BTCUSDT:1d"
    with reg.sf.begin() as s:
        s.add(CandidateRow(fingerprint="f" * 64, strategy_id=ai, cycle=None, origin="ai", reason="test",
                           status="EVALUATED", verdict="APPROVED_FOR_PAPER", metrics={"params": {"n": 1}},
                           spec={"entry": "ai:trend", "symbol": "BTCUSDT", "timeframe": "1d", "ai_id": "ai:1:0"}))
    reg.register_strategy(ai, "ai:trend", "t", "t", "t", [])
    for st in (State.SPECIFIED, State.IMPLEMENTED, State.BACKTESTED):
        reg.transition(ai, st, Actor.RESEARCH, "t")
    reg.transition(ai, State.VALIDATED, Actor.CRITIC, "t")
    out = loop.strategy_monitor(None).result
    assert out["ai_skipped"] == 1 and out["checked"] == 1

    if State(reg.get(sid).state) is not State.PAPER_TRADING:      # the synthetic champion may fail re-validation
        signed_reinstatement(reg, owner, sid)
    monkeypatch.setattr(loop, "_monitor_one", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(PermanentError, match="boom"):             # visible, not swallowed
        loop.strategy_monitor(None)


def test_monitor_applies_the_validation_reuse_context(tmp_path, monkeypatch):
    env = make_env(tmp_path, monkeypatch)
    _, loop, reg, _, sid = _setup(env)
    import aiq.backtesting.metrics as metrics
    import aiq.research.loop as mod
    monkeypatch.setattr(mod, "validation_selection_context", lambda _reg: (12345, 7.0))
    seen = []
    monkeypatch.setattr(metrics, "deflated_sharpe", lambda sr, n, sk, ku, trials, var: seen.append(trials) or
                        (0.01 if trials == 12345 else 0.99))
    loop.strategy_monitor(None)
    from sqlalchemy import select

    from aiq.registry.db import ExperimentRow
    with reg.sf() as s:
        payload = s.scalar(select(ExperimentRow.payload).where(ExperimentRow.kind == "monitor_verdict"))
    assert 12345 in seen and '"dsr":0.01' in payload.replace(" ", "")


# ---- 6. orchestrator -----------------------------------------------------------------------------------------------
def test_long_tasks_do_not_block_time_critical_work(tmp_path):
    st = TaskStore(make_session_factory(f"sqlite:///{tmp_path / 'o.db'}"))
    release, ran = threading.Event(), threading.Event()

    def slow(_t):
        release.wait(20)
        return HandlerResult()

    def paper(_t):
        ran.set()
        return HandlerResult()
    orch = Orchestrator(st, {"slow": slow, "paper_step": paper}, concurrency=2)
    st.enqueue("slow", {}, "s1")
    st.enqueue("slow", {}, "s2")
    hb = tmp_path / "hb"
    th = threading.Thread(target=orch.run_forever, kwargs={"poll_seconds": 0.05, "heartbeat_path": str(hb)})
    th.start()
    try:
        time.sleep(0.5)                                  # both normal slots are now busy
        st.enqueue("paper_step", {}, "p1")
        assert ran.wait(5)
        before = hb.stat().st_mtime_ns
        time.sleep(0.5)
        assert hb.stat().st_mtime_ns > before            # the loop (and its health heartbeat) keeps running
    finally:
        release.set()
        orch.stop()
        th.join(10)
    assert not th.is_alive() and st.counts() == {"SUCCEEDED": 3}      # clean shutdown waits for in-flight work


def test_loop_survives_errors_and_never_runs_a_task_twice(tmp_path):
    st = TaskStore(make_session_factory(f"sqlite:///{tmp_path / 'o.db'}"))
    running, peak, paper = [], [], threading.Event()

    def slow(_t):
        running.append(1)
        peak.append(len(running))
        time.sleep(5)
        running.pop()
        return HandlerResult()

    real, failed = st.heartbeat, []

    def flaky(*a):                                       # renewals fail for longer than the lease lasts
        failed.append(1)
        raise RuntimeError("database down") if len(failed) < 4 else LeaseLost("late")
    st.heartbeat = flaky
    assert real is not None
    ticks = []

    def tick(_now):
        ticks.append(1)
        if len(ticks) == 3:
            raise RuntimeError("tick failed")
        if len(ticks) == 10:
            st.enqueue("paper_step", {}, "p")
    orch = Orchestrator(st, {"slow": slow, "paper_step": lambda _t: paper.set() or HandlerResult()}, concurrency=2,
                        lease_seconds=2)
    st.enqueue("slow", {}, "s", max_attempts=1)
    th = threading.Thread(target=orch.run_forever, kwargs={"poll_seconds": 0.1, "tick": tick})
    th.start()
    try:
        assert paper.wait(4)                             # the loop outlived the tick error while `slow` was running
        time.sleep(3)
    finally:
        orch.stop()
        th.join(15)
    assert max(peak) == 1 and len(failed) >= 2


# ---- 7. LLM timeouts count against the caps ------------------------------------------------------------------------
class _Raising:
    def __init__(self, exc):
        self.exc, self.calls = exc, 0

    def create(self, **_kw):
        self.calls += 1
        raise self.exc


def _provider(exc):
    m = _Raising(exc)
    return AnthropicProvider(client=type("C", (), {"messages": m})()), m


def _gateway(sf, provider):
    budgets = {"daily_usd": 2.0, "monthly_usd": 30.0, "per_agent_daily_tokens": {"default": 10**9}}
    return LLMGateway(policy(budgets=budgets), provider, sf, runtime_enabled=True, sleep=lambda _s: None)


def test_timed_out_requests_are_charged_at_worst_case_and_stop_at_the_cap(tmp_path):
    import anthropic
    sf = make_session_factory(f"sqlite:///{tmp_path / 'l.db'}")
    provider, m = _provider(anthropic.APITimeoutError(request=httpx.Request("POST", "https://x")))
    gw = _gateway(sf, provider)
    cap = gw.p.budgets["daily_usd"]
    for i in range(1000):
        try:
            gw.run(agent="alpha_discovery", tier="reasoning", instructions="i", task=f"t{i}", schema=Answer)
        except BudgetExceeded:
            break
        except Exception:  # noqa: BLE001, S110 - outage after the bounded retries
            pass
    else:
        pytest.fail("timeouts never reached a cap")
    with sf() as s:
        charged = s.query(UsageRow).filter(UsageRow.status == "transient_error", UsageRow.cost_usd > 0).count()
    assert charged == m.calls and 0 < gw.usage_summary()["today_usd"] <= cap


def test_a_connection_that_was_never_established_is_not_charged(tmp_path):
    """Real SDK client against a closed local port (no network, no credential)."""
    import anthropic
    sf = make_session_factory(f"sqlite:///{tmp_path / 'l.db'}")
    client = anthropic.Anthropic(api_key="not-a-key", base_url="http://127.0.0.1:9", max_retries=0, timeout=5)
    gw = _gateway(sf, AnthropicProvider(client=client))
    with pytest.raises(LLMUnavailable, match="APIConnectionError"):
        gw.run(agent="alpha_discovery", tier="reasoning", instructions="i", task="t", schema=Answer)
    assert gw.usage_summary()["today_usd"] == 0


# ---- 9. kill switch ------------------------------------------------------------------------------------------------
def test_a_rejected_release_never_changes_the_in_memory_mode(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'k.db'}")
    ks = PersistentKillSwitch(sf, "paper:test", verifier=OwnerVerifier(REPO_ROOT / "config", sf))
    ks.engage(Mode.HALT_NEW_ORDERS, "test", "test")
    with pytest.raises(OwnerAuthError):
        ks.release("owner", "x", owner_token="not-a-token")
    assert ks.mode is Mode.HALT_NEW_ORDERS
    assert np.array_equal([e["mode"] for e in ks.events()], ["HALT_NEW_ORDERS"])
