"""Study v2-005: futures reader, long-short backtester and the trend-and-carry rule. All prices here are SYNTHETIC."""
import numpy as np
import pandas as pd
import pytest

from aiq.backtesting.futures import run_futures
from aiq.config import load_yaml
from aiq.market_data import binance_vision as bv
from aiq.market_data import futures as fu
from aiq.market_data.panel import Panel, load_panel
from aiq.research import portfolio_study as ps
from tests.conftest import REPO

GATES = load_yaml(REPO / "config" / "validation.yaml")
RAW5, CFG5 = ps.load_study(REPO / "config", "v2-005")
HYP = CFG5.hypotheses[0]


def futures_panel(seed=0, trend=0.0, carry=0.0, start_year=1978, n=60, quiet=False):
    """SYNTHETIC: 60 markets in 6 groups with a common factor per group. trend / carry: yearly Sharpe ratio per market of a drift
    that flips its sign about once a year / of a premium that the quoted carry shows with noise. quiet: see below."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(f"{start_year}-01-02", "2024-03-29", tz="UTC", name="ts")
    t = len(days)
    groups = list(CFG5.data["markets"])
    member = np.minimum(np.arange(n) % 10, 5)                # unequal groups: the last one holds half of the markets
    names = [f"{groups[g]} M{k:02d}" for k, g in enumerate(member)]
    common = rng.standard_t(5, (t, 6)) / np.sqrt(5 / 3)
    own = rng.standard_t(5, (t, n)) / np.sqrt(5 / 3)
    z = 0.55 * common[:, member] + np.sqrt(1 - 0.55 ** 2) * own

    def regime(length):
        return np.sign(rng.normal(size=n)) * np.cumprod(np.where(rng.random((t, n)) < 1 / length, -1, 1), axis=0)
    up, premium = regime(261), regime(1500)
    vol = rng.uniform(0.05, 0.35, n) / np.sqrt(261)
    ret = pd.DataFrame(vol * (z + (trend * up + carry * premium) / np.sqrt(261)), index=days, columns=names)
    if quiet:                                                # one market freezes with a single tick, one is pegged and then jumps
        ret.iloc[6000:, 1] = 0.0
        ret.iloc[7000, 1] = 0.0005
        ret.iloc[5000:6000, 2] /= 40
        ret.iloc[6000, 2] = -0.25
    quoted = pd.DataFrame(0.03 * premium + rng.normal(0, 0.1, (t, n)), index=days, columns=names)
    frames, rates = {}, {}
    for k, c in enumerate(names):
        first = 0 if k < 24 else int(rng.integers(0, t * 3 // 4))
        f = pd.DataFrame({"ret": ret[c], "price": 100.0, "carry": quoted[c],
                          "roll": (np.arange(t) % 65 == 64).astype(float)}).iloc[first:]
        frames[c] = f
        rates[c] = pd.Series(0.0004, index=f.index)
    stocks = pd.Series(0.01 * common[:, 0] / 1.0 + 0.0002, index=days)
    return fu.to_panel(frames, rates, stocks, CFG5.data)


@pytest.fixture(scope="module")
def noise():
    return futures_panel()


def tiny(close, **extra):
    days = pd.bdate_range("2020-01-01", periods=len(close), tz="UTC")
    c = pd.DataFrame({"X A": np.array(close, dtype=float)}, index=days)
    e = {k: pd.DataFrame({"X A": np.array(extra.get(k, [d] * len(close)), dtype=float)}, index=days)
         for k, d in (("carry", 0), ("roll", 0), ("cost", 0), ("traded", 1))}
    return Panel(c, c, c, c, "t", {}, e)


def play(panel, weights, k=1.0, tolerance=0.0):
    days = panel.close.index
    w = pd.DataFrame({"X A": list(weights.values())}, index=[days[i] for i in weights])
    return run_futures(panel, w, days[0], days[-1], k, 100.0, 6.0, tolerance, 261)


def test_a_short_earns_when_the_price_falls_and_fills_one_close_later():
    r = play(tiny([100, 50, 40, 20]), {0: -1.0})             # decided at 100, sold at 50: the fall to 50 is not earned
    assert r.equity.tolist() == pytest.approx([100, 100, 120, 160])        # 2 contracts short from 50: +20, +40
    assert r.episodes["pnl"].tolist() == pytest.approx([60]) and r.episodes["open"].tolist() == [True]


def test_costs_of_trades_rolls_and_stress_are_paid():
    p = tiny([100] * 5, cost=[0.01] * 5, roll=[0, 0, 0, 1, 0])
    r = play(p, {0: 2.0})
    assert r.costs == pytest.approx(200 * 0.01 + 2 * 200 * 0.01)
    assert r.equity.iloc[-1] == pytest.approx(100 - r.costs) and r.episodes["pnl"].sum() == pytest.approx(-r.costs)
    assert play(p, {0: 2.0}, k=2.0).costs == pytest.approx(2 * r.costs)


def test_turning_from_long_to_short_ends_the_episode_and_all_profit_is_in_the_episodes():
    r = play(tiny([100, 100, 110, 110, 99, 99, 99], cost=[0.01] * 7), {0: 1.0, 2: -1.0, 4: 0.0})
    assert len(r.episodes) == 2 and not r.episodes["open"].any()
    assert r.episodes["pnl"].sum() == pytest.approx(r.equity.iloc[-1] - 100)
    assert r.episodes["pnl"].iloc[0] == pytest.approx(10 - 1 - 1.1)


def test_an_order_waits_for_a_day_with_a_price():
    r = play(tiny([100, 100, 100, 200, 200], traded=[1, 0, 0, 1, 1]), {0: 1.0})
    assert r.equity.tolist() == [100] * 5                    # filled at 200, not at the stale 100
    assert r.exposure.tolist() == [0, 0, 0, 1, 1]


def test_impossible_weights_and_ruin_stop_the_run():
    for bad in (float("nan"), 6.5, -6.5):
        with pytest.raises(ValueError, match="weights"):
            play(tiny([100] * 3), {0: bad})
    with pytest.raises(ValueError, match="lost everything"):
        play(tiny([100, 100, 160]), {0: -2.0})


HEAD = "DATETIME,CARRY,CARRY_CONTRACT,PRICE,PRICE_CONTRACT,FORWARD,FORWARD_CONTRACT\n"


def files(rows, adjusted):
    return ("DATETIME,price\n" + "".join(f"{r[0]},{a}\n" for r, a in zip(rows, adjusted, strict=True))).encode(), \
        (HEAD + "".join(",".join(map(str, r)) + ",,\n" for r in rows)).encode()


def test_market_file_uses_the_last_price_of_a_day_and_earns_nothing_on_a_roll():
    rows = [("2020-01-02 14:00:00", 98, 20200600, 90, 20200300), ("2020-01-02 23:00:00", 99, 20200600, 100, 20200300),
            ("2020-01-03 23:00:00", "", 20200900, 121, 20200600), ("2020-01-05 23:00:00", 1, 20200900, 500, 20200600),
            ("2020-01-06 23:00:00", 133.1, 20200300, 121, 20200600)]
    df = fu.market(*files(rows, [70, 80, 90, 0, 90]), pd.Timestamp("1975-01-01", tz="UTC"))
    assert [d.day for d in df.index] == [2, 3, 6]            # the Sunday is not a day of its own
    assert df["ret"].iloc[1:].tolist() == pytest.approx([0.10, 0.0])       # adjusted +10 on a held contract worth 100, not +21
    assert df["roll"].tolist() == [0, 1, 0]
    assert df["carry"].iloc[0] == pytest.approx(0.01 / 0.25)               # later contract cheaper: positive
    assert np.isnan(df["carry"].iloc[1])
    assert df["carry"].iloc[2] == pytest.approx(0.1 / 0.25)                # nearer contract dearer: positive as well


@pytest.mark.parametrize("day,price,what", [("2025-01-02", 100, "holdout"), ("2020-01-03", 0, "above zero")])
def test_market_file_refuses_the_holdout_and_impossible_prices(day, price, what):
    rows = [("2020-01-02", 99, 20200600, 100, 20200300), (day, 99, 20200600, price, 20200300)]
    with pytest.raises(bv.DataIntegrityError, match=what):
        fu.market(*files(rows, [1, 2]), pd.Timestamp("1975-01-01", tz="UTC"))


def test_costs_are_scaled_up_for_early_years():
    price = pd.Series(100.0, index=pd.DatetimeIndex(["1985-01-01", "1995-01-02", "2010-01-01"], tz="UTC"))
    got = fu.cost_rate(price, 0.01, 2.0, 50, CFG5.data)
    assert got.tolist() == pytest.approx([6 * 0.0005, 2 * 0.0005, 0.0005])
    assert (fu.cost_rate(price, 0, 0, 50, CFG5.data) == 0.0001).all()


def test_build_accepts_only_the_pinned_files_and_the_panel_survives_storage(tmp_path, monkeypatch):
    cfg = {**CFG5.data, "markets": {"FX": ["AAA"], "Ags": ["BBB"]}, "last_days": {"AAA": "2020-01-20"}}
    days = pd.bdate_range("2019-12-30", periods=30)
    rows = [(f"{d:%Y-%m-%d} 23:00:00", 99, 20200600, 100 + i, 20200300) for i, d in enumerate(days)]
    adj, mult = files(rows, range(30))
    blobs = {fu.CONFIG_FILES[0]: b"Instrument,Pointsize,PerBlock\nAAA,10,1\nBBB,10,1\n",
             fu.CONFIG_FILES[1]: b"Instrument,SpreadCost\nAAA,0.1\nBBB,0.1\n"}
    for m in ("AAA", "BBB"):
        blobs |= {f"adjusted_prices_csv/{m}.csv": adj, f"multiple_prices_csv/{m}.csv": mult}
    asked = []

    def get(_, url):
        asked.append(url)
        return next(v for k, v in blobs.items() if url.endswith(k))
    monkeypatch.setattr(bv, "_get", get)
    from aiq.market_data import french
    stocks = pd.DataFrame({"Mkt-RF": 0.1}, index=days.tz_localize("UTC"))
    monkeypatch.setattr(french, "_fetch", lambda *a, **k: {cfg["benchmark_source"]["factors_file"]: b""})
    monkeypatch.setattr(french, "parse_daily", lambda *a, **k: stocks)
    with pytest.raises(bv.DataIntegrityError, match="not the ones named"):
        fu.build(tmp_path, cfg, "p")
    assert asked and all(cfg["commit"] in u for u in asked)
    cfg["files_sha256"] = fu.files_digest(blobs)
    made = fu.build(tmp_path, cfg, "p", download=False)
    panel = load_panel(tmp_path, "p")
    assert panel.dataset_id == made["dataset_id"] and list(panel.close.columns) == ["Ags BBB", "FX AAA"]
    assert panel.build["data_config"] == cfg
    assert panel.close["FX AAA"].last_valid_index() == pd.Timestamp("2020-01-20", tz="UTC")
    assert panel.close["Ags BBB"].last_valid_index() == days[-1].tz_localize("UTC")


def test_the_rule_is_causal_within_limits_and_uses_both_directions(noise):
    w = ps.target_weights(noise, CFG5, HYP)
    assert ps.check_causal(noise, CFG5, HYP, w)["passed"]
    live = w[w.abs().sum(axis=1) > 0]
    assert (live.min(axis=1) < 0).mean() > 0.95 and (live.max(axis=1) > 0).mean() > 0.95
    assert w.abs().sum(axis=1).max() <= CFG5.execution.max_gross + 1e-9
    r = run_futures(noise, w, live.index[0], noise.close.index[-1], 1.0, 1e5, 6.0, 0.1, 261).returns
    assert 0.08 < r.std() * 261 ** 0.5 < 0.12                # the 10 % volatility target is met


def test_frozen_and_pegged_markets_never_dominate():
    p = futures_panel(3, quiet=True)
    w = ps._all_long(ps.Signals(p, CFG5), HYP.params)
    frozen, pegged = w.iloc[:, p.close.columns.get_loc("Bonds M01")], w.iloc[:, p.close.columns.get_loc("Stocks M02")]
    day = p.close.index[p.close.index >= "1978-01-02"]       # the days counted in futures_panel
    assert (frozen[frozen.index >= day[6070]] == 0).all() and (frozen[frozen.index < day[5900]] > 0).any()
    calm, later = (float(pegged[(w.index >= day[a]) & (w.index < day[b])].median()) for a, b in ((4500, 5000), (5100, 5500)))
    assert 0 < later <= 3.5 * calm                           # 40 times quieter, but only about three times the usual size
    assert w.abs().max().max() <= 1.0
    tight = CFG5.model_copy(update={"execution": CFG5.execution.model_copy(update={"max_market": 0.05})})
    assert ps._all_long(ps.Signals(p, tight), HYP.params).abs().max().max() == pytest.approx(0.05)
    small = CFG5.model_copy(update={"execution": CFG5.execution.model_copy(update={"max_gross": 0.5})})
    assert ps._all_long(ps.Signals(p, small), HYP.params).abs().sum(axis=1).max() == pytest.approx(0.5)


def test_a_market_that_ends_is_closed_at_its_last_price_with_costs():
    p = tiny([100, 100, 90, np.nan, np.nan], cost=[0.01] * 5)
    r = play(p, {0: 1.0})
    assert r.forced_exits == 1 and r.exposure.iloc[-1] == 0
    assert r.equity.iloc[-1] == pytest.approx(100 - 1 - 10 - 0.9) and r.episodes["pnl"].sum() == pytest.approx(-11.9)


def test_alpha_is_measured_against_the_costless_always_long_portfolio_and_the_cost_stress_bites(noise):
    quick = {**CFG5.statistics, "robustness_factors": [], "report_parts": False, "report_alpha_at_costs": []}
    cfg = CFG5.model_copy(update={"statistics": {**quick, "robustness_factors": [1.0]}, "cost_stress_multipliers": [2.0]})
    v = ps.evaluate(noise, cfg, GATES, 5, 13)["hypotheses"]["trend_carry"]
    sig = ps.Signals(noise, CFG5)
    start, end = (pd.Timestamp(CFG5.evaluation[k], tz="UTC") for k in ("start", "end"))

    def sim(w, k):
        return run_futures(noise, w, start, end, k, 1e5, 6.0, 0.1, 261).returns
    long = sim(ps._all_long(sig, HYP.params), 0.0)
    assert v["benchmarks"]["universe_sharpe"] == pytest.approx(ps.sharpe(long.to_numpy(), 261))
    own = sim(ps.target_weights(noise, CFG5, HYP), 1.0)
    us = noise.benchmark["close"].pct_change().fillna(0.0).loc[own.index]
    f = ps.lagged(np.column_stack([us, long]), 5)
    assert v["alpha"]["t"] == pytest.approx(ps.hac_alpha(own.to_numpy()[5:], f, 10, 261)["t"])
    assert v["cost_stress"]["2.0"] < v["metrics"]["net_return"] - 0.01


def test_groups_get_equal_risk_and_the_signals_point_the_right_way(noise):
    sig = ps.Signals(noise, CFG5)
    p = HYP.params
    base = ps._all_long(sig, p).iloc[-1]
    assert (base > 0).all()
    risk = (base * sig.vol(65).loc[sig.decisions[-1]]).groupby([c.split()[0] for c in base.index]).sum()
    assert risk.max() == pytest.approx(risk.min())
    steps = pd.DataFrame(np.tile([[1.0, -1.0]], (400, 1)), index=noise.close.index[-400:], columns=noise.close.columns[:2])
    sig.extra = {"carry": steps}
    assert ps._carry_signal(sig, p).iloc[-1].tolist() == [1.0, -1.0]
    sig.filled = (1 + steps * 0.001).cumprod()
    assert ps._trend_signal(sig, p).iloc[-1].tolist() == pytest.approx([1.0, -1.0])


def test_futures_settings_belong_together():
    for change in ({"execution": {k: v for k, v in RAW5["execution"].items() if k != "max_gross"}},
                   {"execution": {k: v for k, v in RAW5["execution"].items() if k != "max_market"}},
                   {"data": {**RAW5["data"], "source": "french_regions"}}):
        with pytest.raises(ValueError, match="belong together"):
            ps.StudyConfig(**{**RAW5, **change})


def test_noise_is_rejected_and_a_planted_edge_passes(noise):
    quiet = {**CFG5.statistics, "robustness_factors": [1.25], "report_parts": False, "report_alpha_at_costs": []}
    cfg = CFG5.model_copy(update={"statistics": quiet, "cost_stress_multipliers": [2.0]})
    v = ps.evaluate(noise, cfg, GATES, 5, 13)["hypotheses"]["trend_carry"]
    assert v["verdict"] == "REJECTED" and not v["hard_gates"]["alpha_after_market"]
    out = ps.evaluate(futures_panel(1, trend=0.5, carry=0.35), cfg, GATES, 5, 13)
    assert out["hypotheses"]["trend_carry"]["failed_hard"] == []
