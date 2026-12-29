"""Study protocol v2: panel, portfolio backtester, statistics and preregistration. All data here are SYNTHETIC."""
import math
import shutil

import numpy as np
import pandas as pd
import pytest

from aiq.backtesting.costs import CostModel
from aiq.backtesting.portfolio import run_portfolio
from aiq.config import load_yaml
from aiq.market_data import binance_vision as bv
from aiq.market_data import panel as pn
from aiq.orchestration.orchestrator import HandlerResult
from aiq.research import portfolio_study as ps
from tests.conftest import REPO

CFG = ps.StudyConfig(**load_yaml(REPO / "config" / "study_v2.yaml"))
GATES = load_yaml(REPO / "config" / "validation.yaml")
DATA = CFG.data
FREE = CostModel(fee_bps=0, half_spread_bps=0, slippage_bps=0)


def bars(close, start="2019-01-01", qv=1e8):
    close = np.asarray(close, float)
    idx = pd.date_range(start, periods=len(close), freq="1D", tz="UTC", name="ts")
    return pd.DataFrame({"open": np.r_[close[0], close[:-1]], "close": close, "quote_volume": qv}, index=idx)


def synthetic_panel(n=40, seed=0, persistence=0.0, cfg=DATA, start="2019-01-01", end="2024-12-31"):
    """Random-walk coins with a common factor. persistence > 0 plants a slow, predictable drift per coin."""
    rng = np.random.default_rng(seed)
    t = len(pd.date_range(start, end, freq="1D"))
    common = rng.normal(0, 0.02, t)
    series = {}
    for k in range(n):
        drift = np.repeat(rng.normal(0, 1, t // 120 + 1), 120)[:t] * persistence
        series[f"C{k:02d}USDT"] = bars(100 * np.exp(np.cumsum(common + drift + rng.normal(0, 0.03, t))), start,
                                       qv=1e15)    # never capacity-limited, however far the planted edge compounds
    return pn.assemble(series, bars(100 * np.exp(np.cumsum(common)), start), cfg)


def frame(panel, rows: dict):
    w = pd.DataFrame(0.0, index=pd.DatetimeIndex(list(rows)), columns=panel.close.columns)
    for d, r in rows.items():
        for k, v in r.items():
            w.loc[d, k] = v
    return w


def small_panel(**coins):
    return pn.assemble({f"{k}USDT": v for k, v in coins.items()}, bars(np.ones(20)), {**DATA, "last_month": "2019-01"})


def ts(s):
    return pd.Timestamp(s, tz="UTC")


def simulate(panel, w, costs=FREE, tolerance=0.0, haircut=0.1, part=1.0, end="2019-01-20"):
    return run_portfolio(panel, w, ts("2019-01-01"), ts(end), costs, 1000.0, part, tolerance, haircut)


# ------------------------------------------------------------------------------------------------ panel
def test_symbol_filter_drops_leveraged_pegged_and_used_assets_but_keeps_lookalikes():
    listed = ["BTCUSDT", "ETHUSDT", "USDCUSDT", "WBTCUSDT", "BTCUPUSDT", "BTCDOWNUSDT", "BULLUSDT", "BEARUSDT",
              "ETHBULLUSDT", "ETHBEARUSDT", "JUPUSDT", "SYRUPUSDT", "LUNAUSDT", "ADABTC"]
    assert pn.tradable_symbols(listed, DATA) == ["JUPUSDT", "LUNAUSDT", "SYRUPUSDT"]


def test_relisting_and_redenomination_start_a_new_instrument():
    crash = bars([100, 90, 1, 0.0001])                    # a real crash trades through: opens follow closes
    assert len(pn.split_instruments(crash, 2, 1.5)) == 1
    relisted = pd.concat([crash, bars([9, 9.5], start="2019-01-15")])
    assert [len(s) for s in pn.split_instruments(relisted, 2, 1.5)] == [4, 2]
    swap = pd.concat([bars([1, 1.1]), bars([1100, 1200], start="2019-01-03")])
    assert [len(s) for s in pn.split_instruments(swap, 2, 1.5)] == [2, 2]
    short_gap = pd.concat([bars([10, 10]), bars([10, 10], start="2019-01-05")])
    assert len(pn.split_instruments(short_gap, 2, 1.5)) == 1
    p = pn.assemble({"LUNAUSDT": relisted}, bars(np.ones(20)), {**DATA, "last_month": "2019-01"})
    assert list(p.close.columns) == ["LUNA#1", "LUNA#2"]


def test_panel_refuses_holdout_bars():
    with pytest.raises(bv.DataIntegrityError, match="holdout"):
        pn.assemble({"AUSDT": bars(np.ones(10), start="2024-12-28")}, bars(np.ones(5), start="2024-12-01"), DATA)
    with pytest.raises(bv.DataIntegrityError, match="holdout"):
        pn.assemble({"AUSDT": bars(np.ones(5), start="2024-12-01")}, bars(np.ones(10), start="2024-12-28"), DATA)


def test_no_configuration_can_reach_the_holdout(tmp_path, monkeypatch):
    monkeypatch.setattr(bv, "list_symbols", lambda *a: pytest.fail("downloaded before the check"))
    with pytest.raises(bv.DataIntegrityError, match="holdout"):
        pn.build_panel(tmp_path, {**DATA, "last_month": "2025-06"})


def test_negative_base_volume_does_not_drop_a_pair(tmp_path, monkeypatch):
    (tmp_path / "raw" / bv.SOURCE_ID).mkdir(parents=True)
    for s in ("BTTUSDT", "BADUSDT", "BTCUSDT"):
        d = tmp_path / "raw" / bv.SOURCE_ID / s / "1d"
        d.mkdir(parents=True)
        (d / f"{s}-1d-2019-01.zip").touch()

    def parse(path):
        df = bars(np.full(20, 10.0)).assign(high=10.0, low=10.0, volume=1.0)
        df.loc[df.index[3], "volume" if "BTT" in path.name else "close"] = -5.0 if "BTC" not in path.name else 10.0
        return df
    monkeypatch.setattr(bv, "parse_archive", parse)
    m = pn.build_panel(tmp_path, {**DATA, "last_month": "2019-01"}, download=False)
    assert m["instruments"] == 1 and list(m["left_out"]) == ["BADUSDT"]
    assert pn.load_panel(tmp_path).build["left_out"].keys() == {"BADUSDT"}


def test_download_never_requests_archives_after_last_month(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(bv, "list_monthly_archives", lambda *a, **k: [
        f"data/spot/monthly/klines/AAAUSDT/1d/AAAUSDT-1d-{m}.zip" for m in ("2024-11", "2024-12", "2025-01")])
    monkeypatch.setattr(bv, "_expected_checksum", lambda c, key, p: __import__("hashlib").sha256(b"x").hexdigest())
    monkeypatch.setattr(bv, "_get", lambda c, url, attempts=4: asked.append(url) or b"x")
    out = bv.download_archives("AAAUSDT", "1d", tmp_path, last_month="2024-12")
    assert [e["file"][-11:-4] for e in out] == ["2024-11", "2024-12"]
    assert not any("2025" in u for u in asked)


def test_symbol_listing_follows_pages(monkeypatch):
    pages = {"": "<IsTruncated>true</IsTruncated><NextMarker>m1</NextMarker><Prefix>data/spot/monthly/klines/</Prefix>"
                 "<Prefix>data/spot/monthly/klines/AAAUSDT/</Prefix>",
             "m1": "<IsTruncated>false</IsTruncated><Prefix>data/spot/monthly/klines/BBBUSDT/</Prefix>"
                   "<Prefix>data/spot/monthly/klines/BBBBTC/</Prefix>"}
    monkeypatch.setattr(bv, "_get", lambda c, url, attempts=4: pages[url.rsplit("marker=", 1)[1]].encode())
    assert bv.list_symbols(client=object()) == ["AAAUSDT", "BBBUSDT"]


# ------------------------------------------------------------------------------------------------ backtester
def test_weights_fill_at_next_open_and_cash_is_conserved():
    p = small_panel(A=bars([10, 10, 20, 40, 40] + [40] * 15), B=bars([5.0] * 20))
    res = simulate(p, frame(p, {ts("2019-01-02"): {"A#1": 0.5}, ts("2019-01-04"): {}}))
    # bought at the open of 01-03 (10): 50 units; sold at the open of 01-05 (40)
    assert res.equity[ts("2019-01-02")] == 1000
    assert res.equity[ts("2019-01-03")] == pytest.approx(500 + 50 * 20)
    assert res.equity.iloc[-1] == pytest.approx(500 + 50 * 40)
    assert res.episodes[["instrument", "pnl", "open"]].values.tolist() == [["A#1", pytest.approx(1500), False]]


def test_costs_reduce_equity_by_the_traded_notional():
    p = small_panel(A=bars([10.0] * 20))
    res = simulate(p, frame(p, {ts("2019-01-02"): {"A#1": 0.5}, ts("2019-01-04"): {}}),
                   CostModel(fee_bps=10, half_spread_bps=5, slippage_bps=10))
    up, down = 1.0015 * 1.001, 0.9985 * 0.999
    assert res.equity.iloc[-1] == pytest.approx(1000 - 500 * (up - down))
    assert res.costs == pytest.approx(500 * (up - down))
    assert res.episodes["pnl"].iloc[0] == pytest.approx(-500 * (up - down))


def test_full_investment_never_borrows():
    p = small_panel(A=bars([10.0] * 20), B=bars([10.0] * 20))
    res = simulate(p, frame(p, {ts("2019-01-02"): {"A#1": 0.6, "B#1": 0.4}}), CostModel())
    assert res.exposure.max() <= 1.0 + 1e-12 and res.exposure.iloc[-1] == pytest.approx(1.0)


def test_delisted_holding_is_sold_with_a_haircut_and_the_window_end_is_not_a_delisting():
    p = small_panel(A=bars([10.0] * 8), B=bars([10.0] * 31))
    res = simulate(p, frame(p, {ts("2019-01-02"): {"A#1": 0.5, "B#1": 0.5}}), end="2019-01-31")
    assert res.forced_exits == 1
    assert res.equity.iloc[-1] == pytest.approx(500 + 500 * 0.9)
    assert res.episodes.set_index("instrument")["open"].to_dict() == {"A#1": False, "B#1": True}


def test_participation_cap_and_invalid_weights():
    p = small_panel(A=bars([10.0] * 20, qv=1000))
    w = frame(p, {ts("2019-01-02"): {"A#1": 0.5}})
    assert simulate(p, w, part=0.1).exposure.iloc[-1] == pytest.approx(0.1)
    for bad in (1.2, -0.1, np.nan):
        with pytest.raises(ValueError, match="weights"):
            simulate(p, frame(p, {ts("2019-01-02"): {"A#1": bad}}))


def test_participation_uses_the_previous_days_volume():
    a = bars([10.0] * 20, qv=1000)
    a.loc[ts("2019-01-03"), "quote_volume"] = 1e9            # the fill day itself: unknown at its open
    p = small_panel(A=a)
    assert simulate(p, frame(p, {ts("2019-01-02"): {"A#1": 0.5}}), part=0.1).exposure.iloc[-1] == pytest.approx(0.1)


def test_small_entries_and_small_derisking_are_traded():
    p = small_panel(**{f"C{k}": bars([10.0] * 20) for k in range(30)})
    first = {c: 0.030 for c in p.close.columns}
    res = simulate(p, frame(p, {ts("2019-01-02"): {c: 0.008 for c in first}}), tolerance=0.1)
    assert res.exposure.iloc[-1] == pytest.approx(0.24)
    res = simulate(p, frame(p, {ts("2019-01-02"): first, ts("2019-01-06"): {c: 0.022 for c in first}}), tolerance=0.1)
    assert res.exposure.iloc[-1] == pytest.approx(0.66)
    res = simulate(p, frame(p, {ts("2019-01-02"): first, ts("2019-01-06"): {c: 0.0285 for c in first}}), tolerance=0.1)
    assert res.exposure.iloc[-1] == pytest.approx(0.90)     # within 10 % of the target: left alone


def test_reweighting_without_closing_still_counts_as_profit():
    """v1 metrics give a strategy that never fully closes a profit factor of 0; v2 marks open episodes to market."""
    p = small_panel(A=bars(10 * 1.05 ** np.arange(20)))
    res = simulate(p, frame(p, {ts("2019-01-02"): {"A#1": 0.5}, ts("2019-01-06"): {"A#1": 0.3}}))
    assert res.episodes["open"].tolist() == [True]
    assert res.episodes["pnl"].sum() == pytest.approx(res.equity.iloc[-1] - 1000)
    assert ps._metrics(res)["profit_factor"] == math.inf


# ------------------------------------------------------------------------------------------------ signals + statistics
@pytest.fixture(scope="module")
def noise():
    return synthetic_panel()


def test_every_rule_is_causal_long_only_and_unleveraged(noise):
    sig = ps.Signals(noise, CFG)
    for h in CFG.hypotheses:
        w = ps.target_weights(noise, CFG, h, sig=sig)
        assert (w.to_numpy() >= 0).all() and w.sum(axis=1).max() <= 1 + 1e-9 and w.sum(axis=1).max() > 0, h.id
        assert ps.check_causal(noise, CFG, h, w, cuts=4)["passed"], h.id


def test_causality_check_catches_a_leak(noise, monkeypatch):
    monkeypatch.setitem(ps.RULES, "xs_momentum", lambda sig, p: ps._top(
        sig.at(sig.filled.shift(-5) / sig.filled), sig.at(sig.members), p["fraction"]))
    h = CFG.hypotheses[0]
    assert not ps.check_causal(noise, CFG, h, ps.target_weights(noise, CFG, h), cuts=4)["passed"]


def test_universe_is_point_in_time_and_empty_when_thin():
    young = {f"C{k:02d}USDT": bars(np.full(400, 10.0)) for k in range(12)}
    young["NEWUSDT"] = bars(np.full(200, 10.0), start="2019-07-20", qv=1e12)
    young["TINYUSDT"] = bars(np.full(400, 10.0), qv=1e3)
    p = pn.assemble(young, bars(np.ones(400)), {**DATA, "last_month": "2020-02"})
    m = ps.Signals(p, CFG).members
    assert not m["TINY#1"].any()
    assert m["NEW#1"].idxmax() == ts("2019-07-20") + pd.Timedelta(days=CFG.universe.min_age_days - 1)
    few = pn.assemble({k: v for k, v in list(young.items())[:5]}, bars(np.ones(400)), {**DATA, "last_month": "2020-02"})
    assert not ps.Signals(few, CFG).members.to_numpy().any()


def test_vol_scaling_never_levers_up(noise):
    sig = ps.Signals(noise, CFG)
    eq = ps._equal_weight(sig)
    assert (ps._scale_to_vol(sig, eq, 30, 99.0).loc["2019-07":] <= eq.loc["2019-07":] + 1e-12).to_numpy().all()
    low = ps._scale_to_vol(sig, eq, 30, 0.1).loc["2020"].sum(axis=1)
    assert 0 < low.max() < 0.6


def test_hac_alpha_recovers_a_planted_alpha_and_ignores_beta():
    rng = np.random.default_rng(3)
    f = rng.normal(0.001, 0.03, (4000, 2))
    y = f @ [0.5, 0.3] + rng.normal(0, 0.01, 4000)
    assert abs(ps.hac_alpha(y, f, 10)["t"]) < 3
    a = ps.hac_alpha(y + 0.001, f, 10)
    assert a["alpha_ann"] == pytest.approx(0.365, abs=0.15) and a["p"] < 1e-4
    assert a["betas"] == pytest.approx([0.5, 0.3], abs=0.02)


def test_holm_and_alpha_spending():
    assert ps.holm({"a": 0.001, "b": 0.02, "c": 0.04}, 0.05) == {"a": True, "b": True, "c": True}
    assert ps.holm({"a": 0.001, "b": 0.03, "c": 0.04}, 0.05) == {"a": True, "b": False, "c": False}
    assert sum(ps.study_alpha(0.05, j) for j in range(1, 100_000)) <= 0.05


def test_noise_is_rejected_and_a_planted_edge_passes(noise):
    out = ps.evaluate(noise, CFG, GATES)
    assert out["output"] == "NO TRADE"
    assert all(v["verdict"] == "REJECTED" for v in out["hypotheses"].values())
    strong = ps.evaluate(synthetic_panel(persistence=0.006, seed=5), CFG, GATES)
    mom = strong["hypotheses"]["xs_momentum"]
    assert mom["failed_hard"] == [], mom["metrics"]
    more = ps.evaluate(noise, CFG, GATES, n_hypotheses_ever=600)["hypotheses"]
    assert all(more[k]["deflated_sharpe"] <= v["deflated_sharpe"] for k, v in out["hypotheses"].items())


def test_the_weakest_parameter_decides_stability(noise, monkeypatch):
    """Both lookback variants lose, all other variants equal the base: the share is 0, not 4 of 6."""
    trend = next(h for h in CFG.hypotheses if h.id == "trend_vol_target")
    cfg = CFG.model_copy(update={"hypotheses": [trend]})
    seen = []
    monkeypatch.setitem(ps.RULES, "trend_vol_target", lambda sig, p: seen.append(p) or ps._equal_weight(sig))
    monkeypatch.setattr(ps, "sharpe", lambda r, ppy: -1.0 if seen[-1]["lookback"] != 28 else 1.0)
    monkeypatch.setattr(ps, "check_causal", lambda *a: {"passed": True})
    row = ps.evaluate(noise, cfg, GATES)["hypotheses"]["trend_vol_target"]
    assert sorted(len(v) for v in row["neighbour_sharpes"].values()) == [2, 2, 2]
    assert row["neighbour_positive_share"] == 0.0 and "param_stability" in row["failed_hard"]


# ------------------------------------------------------------------------------------------------ preregistration
def later(text, registry, study_id):
    """The first study's configuration under a later id, naming the registrations `registry` holds."""
    from aiq.registry.db import ExperimentRow
    with registry.sf() as s:
        prior = {r.strategy_id[6:]: __import__("json").loads(r.payload)["digest"]
                 for r in s.query(ExperimentRow).filter_by(kind=ps.REGISTERED)}
    return text.replace("study_id: v2-001", f"study_id: {study_id}\nprior_studies: {prior}")


@pytest.fixture
def study(tmp_path, registry):
    shutil.copytree(REPO / "config", tmp_path / "config")
    return ps.Study(registry, tmp_path / "config")


def test_registration_is_mandatory_exact_and_evaluated_once(study, registry, tmp_path, noise, monkeypatch):
    monkeypatch.setattr(ps, "evaluate", lambda p, c, g, o, n, v1: {"ordinal": o, "n": n, "v1": v1})
    with pytest.raises(ps.StudyError, match="not registered"):
        study.run(noise)
    assert study.register(noise)["status"] == "registered"
    assert study.register(noise)["status"] == "already registered"
    path = tmp_path / "config" / "study_v2.yaml"
    good = path.read_text()
    path.write_text(good.replace("lookback: 28, fraction: 0.2}", "lookback: 21, fraction: 0.2}", 1))
    changed = ps.Study(registry, tmp_path / "config")
    with pytest.raises(ps.StudyError, match="differ from the registration"):
        changed.run(noise)
    with pytest.raises(ps.StudyError, match="new study_id"):
        changed.register(noise)
    path.write_text(good.replace("max_open_jump: 1.5", "max_open_jump: 9.9"))
    with pytest.raises(ps.StudyError, match="other data rules"):
        ps.Study(registry, tmp_path / "config").run(noise)
    path.write_text(good)
    with pytest.raises(ps.StudyError, match="differ"):
        study.run(synthetic_panel(n=12, seed=9))                     # other data
    out = study.run(noise)
    assert (out["ordinal"], out["n"], out["holdout_accessed"]) == (1, len(CFG.hypotheses), False)
    with pytest.raises(ps.StudyError, match="already evaluated"):
        study.run(noise)
    path.with_name("study_v2_002.yaml").write_text(later(good, registry, "v2-002"))
    second = ps.Study(registry, tmp_path / "config", "v2-002")
    second.register(noise)
    out = second.run(noise)
    assert (out["ordinal"], out["n"]) == (2, 2 * len(CFG.hypotheses))   # earlier hypotheses stay in the count
    with registry.sf() as s:                                            # two processes: the first record counts
        from aiq.registry.db import ExperimentRow
        assert s.query(ExperimentRow).filter_by(kind=ps.RESULT).count() == 2
    assert registry.verify_ledger()[0] and study.status()["evaluated_at"]


def test_unevaluated_registrations_count_and_a_racing_registration_loses(study, registry, tmp_path, noise, monkeypatch):
    monkeypatch.setattr(ps, "evaluate", lambda p, c, g, o, n, v1: {"ordinal": o, "n": n})
    path = tmp_path / "config" / "study_v2.yaml"
    good = path.read_text()
    study.register(noise)
    path.with_name("study_v2_002.yaml").write_text(later(good, registry, "v2-002"))
    ps.Study(registry, tmp_path / "config", "v2-002").register(noise)
    out = study.run(noise)
    assert (out["ordinal"], out["n"]) == (1, 2 * len(CFG.hypotheses))
    path = path.with_name("study_v2_003.yaml")
    path.write_text(later(good, registry, "v2-003"))
    a = ps.Study(registry, tmp_path / "config", "v2-003")
    path.write_text(path.read_text().replace("lookback: 90", "lookback: 80"))
    b = ps.Study(registry, tmp_path / "config", "v2-003")
    real, calls = b._of, []
    monkeypatch.setattr(b, "_of", lambda kind: real(kind) if calls else calls.append(a.register(noise)))
    with pytest.raises(ps.StudyError, match="another process"):
        b.register(noise)


def test_thresholds_are_part_of_the_registration(study, registry, tmp_path, noise):
    study.register(noise)
    p = tmp_path / "config" / "validation.yaml"
    p.write_text(p.read_text().replace("min_deflated_sharpe: 0.95", "min_deflated_sharpe: 0.50"))
    with pytest.raises(ps.StudyError, match="differ"):
        ps.Study(registry, tmp_path / "config").run(noise)


def test_config_refuses_holdout_unknown_rules_and_too_many_hypotheses():
    raw = load_yaml(REPO / "config" / "study_v2.yaml")
    for change in ({"data": {**raw["data"], "last_month": "2025-01"}},
                   {"evaluation": {**raw["evaluation"], "end": "2025-01-31"}},
                   {"hypotheses": [{**raw["hypotheses"][0], "id": "unknown_rule"}]},
                   {"hypotheses": raw["hypotheses"] * 2}):
        with pytest.raises(ValueError):
            ps.StudyConfig(**{**raw, **change})


# ------------------------------------------------------------------------------------------------ paused search
def test_paused_search_starts_no_cycle_and_no_ai_run(tmp_path, registry):
    from aiq.research.ai_engine import AIResearchEngine
    from aiq.research.loop import HistoricalSearch, LoopConfig, ResearchLoop
    raw = load_yaml(REPO / "config" / "research_loop.yaml")
    assert LoopConfig(**raw).historical_search.paused          # the shipped configuration
    for cls, method in ((ResearchLoop, "research_cycle"), (AIResearchEngine, "ai_research_cycle")):
        obj = cls.__new__(cls)                                 # no store, LLM or clock: the switch is checked first
        obj.cfg = LoopConfig(**raw) if cls is ResearchLoop else type("C", (), {"enabled": True})()
        obj.historical_search = HistoricalSearch(paused=True, reason="test")
        obj.clock = lambda: None
        res = getattr(obj, method)(None)
        assert isinstance(res, HandlerResult) and "paused" in str(res)


def test_paused_search_blocks_the_manual_v1_validation_commands(tmp_path, monkeypatch, capsys):
    from aiq.cli import main
    from aiq.research.loop import search_pause
    monkeypatch.setenv("AIQ_DATABASE_URL", f"sqlite:///{tmp_path / 'x.db'}")
    monkeypatch.setenv("AIQ_DATA_DIR", str(tmp_path))
    assert main(["research"]) == 1 and main(["ml", "study"]) == 1
    assert capsys.readouterr().out.count("paused") == 2
    shutil.copytree(REPO / "config", tmp_path / "config")
    p = tmp_path / "config" / "research_loop.yaml"
    p.write_text(p.read_text().replace("paused: true", "paused: false"))
    assert search_pause(tmp_path / "config") is None


# ------------------------------------------------------------------------------------------------ v2-002: flow and funding
RAW2, CFG2 = ps.load_study(REPO / "config", "v2-002")


def extras_panel(n=40, seed=0, flow_edge=0.0, funding_edge=0.0):
    """SYNTHETIC coins with order flow and funding; an edge makes a coin's slow drift visible in one of them."""
    rng = np.random.default_rng(seed)
    t = len(pd.date_range("2019-01-01", "2024-12-31", freq="1D"))
    common = rng.normal(0, 0.02, t)

    def slow():
        return np.repeat(rng.normal(0, 1, t // 120 + 1), 120)[:t]
    series = {}
    for k in range(n):
        a, b = slow(), slow()
        df = bars(100 * np.exp(np.cumsum(common + a * flow_edge - b * funding_edge + rng.normal(0, 0.03, t))), qv=1e15)
        df["taker_buy_quote"] = df["quote_volume"] * np.clip(0.5 + 0.02 * a + rng.normal(0, 0.02, t), 0, 1)
        df["funding"] = 0.0003 + 0.0002 * b + rng.normal(0, 0.0002, t)
        if k % 5 == 0:
            df["funding"] = np.nan                                # no perpetual
        series[f"C{k:02d}USDT"] = df
    return pn.assemble(series, bars(100 * np.exp(np.cumsum(common))), CFG2.data)


@pytest.fixture(scope="module")
def noise2():
    return extras_panel()


def test_v2_002_shares_everything_but_the_declared_changes_with_v2_001():
    raw1 = load_yaml(REPO / "config" / "study_v2.yaml")
    assert {k: v for k, v in RAW2["data"].items() if k != "extras"} == raw1["data"]
    assert {**RAW2["universe"], "top_n": 30} == raw1["universe"]
    for k in ("execution", "statistics", "cost_stress_multipliers", "protocol_version"):
        assert RAW2[k] == raw1[k]


def test_perpetual_names_map_to_their_coin():
    names = ("SOLUSDT", "1000SHIBUSDT", "1000000MOGUSDT", "1MBABYDOGEUSDT", "LUNA2USDT", "1INCHUSDT")
    assert [pn.perp_base(s, "USDT") for s in names] == ["SOL", "SHIB", "MOG", "BABYDOGE", "LUNA", "1INCH"]
    assert [pn.perp_base(s, "USDT") for s in ("DODOXUSDT", "RAYSOLUSDT")] == ["DODO", "RAY"]
    assert pn.perp_base("1000SATSUSDT", "USDT", {"1000SATSUSDT"}) == "1000SATS"


def test_daily_funding_counts_a_rate_on_the_day_it_settles():
    r = pd.Series([0.1, 0.2, 0.4, 0.8], index=pd.to_datetime(
        ["2021-05-01 00:00:00.002", "2021-05-01 08:00", "2021-05-01 16:00", "2021-05-02 00:00"], utc=True, format="ISO8601"))
    vol = pd.Series([5.0, 5.0], index=pd.date_range("2021-05-01", periods=2, tz="UTC"))
    assert pn.daily_funding(r, vol).tolist() == pytest.approx([0.7, 0.8])
    assert pn.daily_funding(r, vol * [1, 0]).index.tolist() == [ts("2021-05-01")]     # closed contract: placeholder rate
    late = pd.Series(0.1, index=pd.date_range("2021-05-01 08:00", periods=9, tz="UTC"))
    assert pn.daily_funding(late, vol.iloc[:1]).index[-1] == ts("2021-05-06")            # a hole of up to 5 days is bridged
    assert pn.daily_funding(late, vol.iloc[1:]).index[0] == ts("2021-05-02")             # never backwards in time
    assert pn.daily_funding(late, vol.iloc[:0]).empty
    with pytest.raises(bv.DataIntegrityError):
        pn.daily_funding(pd.concat([r, r]), vol)


def test_archives_are_parsed_with_flow_and_funding(tmp_path):
    import zipfile
    f = tmp_path / "SOLUSDT-fundingRate-2021-05.zip"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("a.csv", "calc_time,funding_interval_hours,last_funding_rate\n1619827200002,8,0.0005\n")
    s = bv.parse_funding(f)
    assert s.tolist() == [0.0005] and s.index[0].floor("s") == ts("2021-05-01")
    k = tmp_path / "SOLUSDT-1d-2021-05.zip"
    with zipfile.ZipFile(k, "w") as z:
        z.writestr("a.csv", "1619827200000,1,2,1,2,10,1619913599999,100,5,6,60,0\n")
    assert "taker_buy_quote" not in bv.parse_archive(k)
    assert bv.parse_archive(k, taker_buy=True)["taker_buy_quote"].tolist() == [60.0]


def test_extras_keep_their_dates_and_are_part_of_the_dataset_id(tmp_path, monkeypatch):
    """Every day has its own value, so a shift by one day anywhere between archive and panel is caught."""
    spot = {"AAAUSDT": 0, "BBBUSDT": 100, "BTCUSDT": 200}
    perps = {"AAAUSDT": (0, 10), "1000BBBUSDT": (0, 4), "BBBUSDT": (3, 10)}          # BBB: two contracts, days they traded
    for sym, kinds in [(s, ("1d",)) for s in spot] + [(p, (bv.FUNDING, bv.PERP_BARS)) for p in perps]:
        for kind in kinds:
            d = tmp_path / "raw" / bv.SOURCE_ID / sym / kind
            d.mkdir(parents=True, exist_ok=True)
            for month in ("2019-01", "2025-01"):                     # 2025 is sealed: ignored even if it is on disk
                (d / f"{sym}-{month}.zip").touch()
    scale = {"v": 1.0}

    def parse(path, taker_buy=False):
        assert "2025" not in path.name
        sym, n = path.parts[-3], np.arange(20)
        if path.parts[-2] == bv.PERP_BARS:
            lo, hi = perps[sym]
            return bars(np.full(20, 10.0), qv=np.where((n >= lo) & (n < hi), 1.0, 0.0))
        df = bars(np.full(20, 10.0)).assign(high=10.0, low=10.0, volume=1.0)
        if sym == "AAAUSDT":
            df = df.drop(df.index[4:8])                              # relisted after a gap: a second instrument
        return df.assign(taker_buy_quote=(spot[sym] + n + 1.0)[(df.index - df.index[0]).days]) if taker_buy else df

    def funding(path):
        assert "2025" not in path.name
        idx = pd.date_range("2019-01-01", periods=20, tz="UTC") + pd.Timedelta("8h")
        return pd.Series(scale["v"] * (np.arange(20) + 1 + 1000 * (path.parts[-3] == "BBBUSDT")), index=idx)
    monkeypatch.setattr(bv, "parse_archive", parse)
    monkeypatch.setattr(bv, "parse_funding", funding)
    cfg = {**CFG2.data, "last_month": "2019-01"}
    m = pn.build_panel(tmp_path, cfg, download=False, name="x")
    p = pn.load_panel(tmp_path, "x")

    def days(frame, col):
        return {d.day: v for d, v in frame[col].dropna().items()}
    f, b = p.extra["funding"], p.extra["taker_buy_quote"]
    assert days(f, "AAA#1") == {1: 1, 2: 2, 3: 3, 4: 4} and days(f, "AAA#2") == {9: 9, 10: 10}
    # the first contract with trades counts; the other one fills only the days the first did not trade
    assert days(f, "BBB#1") == {1: 1, 2: 2, 3: 3, 4: 4} | {d: 1000 + d for d in range(5, 11)}
    assert days(b, "AAA#1") == {1: 1, 2: 2, 3: 3, 4: 4} and days(b, "BBB#1") == {d: 100 + d for d in range(1, 21)}
    assert m["perpetuals"]["AAAUSDT"]["untraded_days_dropped"] == 10 and p.build["perpetuals"] == m["perpetuals"]
    assert p.until(ts("2019-01-04")).extra["funding"].index[-1] == ts("2019-01-04")
    scale["v"] = 2.0
    assert pn.build_panel(tmp_path, cfg, download=False, name="x")["dataset_id"] != m["dataset_id"]


def test_new_rules_are_causal_long_only_and_skip_coins_without_data(noise2):
    sig = ps.Signals(noise2, CFG2)
    for h in CFG2.hypotheses:
        w = ps.target_weights(noise2, CFG2, h, sig=sig)
        assert (w.to_numpy() >= 0).all() and 0 < w.sum(axis=1).max() <= 1 + 1e-9, h.id
        assert ps.check_causal(noise2, CFG2, h, w, cuts=4)["passed"], h.id
    low = ps.target_weights(noise2, CFG2, CFG2.hypotheses[1], sig=sig)
    assert not low[[c for c in low if noise2.extra["funding"][c].isna().all()]].to_numpy().any()


def test_flow_and_funding_directions_and_guards(noise2):
    sig = ps.Signals(noise2, CFG2)
    day, m = ts("2022-01-02"), sig.members.loc[ts("2022-01-02")]
    order, low, crowd = CFG2.hypotheses
    held = ps.target_weights(noise2, CFG2, order, sig=sig).loc[day] > 0
    assert sig.flow(28).loc[day][held].min() >= sig.flow(28).loc[day][m & ~held].max()
    held = ps.target_weights(noise2, CFG2, low, sig=sig).loc[day] > 0
    assert sig.carry(28).loc[day][held].max() <= sig.carry(28).loc[day][m & ~held].min()
    hot = pn.Panel(noise2.open, noise2.close, noise2.quote_volume, noise2.benchmark, "x", noise2.build,
                   {**noise2.extra, "funding": noise2.extra["funding"] + 0.001})
    assert ps.target_weights(noise2, CFG2, crowd).loc[day].sum() == pytest.approx(1)
    assert ps.target_weights(hot, CFG2, crowd).loc[day].sum() == 0
    few = noise2.extra["funding"].copy()
    few.iloc[:, 5:] = np.nan                                       # 4 coins with data are too few to judge
    thin = pn.Panel(noise2.open, noise2.close, noise2.quote_volume, noise2.benchmark, "x", noise2.build,
                    {**noise2.extra, "funding": few})
    for h in (low, crowd):
        assert not ps.target_weights(thin, CFG2, h).to_numpy().any()
    bad = noise2.extra["taker_buy_quote"].copy()
    bad.loc[day, "C01#1"] = 1e18                                   # more bought than traded: that day is ignored
    odd = pn.Panel(noise2.open, noise2.close, noise2.quote_volume, noise2.benchmark, "x", noise2.build,
                   {**noise2.extra, "taker_buy_quote": bad})
    assert -1 <= ps.Signals(odd, CFG2).flow(28).loc[day, "C01#1"] <= 1


def test_v2_002_rejects_noise_and_finds_planted_edges(noise2):
    args = (CFG2, GATES, 2, 9)
    out = ps.evaluate(noise2, *args)
    assert out["output"] == "NO TRADE" and out["study_alpha"] == pytest.approx(0.0076, abs=1e-4)
    good = ps.evaluate(extras_panel(seed=5, flow_edge=0.006, funding_edge=0.006), *args)["hypotheses"]
    assert good["order_flow"]["failed_hard"] == [] and good["low_funding"]["failed_hard"] == []


def test_a_later_study_needs_the_ledger_of_the_earlier_ones(tmp_path, registry, noise2, monkeypatch):
    monkeypatch.setattr(ps, "evaluate", lambda p, c, g, o, n, v1: {"ordinal": o, "n": n})
    with pytest.raises(ps.StudyError, match="does not hold the registration of v2-001"):
        ps.Study(registry, REPO / "config", "v2-002").register(noise2)        # empty ledger: the gates would be easier
    ps.Study(registry, REPO / "config").register(synthetic_panel(n=12))       # another v2-001 than the pinned one
    with pytest.raises(ps.StudyError, match="does not hold"):
        ps.Study(registry, REPO / "config", "v2-002").register(noise2)
    text = (REPO / "config" / "study_v2_002.yaml").read_text()
    shutil.copy(REPO / "config" / "validation.yaml", tmp_path)
    pinned = RAW2["prior_studies"]["v2-001"]
    mine = later("study_id: v2-001", registry, "v2-002").split("'")[3]
    (tmp_path / "study_v2_002.yaml").write_text(text.replace(pinned, mine))
    s = ps.Study(registry, tmp_path, "v2-002")
    reg = s.register(noise2)
    assert (reg["ordinal"], reg["n_hypotheses_ever"]) == (2, 9) and reg["study_alpha"] == pytest.approx(0.0076, abs=1e-4)
    out = s.run(noise2)
    assert (out["ordinal"], out["n"]) == (2, 9)
    with pytest.raises(ValueError, match="earlier study"):
        ps.StudyConfig(**{k: v for k, v in RAW2.items() if k != "prior_studies"})


def test_studies_are_selected_by_id_and_need_their_data(tmp_path, monkeypatch, capsys):
    with pytest.raises(ps.StudyError, match="invalid"):
        ps.load_study(REPO / "config", "../x")
    with pytest.raises(ps.StudyError, match="no configuration"):
        ps.load_study(REPO / "config", "v2-999")
    shutil.copy(REPO / "config" / "study_v2.yaml", tmp_path / "study_v2_003.yaml")
    with pytest.raises(ps.StudyError, match="describes v2-001"):
        ps.load_study(tmp_path, "v2-003")
    with pytest.raises(ValueError, match="extras lacks"):
        ps.StudyConfig(**{**RAW2, "data": {k: v for k, v in RAW2["data"].items() if k != "extras"}})
    from aiq.cli import main
    monkeypatch.setenv("AIQ_DATABASE_URL", f"sqlite:///{tmp_path / 'x.db'}")
    assert main(["study", "status", "--study", "v2-999"]) == 1 and "no configuration" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------------ v2-003: US industries
RAW3, CFG3 = ps.load_study(REPO / "config", "v2-003")


def industry_panel(seed=0, edge=0.0, stale=0.0, trend=0.0):
    """SYNTHETIC weekday returns in percent, in the shape of the French files. Industries differ in beta and volatility and the
    market has calm and wild years. edge: slow, predictable drift per industry. trend: slow drift of the whole market.
    stale: share of a day's return that the calmest industry reports a day late (none for the wildest)."""
    from aiq.market_data import french
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("1969-07-01", "2024-12-31", tz="UTC", name="ts")
    t = len(days)
    wild = np.repeat(np.exp(rng.normal(-0.1, 0.45, t // 250 + 1)), 250)[:t]
    market = 0.028 + trend * np.repeat(rng.normal(0, 1, t // 500 + 1), 500)[:t] + rng.normal(0, 1.0, t) * wild
    drift = np.repeat(rng.normal(0, 1, (t // 750 + 1, 49)), 750, axis=0)[:t] * edge
    own = rng.permutation(np.linspace(0.4, 1.2, 49))
    true = market[:, None] * rng.uniform(0.7, 1.3, 49) + drift + rng.normal(0, 1, (t, 49)) * own
    late = stale * (own.max() - own) / (own.max() - own.min())
    seen = true * (1 - late) + np.vstack([np.zeros(49), true[:-1]]) * late
    rf = np.full(t, 0.018)
    ind = pd.DataFrame(seen + rf[:, None], index=days, columns=[f"I{k:02d}" for k in range(49)])
    return french.to_panel(ind, pd.DataFrame({"Mkt-RF": market, "RF": rf}, index=days), CFG3.data)


@pytest.fixture(scope="module")
def industries():
    return industry_panel()


def french_zip(tmp_path, days=("19690701", "19690702", "20241231"), header="Average Value Weighted Returns -- Daily"):
    import io
    import zipfile
    body = "\r\n".join(["intro, with commas", "", f"  {header}", ",Agric,Food ",
                        *(f"{d},   1.00, {('-99.99', '-2.00', '-999')[i]}" for i, d in enumerate(days)), "",
                        "  Average Equal Weighted Returns -- Daily", ",Agric,Food ", *(f"{d},9,9" for d in days), "Copyright"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", body)
    return buf.getvalue()


def test_french_file_is_parsed_by_section_with_missing_values(tmp_path):
    from aiq.market_data import french
    df = french.parse_daily(french_zip(tmp_path), "Average Value Weighted Returns -- Daily")
    assert list(df.columns) == ["Agric", "Food"] and len(df) == 3 and df.index[0] == ts("1969-07-01")
    assert df["Agric"].tolist() == [1, 1, 1] and np.isnan(df.iloc[0, 1]) and np.isnan(df.iloc[2, 1]) and df.iloc[1, 1] == -2
    with pytest.raises(bv.DataIntegrityError, match="section"):
        french.parse_daily(french_zip(tmp_path), "Something else")


def test_french_panel_holds_excess_returns_and_refuses_the_holdout():
    from aiq.market_data import french
    days = pd.DatetimeIndex(["1969-06-30", "1969-07-01", "1969-07-02"], tz="UTC", name="ts")
    ind = pd.DataFrame({"A": [9.0, 1.0, 2.0]}, index=days)
    fac = pd.DataFrame({"Mkt-RF": [9.0, 0.5, -0.5], "RF": [9.0, 0.1, 0.2]}, index=days)
    p = french.to_panel(ind, fac, CFG3.data)
    assert p.close["A"].tolist() == pytest.approx([100.9, 100.9 * 1.018]) and p.open.equals(p.close)
    assert p.benchmark["close"].tolist() == pytest.approx([100.5, 100.5 * 0.995])
    late = pd.DatetimeIndex([*days[:2], ts("2025-01-02")], name="ts")
    for bad, match in ((ind.set_axis(late), "holdout"), (ind.iloc[:2], "different days"), (ind * np.nan, "missing"),
                       (ind * 60, "implausible")):
        with pytest.raises(bv.DataIntegrityError, match=match):
            french.to_panel(bad, fac.set_axis(late) if match == "holdout" else fac, CFG3.data)


def test_french_build_accepts_only_the_pinned_files(tmp_path, monkeypatch):
    from aiq.market_data import french
    blobs = {n: n.encode() for n in RAW3["data"]["files"]}
    monkeypatch.setattr(bv, "_get", lambda c, url, attempts=4: blobs[url.rsplit("/", 1)[1]])
    with pytest.raises(bv.DataIntegrityError, match="not the file named"):
        pn.build_panel(tmp_path, CFG3.data, name="s3")
    sha = {n: __import__("hashlib").sha256(b).hexdigest() for n, b in blobs.items()}
    days = pd.bdate_range("1969-07-01", periods=30, tz="UTC", name="ts")
    monkeypatch.setattr(french, "parse_daily", lambda b, section=None, last_day=None: pd.DataFrame(
        {"A": 1.0, "B": 2.0} if section else {"Mkt-RF": 0.5, "RF": 0.1}, index=days))
    cfg = {**CFG3.data, "files": sha}
    m = pn.build_panel(tmp_path, cfg, name="s3")
    assert pn.load_panel(tmp_path, "s3").dataset_id == m["dataset_id"] and m["instruments"] == 2
    monkeypatch.setattr(bv, "_get", lambda *a, **k: pytest.fail("downloaded in offline mode"))
    assert pn.build_panel(tmp_path, cfg, name="s3", download=False)["dataset_id"] == m["dataset_id"]


def test_monthly_decisions_fill_one_trading_day_later(industries):
    sig = ps.Signals(industries, CFG3)
    days = industries.close.index
    assert sig.decisions.tz_localize(None).to_period("M").is_unique
    d = sig.decisions[30]
    i = days.get_loc(d)
    assert days[i - 1].month != d.month
    w = pd.DataFrame(0.0, index=[d], columns=industries.close.columns)
    w.iloc[0, 0] = 1.0
    r = run_portfolio(industries, w, d, days[i + 5], FREE, 1000.0, 1.0, 0.0, 0.1, 252).returns
    own = industries.close.iloc[:, 0].pct_change()
    assert r.loc[days[i + 1]] == 0 and r.loc[days[i + 2]] == pytest.approx(own.loc[days[i + 2]])


def test_industry_rules_are_causal_and_metrics_use_trading_days(industries):
    sig = ps.Signals(industries, CFG3)
    for h in CFG3.hypotheses:
        w = ps.target_weights(industries, CFG3, h, sig=sig)
        assert w.loc["1971":].sum(axis=1).max() <= 1 + 1e-9 and w.loc["1971":].to_numpy().any(), h.id
        assert ps.check_causal(industries, CFG3, h, w, cuts=4)["passed"], h.id
    assert (CFG.ppy, CFG2.ppy, CFG3.ppy, CFG.benchmark, CFG3.benchmark) == (365, 365, 252, "btc", "us_market")


def test_every_reported_number_of_a_stock_study_uses_trading_days(industries, monkeypatch):
    """Recomputed here from the returned series, so 365 instead of 252 in any place is caught."""
    runs = []
    monkeypatch.setattr(ps, "run_portfolio", lambda *a, **k: runs.append(run_portfolio(*a, **k)) or runs[-1])
    cfg = CFG3.model_copy(update={"hypotheses": CFG3.hypotheses[:1]})
    row = ps.evaluate(industries, cfg, GATES, 3, 11)["hypotheses"]["xs_momentum"]
    r, m = runs[0].returns, row["metrics"]

    def ann(x):
        return float(x.mean() / x.std(ddof=1)) * math.sqrt(252)
    assert m["sharpe"] == pytest.approx(ann(r)) and m["ann_vol"] == pytest.approx(r.std(ddof=1) * math.sqrt(252))
    half = ts(CFG3.evaluation["split_half"])
    assert row["halves"] == pytest.approx([ann(r[r.index < half]), ann(r[r.index >= half])])
    sig = ps.Signals(industries, CFG3)
    mk, us = sig.index_ret.loc[r.index], industries.benchmark["close"].pct_change().loc[r.index]
    assert row["benchmarks"]["universe_sharpe"] == pytest.approx(ann(mk))
    assert row["benchmarks"]["us_market_sharpe"] == pytest.approx(ann(us))
    assert row["soft_gates"]["beats_us_market_sharpe"] == (ann(r) > ann(us))
    x = np.column_stack([np.ones(len(r) - 5)] + [f.shift(k).to_numpy()[5:] for k in range(6) for f in (us, mk)])
    beta = np.linalg.lstsq(x, r.to_numpy()[5:], rcond=None)[0]
    assert row["alpha"]["alpha_ann"] == pytest.approx(beta[0] * 252) and len(row["alpha"]["betas"]) == 12
    monthly = (1 + r).groupby(r.index.tz_localize(None).to_period("M")).prod() - 1
    assert m["monthly_sharpe"] == pytest.approx(float(monthly.mean() / monthly.std(ddof=1)) * math.sqrt(12))
    assert m["gate_sharpe"] == min(m["sharpe"], m["monthly_sharpe"])
    assert set(row["cost_stress"]) == {"2.0", "3.0", "5.0", "10.0"} and len(row["alpha_halves"]) == 2
    free = run_portfolio(industries, ps.target_weights(industries, CFG3, CFG3.hypotheses[0]), ts("1971-01-01"), ts("2024-12-31"),
                         FREE, 1000.0, 1.0, 0.1, 0.1, 252)
    slow = run_portfolio(industries, ps.target_weights(industries, CFG3, CFG3.hypotheses[0]), ts("1971-01-01"), ts("2024-12-31"),
                         FREE, 1000.0, 1.0, 0.1, 0.1, 504)
    assert slow.turnover == pytest.approx(2 * free.turnover)
    assert m["turnover_ann"] == pytest.approx(free.turnover, rel=0.05)   # costs change the traded amounts a little
    trend = CFG3.hypotheses[1]
    w = ps.target_weights(industries, CFG3, trend, sig=sig).loc["1971":]
    day = w.index[w.sum(axis=1).between(0.05, 0.95)][10]
    past = (sig.ret.loc[:day].tail(60) @ w.loc[day]).std(ddof=1) * math.sqrt(252)
    assert past == pytest.approx(0.10)


def test_late_reactions_are_not_mistaken_for_alpha_or_sharpe():
    """SYNTHETIC null: the calmest half reacts up to 30 % a day late and has no alpha at all."""
    p = industry_panel(seed=11, stale=0.3)
    ret = p.close.pct_change().iloc[1:]
    calm = ret[ret.std().nsmallest(10).index].mean(axis=1)
    f = np.column_stack([p.benchmark["close"].pct_change().iloc[1:], ret.mean(axis=1)])
    naive, fixed = ps.hac_alpha(calm.to_numpy(), f, 10, 252), ps.hac_alpha(calm.to_numpy()[5:], ps.lagged(f, 5), 10, 252)
    assert naive["t"] - fixed["t"] > 1 and abs(fixed["t"]) < 2.5
    assert ps.lagged(np.arange(8.0).reshape(4, 2), 1).tolist() == [[2, 3, 0, 1], [4, 5, 2, 3], [6, 7, 4, 5]]
    assert ps.monthly_sharpe(calm) < ps.sharpe(calm.to_numpy(), 252)


def test_code_digest_covers_every_data_reader(monkeypatch):
    from pathlib import Path
    base, read = ps.code_digest(), Path.read_text
    for name in ("french.py", "panel.py", "binance_vision.py", "futures.py", "currencies.py", "portfolio.py",
                 "portfolio_study.py"):
        monkeypatch.setattr(Path, "read_text", lambda self, *a, _n=name, **k: read(self, *a, **k) + "#" * (self.name == _n))
        assert ps.code_digest() != base, name


def test_stricter_gates_of_v2_003_decide():
    """The gates must use the stricter numbers, not only report them. SYNTHETIC panels."""
    st = CFG3.statistics
    assert (st["factor_lags"], st["monthly_sharpe"], st["alpha_by_half"]) == (5, True, True)
    rows = ps.evaluate(industry_panel(seed=304, trend=0.1), CFG3, GATES, 3, 11)["hypotheses"]
    trend = rows["trend_vol_target"]
    assert trend["metrics"]["sharpe"] >= 1 > trend["metrics"]["monthly_sharpe"] and not trend["hard_gates"]["sharpe"]
    per_day = {k: v["metrics"]["gate_sharpe"] / math.sqrt(252) for k, v in rows.items()}
    for k, v in rows.items():
        m = v["metrics"]
        var = max(float(np.var(list(per_day.values()), ddof=1)), 1 / m["bars"])
        want = ps.deflated_sharpe(per_day[k], m["bars"], m["skew"], m["kurtosis"], 11, var)
        assert v["deflated_sharpe"] == pytest.approx(want, abs=1e-12)
    for seed, first, second in ((0, True, False), (101, False, True)):   # momentum alpha changes sign between the halves
        row = ps.evaluate(industry_panel(seed=seed), CFG3, GATES, 3, 11)["hypotheses"]["xs_momentum"]
        assert [h["alpha_ann"] > 0 for h in row["alpha_halves"]] == [first, second]
        assert row["hard_gates"]["alpha_second_half"] is second


RAW4, CFG4 = ps.load_study(REPO / "config", "v2-004")


def region_panel(seed=0, edge=0.0, stale=0.0):
    """SYNTHETIC percent returns: 3 regions of 15 portfolios with a world, a region and an own part. edge: slow drift per
    portfolio. stale: share of a day's return that every portfolio reports a day late."""
    from aiq.market_data import french
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("1990-07-02", "2024-12-31", tz="UTC", name="ts")
    t = len(days)
    wild = np.repeat(np.exp(rng.normal(-0.1, 0.45, t // 250 + 1)), 250)[:t]
    world = 0.018 + rng.normal(0, 0.8, t) * wild
    region = np.repeat(rng.normal(0, 0.8, (t, 3)) * wild[:, None], 15, axis=1)
    drift = np.repeat(rng.normal(0, 1, (t // 780 + 1, 45)), 780, axis=0)[:t] * edge
    true = world[:, None] * rng.uniform(0.8, 1.2, 45) + region + drift + rng.normal(0, 1, (t, 45)) * rng.uniform(0.25, 0.6, 45)
    seen = true * (1 - stale) + np.vstack([np.zeros(45), true[:-1]]) * stale
    rf = np.full(t, 0.01)
    names = [f"{r} P{k:02d}" for r in CFG4.data["regions"] for k in range(15)]
    return french.to_panel(pd.DataFrame(seen + rf[:, None], index=days, columns=names),
                           pd.DataFrame({"Mkt-RF": world + region.mean(axis=1), "RF": rf}, index=days), CFG4.data)


def region_zip(days, sizes=("SMALL LoBM", "ME2 BM1", "ME3 BM1", "ME4 BM5", "BIG LoBM", "ME5 BM2"), title=True):
    """Column k returns k/10 percent (equal-weighted table: 9). Rows of the sealed holdout hold text, so reading one raises."""
    import io
    import zipfile

    def rows(value):
        return [f"{d}, " + ", ".join("SEALED" if d > "20241231" else value(k) for k in range(len(sizes))) for d in days]
    head = " ," + ",".join(sizes)
    first = ["  Average Value Weighted Returns -- Daily"] if title else []
    text = ["intro", *first, head, *rows(lambda k: f"{k / 10:.2f}"), "",
            "  Average Equal Weighted Returns -- Daily", head, *rows(lambda k: "9.00")]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "\n".join(text))
    return buf.getvalue()


SEALED_DAYS = ("19900702", "19900703", "20241231", "20250101", "20261030")


def test_regions_never_read_the_sealed_holdout(tmp_path, monkeypatch):
    from aiq.market_data import french
    files = {f: region_zip(SEALED_DAYS) for f in CFG4.data["regions"].values()}
    files[CFG4.data["factors_file"]] = region_zip(SEALED_DAYS, ("Mkt-RF", "SMB", "HML", "RF"), title=False)
    sha = {n: __import__("hashlib").sha256(b).hexdigest() for n, b in files.items()}
    cfg = {**CFG4.data, "portfolios_per_region": 4, "files": sha}
    monkeypatch.setattr(bv, "_get", lambda c, url, attempts=4: files[url.rsplit("/", 1)[1]])
    m = pn.build_panel(tmp_path, cfg, name="s4")
    p = pn.load_panel(tmp_path, "s4")
    assert m["source"] == "french_regions" and p.close.index[-1] == ts("2024-12-31") and p.close.shape == (3, 12)
    assert list(p.close.columns)[:5] == ["Europe ME3 BM1", "Europe ME4 BM5", "Europe BIG LoBM", "Europe ME5 BM2", "Japan ME3 BM1"]
    assert p.close.iloc[0, :4].tolist() == pytest.approx([99.9, 100.0, 100.1, 100.2])       # value-weighted minus T-bill of 0.3 %
    assert p.benchmark["close"].iloc[0] == 100
    # The limit is built in: no configuration can lift it.
    for last in (None, "2026-12-31"):
        assert french.parse_daily(files[cfg["regions"]["Japan"]], french.VALUE_WEIGHTED, last).index[-1] == ts("2024-12-31")
    assert len(french.parse_daily(files[cfg["regions"]["Japan"]], french.VALUE_WEIGHTED, "2000-01-01")) == 2
    with pytest.raises(bv.DataIntegrityError, match="4 portfolios instead of 15"):
        french.regions(files, CFG4.data)
    uneven = {f: region_zip(SEALED_DAYS[k:]) for k, f in enumerate(cfg["regions"].values())}
    with pytest.raises(bv.DataIntegrityError, match="different days"):
        french.regions(uneven, cfg)


def test_each_edition_comes_from_its_own_address(tmp_path, monkeypatch):
    from aiq.market_data import french
    for cfg, place in ((CFG3.data, french.BASE_URL), (CFG4.data, french.REGIONS_URL)):
        urls = []
        monkeypatch.setattr(bv, "_get", lambda c, url, attempts=4, _u=urls: _u.append(url) or b"other edition")
        with pytest.raises(bv.DataIntegrityError, match="not the file named"):
            pn.build_panel(tmp_path, cfg, name="s4")
        assert urls[0].rsplit("/", 1)[0] == place and not list((tmp_path / "raw" / cfg["source"]).iterdir())
    assert french.BASE_URL.endswith("ftp_202412")


def test_v2_004_is_the_v2_003_rule_with_the_same_strict_gates():
    a, b = CFG3.hypotheses[0], CFG4.hypotheses[0]
    assert len(CFG4.hypotheses) == 1 and a.id == b.id == "xs_momentum" and a.params["fraction"] == b.params["fraction"]
    assert a.params["lookback"] / CFG3.ppy == b.params["lookback"] / CFG4.ppy == 1 and CFG4.ppy == 261
    ex = CFG4.execution
    assert ex.fee_bps + ex.half_spread_bps + ex.slippage_bps == 20 and CFG4.cost_stress_multipliers[0] == 2
    keep = set(CFG3.statistics) - {"periods_per_year"}
    assert {k: CFG3.statistics[k] for k in keep} == {k: CFG4.statistics[k] for k in keep}
    p = region_panel(seed=1, edge=0.08)
    assert ps.check_causal(p, CFG4, b, ps.target_weights(p, CFG4, b), cuts=4)["passed"]
    row = ps.evaluate(p, CFG4, GATES, 4, 12)["hypotheses"]["xs_momentum"]
    assert row["hard_gates"]["alpha_after_market"] and row["hard_gates"]["alpha_second_half"]
    extra = row["reported_only"]
    assert row["alpha"]["alpha_ann"] > extra["alpha_at_costs"]["2.0"]["alpha_ann"] > extra["alpha_at_costs"]["3.0"]["alpha_ann"]
    fall = row["alpha"]["alpha_ann"] - extra["alpha_at_costs"]["2.0"]["alpha_ann"]
    assert fall == pytest.approx(row["metrics"]["turnover_ann"] * 0.002, rel=0.1)
    assert extra["within_groups"]["alpha"]["t"] > 2 and not set(extra) & set(row["hard_gates"])
    sig = ps.Signals(p, CFG4)
    w = ps._momentum_within_groups(sig, b.params).loc["1992":]
    by_region = w.T.groupby([c.split()[0] for c in w.columns]).sum().T
    assert np.allclose(by_region, 1 / 3) and ((w > 0).sum(axis=1) == 9).all()
    silent = CFG4.model_copy(update={"statistics": {k: v for k, v in CFG4.statistics.items() if not k.startswith("report_")}})
    plain = ps.evaluate(p, silent, GATES, 4, 12)["hypotheses"]["xs_momentum"]
    assert plain == {k: v for k, v in row.items() if k != "reported_only"}
    out = ps.evaluate(region_panel(seed=0), CFG4, GATES, 4, 12)
    assert out["output"] == "NO TRADE" and out["study_alpha"] == pytest.approx(0.0019, abs=1e-4)
    assert not out["hypotheses"]["xs_momentum"]["hard_gates"]["alpha_after_market"]


def test_v2_003_rejects_noise_and_finds_a_planted_edge(industries):
    out = ps.evaluate(industries, CFG3, GATES, 3, 11)
    assert out["output"] == "NO TRADE" and out["study_alpha"] == pytest.approx(0.0034, abs=1e-4)
    row = ps.evaluate(industry_panel(seed=4, edge=0.10), CFG3, GATES, 3, 11)["hypotheses"]["xs_momentum"]
    assert row["failed_hard"] == [] and row["hard_gates"]["alpha_second_half"] and row["alpha_halves"][1]["alpha_ann"] > 0
