import numpy as np
import pandas as pd
import pytest

from aiq.backtesting.costs import CostModel, ExecutionConstraints
from aiq.backtesting.engine import run_backtest
from aiq.backtesting.metrics import compute_metrics
from aiq.strategies.library import BENCHMARKS, STRATEGIES

ZERO = CostModel(fee_bps=0, half_spread_bps=0, slippage_bps=0)


def test_cash_benchmark_is_flat(ohlcv):
    res = run_backtest(ohlcv, BENCHMARKS["bench_cash"]().target_exposure(ohlcv))
    assert res.equity.iloc[-1] == res.initial_cash and not res.fills


def test_buy_and_hold_tracks_price_from_next_open_without_costs(ohlcv):
    res = run_backtest(ohlcv, pd.Series(1.0, index=ohlcv.index), ZERO,
                       ExecutionConstraints(qty_step=1e-12, min_notional=0))
    # signal at close of bar 0, fill at open of bar 1
    assert res.fills[0].ts == ohlcv.index[1] and res.fills[0].price == ohlcv["open"].iloc[1]
    expected = res.initial_cash * ohlcv["close"].iloc[-1] / ohlcv["open"].iloc[1]
    assert res.equity.iloc[-1] == pytest.approx(expected, rel=1e-9)


def test_transaction_cost_accounting_is_exact(ohlcv):
    costs = CostModel(fee_bps=10, half_spread_bps=2, slippage_bps=3)
    tgt = pd.Series(0.0, index=ohlcv.index)
    tgt.iloc[10:20] = 1.0
    res = run_backtest(ohlcv, tgt, costs, ExecutionConstraints(qty_step=1e-12, min_notional=0))
    buy, sell = res.fills
    assert buy.price == pytest.approx(ohlcv["open"].iloc[11] * 1.0005)
    assert sell.price == pytest.approx(ohlcv["open"].iloc[21] * 0.9995)
    assert buy.fee == pytest.approx(buy.qty * buy.price * 0.001)
    final_cash = res.initial_cash - buy.qty * buy.price - buy.fee + sell.qty * sell.price - sell.fee
    assert res.equity.iloc[-1] == pytest.approx(final_cash)
    assert res.total_fees == pytest.approx(buy.fee + sell.fee)
    assert res.trades["pnl"].iloc[0] == pytest.approx(final_cash - res.initial_cash)


def test_no_leverage_no_short_and_bounds(ohlcv):
    with pytest.raises(ValueError):
        run_backtest(ohlcv, pd.Series(1.5, index=ohlcv.index))
    with pytest.raises(ValueError):
        run_backtest(ohlcv, pd.Series(-1.0, index=ohlcv.index))
    res = run_backtest(ohlcv, pd.Series(1.0, index=ohlcv.index))
    assert (res.equity > 0).all() and res.exposure.max() <= 1.0 + 1e-9


def test_min_notional_and_participation_cap(ohlcv):
    df = ohlcv.copy()
    df["quote_volume"] = 1000.0  # 1% participation -> max 10 quote per bar
    res = run_backtest(df, pd.Series(1.0, index=df.index), constraints=ExecutionConstraints(min_notional=50))
    assert not res.fills and res.skipped_orders > 0


def test_execution_delay(ohlcv):
    tgt = pd.Series(0.0, index=ohlcv.index)
    tgt.iloc[5:] = 1.0
    res = run_backtest(ohlcv, tgt, constraints=ExecutionConstraints(execution_delay_bars=3))
    assert res.fills[0].ts == ohlcv.index[8]


@pytest.mark.parametrize("name", list(STRATEGIES))
def test_backtests_are_reproducible(ohlcv, name):
    s = STRATEGIES[name]()
    a = run_backtest(ohlcv, s.target_exposure(ohlcv))
    b = run_backtest(ohlcv, STRATEGIES[name]().target_exposure(ohlcv))
    assert a.equity.equals(b.equity) and len(a.fills) == len(b.fills)
    m = compute_metrics(a, 365, bootstrap_block=10)
    assert np.isfinite(m["sharpe"]) and m["max_drawdown"] <= 0
