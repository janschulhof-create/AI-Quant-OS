"""Study v2-007: real exchange rates and the currency value rule. All prices, rates and price levels here are SYNTHETIC."""
import hashlib
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from aiq.config import load_yaml
from aiq.market_data import binance_vision as bv
from aiq.market_data import currencies as cu
from aiq.market_data import futures as fu
from aiq.market_data.panel import load_panel
from aiq.research import portfolio_study as ps
from tests.conftest import REPO

GATES = load_yaml(REPO / "config" / "validation.yaml")
RAW7, CFG7 = ps.load_study(REPO / "config", "v2-007")
HYP = CFG7.hypotheses[0]
NAMES = [f"FX {m}" for m in CFG7.data["markets"]["FX"]]
STARTS = [1987, 1997, 1973, 1973, 1999, 1976, 2015, 1977, 1995, 2002, 2003, 2002, 1997]


def currency_panel(seed=0, premium=0.0):
    """SYNTHETIC: 13 currencies with a common dollar factor. premium: yearly Sharpe ratio of the cheapest currency (minus that of
    the dearest one); the drift of each month follows the ranks that the rule itself will see."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("1971-01-01", "2024-03-29", tz="UTC", name="ts")
    t, n = len(days), len(NAMES)
    vol = rng.uniform(0.07, 0.14, n) / np.sqrt(261)
    noise = 0.5 * rng.standard_t(5, (t, 1)) / 1.29 + np.sqrt(0.75) * rng.standard_t(5, (t, n)) / 1.29
    month = np.asarray(days.year * 12 + days.month - (1971 * 12 + 1))
    ret, known = np.empty((t, n)), np.full((t, n), np.nan)
    level, averages = np.zeros(n), []
    for m in range(month[-1] + 1):
        row = np.flatnonzero(month == m)
        drift = np.zeros(n)
        if len(averages) >= 66:
            cheap = np.mean(averages[-66:-54], axis=0) - averages[-1]
            drift = premium * (2 * cheap.argsort().argsort() / (n - 1) - 1) / np.sqrt(261)
        ret[row] = vol * (noise[row] + drift)
        path = level + np.cumsum(ret[row], axis=0)
        if averages:
            known[row] = averages[-1]
        averages.append(path.mean(axis=0))
        level = path[-1]
    frames, rates = {}, {}
    for k, c in enumerate(NAMES):
        f = pd.DataFrame({"ret": ret[:, k], "price": 1.0, "carry": 0.0, "roll": 0.0}, index=days)
        f.iloc[64::65, 3] = 1.0
        frames[c] = f[f.index.year >= STARTS[k]]
        rates[c] = pd.Series(0.0002, index=frames[c].index)
    stocks = pd.Series(0.01 * rng.standard_t(5, t) / 1.29 + 0.0002, index=days)
    return fu.to_panel(frames, rates, stocks, CFG7.data, {"real_rate": pd.DataFrame(known, index=days, columns=NAMES)})


@pytest.fixture(scope="module")
def noise():
    return currency_panel()


def files(sealed="junk", years=range(1990, 2026), months=None):
    """Constant price levels except where a test needs a change; every number after 2024 is unreadable on purpose."""
    months = months if months is not None else pd.period_range("1995-01", "2025-06", freq="M")
    rates = "Date,Country,Exchange rate\n"
    for m in months:
        for c, v in (("Japan", 100 + m.month), ("Germany", 1.95583 * 0.8 if m.year < 2002 else None),
                     ("Euro", 0.9 if m.year >= 1999 else None)):
            if v is not None:
                rates += f"{m}-01,{c},{v if m.year < 2025 else sealed}\n"
    cpi = "Country,Country Code,Year,CPI\n"
    for y in years:
        for c, v in (("Japan", 100.0), ("Germany", 100.0), ("United States", 100.0 + y - 1990)):
            cpi += f"{c},X,{y},{v if y < 2025 else sealed}\n"
    return rates.encode(), cpi.encode()


SMALL = {"countries": {"JPY": {"rate": "Japan", "cpi": "Japan"},
                       "EUR": {"rate": "Euro", "cpi": "Germany", "before": "Germany", "conversion": 1.95583}}}


def day(d):
    return pd.Timestamp(d, tz="UTC")


def test_real_rates_use_only_finished_months_and_published_price_levels():
    days = pd.bdate_range("1998-01-01", "2024-12-31", tz="UTC")
    real = cu.real_rates(*files(), SMALL, days)

    def yen(rate_month, cpi_year):
        return -np.log(100 + rate_month) + np.log(100 / (100 + cpi_year - 1990))
    assert real.equals(real.round(12))                       # the dataset id must not depend on the processor
    assert real.at[day("2010-03-31"), "FX JPY"] == pytest.approx(yen(2, 2008))       # prices of 2009 are not out yet
    assert real.at[day("2010-04-01"), "FX JPY"] == pytest.approx(yen(3, 2009))
    assert real.at[day("2010-01-04"), "FX JPY"] == pytest.approx(yen(12, 2008))
    assert real.at[day("1998-06-01"), "FX EUR"] == pytest.approx(-np.log(0.8) + np.log(100 / 107))    # the mark, converted
    assert real.at[day("2010-06-01"), "FX EUR"] == pytest.approx(-np.log(0.9) + np.log(100 / 119))


def test_a_falling_currency_or_higher_foreign_prices_move_the_real_rate_the_right_way():
    r, c = files()
    days = pd.bdate_range("2010-05-03", "2010-05-07", tz="UTC")
    base = cu.real_rates(r, c, SMALL, days)["FX JPY"].iloc[0]
    weaker = cu.real_rates(r.replace(b"2010-04-01,Japan,104", b"2010-04-01,Japan,208"), c, SMALL, days)["FX JPY"].iloc[0]
    dearer = cu.real_rates(r, c.replace(b"Japan,X,2009,100.0", b"Japan,X,2009,200.0"), SMALL, days)["FX JPY"].iloc[0]
    assert weaker == pytest.approx(base - np.log(2)) and dearer == pytest.approx(base + np.log(2))


def test_rows_of_the_holdout_and_of_the_running_month_are_never_read():
    r, c = files()                                           # rows from 2025 hold no number at all
    assert cu.real_rates(r, c, SMALL, pd.bdate_range("2024-12-02", "2024-12-31", tz="UTC")).notna().all().all()
    r = r.replace(b"2024-03-01,Japan,103", b"2024-03-01,Japan,unread")
    assert cu.real_rates(r, c, SMALL, pd.bdate_range("2024-03-01", "2024-03-28", tz="UTC")).notna().all().all()


def test_broken_price_files_are_refused():
    days = pd.bdate_range("2010-05-03", "2010-05-07", tz="UTC")
    r, c = files()
    with pytest.raises(bv.DataIntegrityError, match="twice"):
        cu.real_rates(r + b"2009-04-01,Japan,1\n", c, SMALL, days)
    with pytest.raises(bv.DataIntegrityError, match="above zero"):
        cu.real_rates(r.replace(b"2009-04-01,Japan,104", b"2009-04-01,Japan,-1"), c, SMALL, days)
    with pytest.raises(bv.DataIntegrityError, match="missing"):
        holed = [m for m in pd.period_range("1995-01", "2024-12", freq="M") if str(m) != "2003-05"]
        cu.real_rates(files(months=holed)[0], c, SMALL, days)
    with pytest.raises(bv.DataIntegrityError, match="missing"):
        cu.real_rates(r, files(years=[y for y in range(1990, 2025) if y != 2001])[1], SMALL, days)


def test_only_the_pinned_files_are_accepted_and_the_panel_survives_storage(tmp_path, noise, monkeypatch):
    r, c = files()
    days = pd.bdate_range("1996-01-01", "2010-12-31", tz="UTC", name="ts")
    frame = pd.DataFrame({"ret": 0.001, "price": 1.0, "carry": 0.0, "roll": 0.0}, index=days)
    names = ["FX EUR", "FX JPY"]
    flat = pd.Series(0.001, index=days)
    monkeypatch.setattr(fu, "load_markets", lambda *a: ({x: frame for x in names}, {x: flat for x in names}, flat * 0))
    cfg = {**CFG7.data, **SMALL, "markets": {"FX": ["EUR", "JPY"]}, "first_day": "1996-01-01", "price_files": {
        k: {"repo": k, "commit": "c", "path": f"data/{k}.csv", "sha256": hashlib.sha256(b).hexdigest()}
        for k, b in (("rates", r), ("cpi", c))}}
    monkeypatch.setattr(bv, "_get", lambda client, url: r if "rates" in url else c)
    made = cu.build(tmp_path, cfg, "x")
    p = load_panel(tmp_path, "x")
    assert p.dataset_id == made["dataset_id"] and p.extra["real_rate"].notna().any().all()
    assert cu.build(tmp_path, cfg, "x", download=False)["dataset_id"] == made["dataset_id"]
    path = tmp_path / "raw" / cu.SOURCE / "cpi" / "c" / "cpi.csv"
    path.write_bytes(c + b"\n")
    with pytest.raises(FileNotFoundError, match="changed"):
        cu.build(tmp_path, cfg, "x", download=False)
    path.unlink()
    monkeypatch.setattr(bv, "_get", lambda client, url: b"other")
    with pytest.raises(bv.DataIntegrityError, match="not the file"):
        cu.build(tmp_path, cfg, "x")
    with pytest.raises(ValueError, match="country"):
        cu.build(tmp_path, {**cfg, "countries": {}}, "x")


def test_the_rule_buys_the_cheap_and_sells_the_dear(noise):
    real = noise.extra["real_rate"] * 0.0
    late = real.index >= day("2009-01-01")
    for k, c in enumerate(NAMES):
        real.loc[late, c] = -0.1 * k                         # the later in the list, the more it has fallen
    w = ps.target_weights(replace(noise, extra={**noise.extra, "real_rate": real}), CFG7, HYP).loc[day("2010-02-01")]
    held = w[[c for k, c in enumerate(NAMES) if STARTS[k] < 2009]]
    assert held.iloc[0] < 0 < held.iloc[-1] and (np.sign(held).diff().dropna() >= 0).all()
    assert w["FX INR"] == 0                                  # not listed yet
    risk = held * noise.close.pct_change(fill_method=None).loc[:day("2010-02-01"), held.index].iloc[-65:].std()
    steps = risk.diff().dropna()                             # equal steps in risk between neighbouring ranks
    assert steps.min() > 0 and steps.max() == pytest.approx(steps.min(), rel=0.02)


def test_the_comparison_is_with_the_year_around_five_years_ago(noise):
    zero = noise.extra["real_rate"] * 0.0
    now = zero.index.get_loc(ps.Signals(noise, CFG7).decisions[-12])

    def weight(first, last):
        real = zero.copy()
        real.iloc[now - last:now - first + 1, NAMES.index("FX JPY")] = 1.0       # the yen was dearer then, so it is cheap now
        return ps.target_weights(replace(noise, extra={**noise.extra, "real_rate": real}), CFG7, HYP).iloc[-12]["FX JPY"]
    assert weight(1175, 1435) > 0                            # exactly the 261 days of the comparison
    base = weight(5000, 5001)
    assert weight(1, 1174) == base and weight(1436, 3000) == base


def test_the_comparison_needs_a_full_year_and_uses_all_of_it(noise):
    zero = noise.extra["real_rate"] * 0.0
    now = zero.index.get_loc(ps.Signals(noise, CFG7).decisions[-12])

    def order(known_from=0, late_part=0.0):
        """Risk of the yen and the pound: the pound was dearer in all of the year of comparison, the yen in its older half."""
        real = zero.copy()
        real.iloc[now - 1435:now - 1174, NAMES.index("FX GBP")] = 1.0
        real.iloc[now - 1435:now - 1304, NAMES.index("FX JPY")] = 1.5
        real.iloc[now - 1304:now - 1174, NAMES.index("FX JPY")] = late_part
        real.iloc[:known_from, NAMES.index("FX JPY")] = np.nan
        w = ps.target_weights(replace(noise, extra={**noise.extra, "real_rate": real}), CFG7, HYP).iloc[-12]
        r = noise.close.pct_change(fill_method=None).iloc[now - 64:now + 1].std() * w
        return r["FX JPY"], r["FX GBP"]
    yen, pound = order()
    assert 0 < yen < pound                                   # mean 0.75 against 1
    yen, pound = order(late_part=0.9)
    assert 0 < pound < yen                                   # mean 1.2 against 1
    assert order(known_from=now - 1435)[0] > 0 and order(known_from=now - 1434)[0] == 0


def test_the_cheapest_and_the_dearest_get_opposite_risk_and_a_currency_without_value_gets_none(noise):
    w = ps.target_weights(noise, CFG7, HYP)
    d = w.index[w.index >= day("2012-01-01")][0]
    risk = w.loc[d] * noise.close.pct_change(fill_method=None).loc[:d].iloc[-65:].std()
    assert risk.max() == pytest.approx(-risk.min(), rel=0.02) and risk.sum() == pytest.approx(0, abs=0.05 * risk.max())
    listed = [c for k, c in enumerate(NAMES) if STARTS[k] < 2011]

    def without(names):
        real = noise.extra["real_rate"].copy()
        real[names] = np.nan
        return ps.target_weights(replace(noise, extra={**noise.extra, "real_rate": real}), CFG7, HYP).loc[d]
    assert without(["FX JPY"])["FX JPY"] == 0 and (without(["FX JPY"]) != 0).sum() >= len(listed) - 2
    assert (without(listed[4:])[listed[:4]] != 0).all()
    assert (without(listed[3:]) == 0).all()                  # three values are too few


def test_each_currency_has_its_own_country():
    pairs = {k: (v["rate"], v["cpi"]) for k, v in CFG7.data["countries"].items()}
    assert pairs == {"AUD": ("Australia",) * 2, "BRE": ("Brazil",) * 2, "CAD": ("Canada",) * 2, "CHF": ("Switzerland",) * 2,
                     "EUR": ("Euro", "Germany"), "GBP": ("United Kingdom",) * 2, "INR": ("India",) * 2, "JPY": ("Japan",) * 2,
                     "MXP": ("Mexico",) * 2, "NOK": ("Norway",) * 2, "NZD": ("New Zealand",) * 2, "SEK": ("Sweden",) * 2,
                     "ZAR": ("South Africa",) * 2}
    assert CFG7.data["countries"]["EUR"]["before"] == "Germany" and CFG7.data["countries"]["EUR"]["conversion"] == 1.95583
    assert CFG7.data["countries"]["BRE"]["since"] == "1996-04-01"


def test_real_rates_before_a_currency_reform_are_ignored():
    cfg = {"countries": {"JPY": {**SMALL["countries"]["JPY"], "since": "2005-04-01"}}}
    real = cu.real_rates(*files(), cfg, pd.bdate_range("2004-01-01", "2006-12-29", tz="UTC"))["FX JPY"]
    assert real.first_valid_index() == day("2005-04-01") and real[day("2005-04-01"):].notna().all()


def test_the_rule_waits_for_four_currencies_and_is_causal(noise):
    w = ps.target_weights(noise, CFG7, HYP)
    assert (w.loc[:"1977-12"] == 0).all().all() and (w.loc["1979":"1986"] != 0).sum(axis=1).eq(4).all()
    assert w.abs().sum(axis=1).max() <= 4 + 1e-9 and w.abs().max().max() <= 1
    assert ps.check_causal(noise, CFG7, HYP, w)["passed"]


def test_currency_settings_belong_together():
    data = {**RAW7["data"], "extras": ["carry", "roll", "cost", "traded"]}
    with pytest.raises(ValueError, match="real_rate"):
        ps.StudyConfig(**{**RAW7, "data": data})
    with pytest.raises(ValueError, match="belong together"):
        ps.StudyConfig(**{**RAW7, "data": {**RAW7["data"], "source": "futures"}})


def test_noise_is_rejected_and_a_strong_planted_premium_passes(noise):
    quick = CFG7.model_copy(update={"statistics": {**CFG7.statistics, "report_alpha_at_costs": []},
                                    "cost_stress_multipliers": [2.0]})
    bad = ps.evaluate(noise, quick, GATES, 7, 15)
    row = bad["hypotheses"]["currency_value"]
    always = ps.run_futures(noise, ps._all_long(ps.Signals(noise, CFG7), HYP.params), day("1980-01-01"), day("2024-03-22"), 0.0,
                            100_000.0, 4.0, 0.10, 261)       # the alpha is measured against holding all of them, before costs
    assert row["benchmarks"]["universe_sharpe"] == pytest.approx(ps.sharpe(always.returns.to_numpy(), 261))
    assert bad["output"] == "NO TRADE" and not row["hard_gates"]["alpha_after_market"] and row["lookahead"]["passed"]
    good = ps.evaluate(currency_panel(3, 2.0), quick, GATES, 7, 15)["hypotheses"]["currency_value"]
    assert good["hard_gates"]["alpha_after_market"] and good["hard_gates"]["sharpe"]
    assert good["metrics"]["sharpe"] > row["metrics"]["sharpe"] + 0.8
