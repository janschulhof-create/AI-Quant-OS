"""Study v2-006: accounting factors as long-short portfolios. All returns here are SYNTHETIC."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from aiq.backtesting.futures import run_futures
from aiq.config import load_yaml
from aiq.market_data import binance_vision as bv
from aiq.market_data import french
from aiq.market_data.panel import load_panel
from aiq.research import portfolio_study as ps
from tests.conftest import REPO

GATES = load_yaml(REPO / "config" / "validation.yaml")
RAW6, CFG6 = ps.load_study(REPO / "config", "v2-006")
HYP = CFG6.hypotheses[0]
COLS = ["Mkt-RF", "SMB", "HML", "RMW", "CMA", "RF"]


def table(days, premium, rng, common, vol=0.45):
    """SYNTHETIC factor table in percent; premium: yearly Sharpe ratio of each factor; value and investment move together."""
    t = len(days)
    market = 0.02 + 0.6 * common + rng.standard_t(5, t) * 0.5
    shared = rng.standard_t(5, t) / 1.29
    out = {"Mkt-RF": market, "SMB": rng.normal(0, 0.5, t)}
    for k, f in enumerate(CFG6.data["factors"]):
        mix = 0.6 if f != "RMW" else -0.2
        noise = mix * shared + np.sqrt(1 - mix ** 2) * rng.standard_t(5, t) / 1.29
        out[f] = vol * (noise + premium / np.sqrt(261)) - 0.1 * market + 0.002 * k
    return pd.DataFrame({**out, "RF": 0.01}, index=days)[COLS]


def factor_panel(seed=0, premium=0.0):
    rng = np.random.default_rng(seed)
    us = pd.bdate_range("1963-07-01", "2024-12-31", tz="UTC", name="ts")
    late = us[us >= "1990-07-02"]
    common = rng.standard_t(5, len(us)) / 1.29
    tables = {"US": table(us, premium, rng, common)}
    for region in CFG6.data["regions"]:
        tables[region] = table(late, premium, rng, common[-len(late):])
    return french.factors_panel(tables, table(late, 0.0, rng, common[-len(late):]), CFG6.data)


def tables():
    return ("US", *CFG6.data["regions"])


@pytest.fixture(scope="module")
def noise():
    return factor_panel()


def small(cfg=CFG6.data, us_days=("1964-06-29", "1964-07-07"), late="1964-07-02", value=1.0):
    a, b = pd.bdate_range(*us_days, tz="UTC", name="ts"), pd.bdate_range(late, us_days[1], tz="UTC", name="ts")
    a = a[a != "1964-07-03"]                                 # a US holiday
    flat = {c: value for c in COLS}
    return french.factors_panel({"US": pd.DataFrame(flat, index=a), "Europe": pd.DataFrame(flat, index=b)},
                                pd.DataFrame({**flat, "Mkt-RF": 3.0}, index=b), {**cfg, "first_day": us_days[0]})


def test_factor_returns_start_with_their_region_and_a_holiday_moves_nothing():
    p = small()
    assert list(p.close.columns) == [f"{r} {f}" for r in ("US", "Europe") for f in ("HML", "RMW", "CMA")]
    assert p.close["US HML"].iloc[1] / p.close["US HML"].iloc[0] - 1 == pytest.approx(0.01)
    assert p.close.loc["1964-07-03", "US HML"] == p.close.loc["1964-07-02", "US HML"]
    assert p.extra["traded"].loc["1964-07-03", ["US HML", "Europe HML"]].tolist() == [0, 1]
    assert p.close["Europe HML"].first_valid_index() == pd.Timestamp("1964-07-02", tz="UTC")


def test_costs_cover_both_legs_early_years_and_the_replacement_each_july():
    p = small()
    roll = p.extra["roll"]["US HML"]
    assert roll[roll > 0].index.tolist() == [pd.Timestamp("1964-07-01", tz="UTC")]
    assert p.extra["roll"].loc["1964-07-01"].tolist() == [0.5, 0.5, 1.0] * 2
    assert p.extra["cost"].loc["1964-07-02", ["US HML", "Europe HML"]].tolist() == pytest.approx([4 * 2 * 0.0025, 4 * 2 * 0.0035])
    real = factor_panel().extra["cost"]["US HML"]
    got = [real.loc[d] for d in ("1975-04-30", "1975-05-01", "2001-03-30", "2001-04-02")]
    assert got == pytest.approx([0.02, 0.01, 0.01, 0.005])


def test_a_july_replacement_costs_twice_the_rate(noise):
    days = noise.close.index
    a, b = pd.Timestamp("2010-06-01", tz="UTC"), pd.Timestamp("2010-07-30", tz="UTC")
    w = pd.DataFrame(0.0, index=[a], columns=noise.close.columns)
    w["US HML"] = 1.0
    free = replace(noise, extra={**noise.extra, "holding": noise.extra["holding"] * 0})
    r = run_futures(free, w, a, b, 1.0, 100.0, 3.0, 0.1, 261, split_at_roll=True)
    held = 100 * (1 - 0.005) * noise.close["US HML"].loc["2010-07-01"] / noise.close["US HML"].loc["2010-06-02"]
    assert r.costs == pytest.approx(0.5 + 2 * 0.5 * 0.005 * held, rel=0.01) and days[0] < a
    e = r.episodes
    assert e["exit"].tolist() == [pd.Timestamp("2010-07-01", tz="UTC"), b] and e["open"].tolist() == [False, True]
    assert e["pnl"].sum() == pytest.approx(r.equity.iloc[-1] - 100)
    new_year = r.equity.loc["2010-07-01"]                    # the second trade is measured on the equity at its own start
    assert e["contribution"].iloc[1] == pytest.approx(e["pnl"].iloc[1] / new_year, rel=1e-12) and abs(new_year - 100) > 0.5
    assert len(run_futures(free, w, a, b, 1.0, 100.0, 3.0, 0.1, 261).episodes) == 1
    fee = [run_futures(noise, w, a, b, k, 100.0, 3.0, 0.1, 261).costs - run_futures(free, w, a, b, k, 100.0, 3.0, 0.1, 261).costs
           for k in (1.0, 2.0)]
    assert fee[0] == pytest.approx(0.005 * 100 * 42 / 261, rel=0.05) and fee[1] == pytest.approx(2 * fee[0], rel=0.02)


@pytest.mark.parametrize("side", [1.0, -1.0])
def test_the_borrowing_fee_is_taken_from_equity_and_trades_on_both_sides(side, noise):
    a, b = pd.Timestamp("2010-06-01", tz="UTC"), pd.Timestamp("2011-05-31", tz="UTC")
    flat = noise.close * 0 + 100
    p = replace(noise, open=flat, close=flat, extra={**noise.extra, "cost": noise.extra["cost"] * 0})
    w = pd.DataFrame(0.0, index=[a], columns=flat.columns)
    w["US HML"] = side
    r = run_futures(p, w, a, b, 2.0, 100.0, 3.0, 0.1, 261, split_at_roll=True)
    held = len(noise.close.loc[a:b]) - 2                     # from the day after the fill
    assert r.equity.iloc[-1] == pytest.approx(100 - 2 * 100 * 0.005 / 261 * held)
    assert r.costs == pytest.approx(100 - r.equity.iloc[-1]) and r.episodes["pnl"].sum() == pytest.approx(-r.costs)


def test_the_world_benchmark_is_the_us_until_the_others_begin():
    r = small().benchmark.pct_change().round(6)
    assert r.loc["1964-07-01", ["close", "world"]].tolist() == [0.01, 0.01]
    assert r.loc["1964-07-02", ["close", "world"]].tolist() == [0.01, 0.02]
    assert r.loc["1964-07-03", ["close", "world"]].tolist() == [0.0, 0.015]        # US holiday


def test_bad_tables_are_refused():
    with pytest.raises(bv.DataIntegrityError, match="holdout"):
        small(us_days=("2024-12-30", "2025-01-03"), late="2024-12-30")
    with pytest.raises(bv.DataIntegrityError, match="implausible"):
        small(value=60.0)
    with pytest.raises(bv.DataIntegrityError, match="implausible"):
        small(value=np.nan)
    day = pd.DatetimeIndex(["1964-07-03", "1964-07-04"], tz="UTC", name="ts")          # a Saturday
    flat = pd.DataFrame(1.0, index=day, columns=COLS)
    with pytest.raises(bv.DataIntegrityError, match="weekend"):
        french.factors_panel({"US": flat}, flat.iloc[:1], CFG6.data)
    with pytest.raises(ValueError, match="extras"):
        small({**CFG6.data, "extras": ["cost", "roll", "traded", "holding"]})


def test_files_come_from_their_own_edition_and_never_past_the_last_day(tmp_path, monkeypatch):
    seen = []

    def fetch(cfg, raw, download, base_url=french.BASE_URL):
        seen.append((base_url, sorted(cfg["files"])))
        return {name: name.encode() for name in cfg["files"]}

    def parse(blob, section=None, last_day=None):
        assert last_day == "2024-12-31"
        days = pd.bdate_range("1990-07-02" if not blob.startswith(b"F-F") else "1963-07-01", "1995-12-29", tz="UTC", name="ts")
        return pd.DataFrame({c: float(len(blob)) / 100 for c in COLS}, index=days)
    monkeypatch.setattr(french, "_fetch", fetch)
    monkeypatch.setattr(french, "parse_daily", parse)
    made = french.build(tmp_path, CFG6.data, "p")
    panel = load_panel(tmp_path, "p")
    assert panel.dataset_id == made["dataset_id"] and "world" in panel.benchmark and list(panel.extra) == CFG6.data["extras"]
    assert seen == [(french.BASE_URL, sorted(CFG6.data["us_file"])), (french.REGIONS_URL, sorted(CFG6.data["files"]))]
    for region, file in {"US": next(iter(CFG6.data["us_file"])), **CFG6.data["regions"]}.items():
        got = panel.close[f"{region} HML"].loc["1995-12-29"] / panel.close[f"{region} HML"].loc["1995-12-28"] - 1
        assert got == pytest.approx(len(file) / 1e4)


def test_the_rule_is_always_long_causal_and_shares_risk_between_regions(noise):
    w = ps.target_weights(noise, CFG6, HYP)
    assert ps.check_causal(noise, CFG6, HYP, w)["passed"]
    assert (w >= 0).all().all() and w.sum(axis=1).max() <= 3 + 1e-9 and w.max().max() <= 1
    old, new = w[(w.index >= "1970-01-01") & (w.index < "1990-01-01")], w[w.index >= "1995-01-01"]
    assert (old.filter(like="US").min(axis=1) > 0).all() and old.drop(columns=old.filter(like="US").columns).eq(0).all().all()
    assert (new > 0).all().all()
    sig = ps.Signals(noise, CFG6)
    risk = (w.iloc[-1] * sig.vol(65).loc[w.index[-1]]).groupby([c.split()[0] for c in w.columns]).sum()
    assert risk.max() == pytest.approx(risk.min())


def test_alpha_is_measured_against_both_stock_markets_and_parts_are_reported(noise):
    cfg = CFG6.model_copy(update={"statistics": {**CFG6.statistics, "robustness_factors": [1.0]}})
    v = ps.evaluate(noise, cfg, GATES, 6, 14)["hypotheses"]["accounting_factors"]
    start, end = (pd.Timestamp(CFG6.evaluation[k], tz="UTC") for k in ("start", "end"))
    own = run_futures(noise, ps.target_weights(noise, CFG6, HYP), start, end, 1.0, 1e5, 3.0, 0.1, 261).returns
    us, world = (noise.benchmark[c].pct_change().fillna(0.0).loc[own.index] for c in ("close", "world"))
    t = ps.hac_alpha(own.to_numpy()[5:], ps.lagged(np.column_stack([us, world]), 5), 10, 261)["t"]
    assert v["alpha"]["t"] == pytest.approx(t)
    assert v["benchmarks"]["universe_sharpe"] == pytest.approx(ps.sharpe(world.to_numpy(), 261))
    assert set(v["reported_only"]["parts"]) == {f"only {x}" for x in (*tables(), "HML", "RMW", "CMA")}
    sig = ps.Signals(noise, CFG6)
    full, parts = ps._all_long(sig, HYP.params), ps._parts(sig, HYP.params, "accounting_factors")
    assert np.allclose(sum(parts[f"only {f}"] for f in ("HML", "RMW", "CMA")), full)
    assert v["metrics"]["n_trades"] == 3 * 61 + 9 * 34         # one per factor, region and year from July to July
    assert v["cost_stress"]["2.0"] < v["metrics"]["net_return"]


def test_each_long_short_source_has_its_own_rule():
    for change in ({"data": {**RAW6["data"], "source": "futures"}}, {"data": {**RAW6["data"], "source": "french_regions"}},
                   {"execution": {**RAW6["execution"], "max_gross": None}}):
        with pytest.raises(ValueError, match="belong together|lacks"):
            ps.StudyConfig(**{**RAW6, **change})


def test_only_long_short_studies_may_have_few_instruments():
    raw4, _ = ps.load_study(REPO / "config", "v2-004")
    with pytest.raises(ValueError, match="at least 5"):
        ps.StudyConfig(**{**raw4, "universe": {**raw4["universe"], "min_names": 3}})


def test_noise_is_rejected_and_a_large_premium_passes(noise):
    quick = CFG6.model_copy(update={"statistics": {**CFG6.statistics, "robustness_factors": [1.25], "report_parts": False,
                                                   "report_alpha_at_costs": []}, "cost_stress_multipliers": [2.0]})
    v = ps.evaluate(noise, quick, GATES, 6, 14)["hypotheses"]["accounting_factors"]
    assert v["verdict"] == "REJECTED" and not v["hard_gates"]["alpha_after_market"]
    good = ps.evaluate(factor_panel(1, premium=1.1), quick, GATES, 6, 14)["hypotheses"]["accounting_factors"]
    assert good["failed_hard"] == []
