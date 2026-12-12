import pytest

from aiq.strategies.base import Strategy
from aiq.strategies.library import BENCHMARKS, STRATEGIES
from aiq.validation.lookahead import check_lookahead


class LeakyStrategy(Strategy):
    name = "leaky"
    family = "test"
    rationale = source = ""
    known_weaknesses = []
    default_params = {}
    param_grid = {}

    def _exposure(self, df):  # uses NEXT bar's close: look-ahead bias
        return (df["close"].shift(-1) > df["close"]).astype(float)


class CenteredLeak(Strategy):
    name = "centered"
    family = "test"
    rationale = source = ""
    known_weaknesses = []
    default_params = {"n": 10}
    param_grid = {}

    def _exposure(self, df):  # centered rolling window peeks into the future
        return (df["close"] > df["close"].rolling(self.params["n"], center=True).mean()).astype(float)


@pytest.mark.parametrize("cls", list(STRATEGIES.values()) + list(BENCHMARKS.values()))
def test_library_strategies_are_causal(ohlcv, cls):
    assert check_lookahead(cls(), ohlcv)["passed"]


@pytest.mark.parametrize("cls", [LeakyStrategy, CenteredLeak])
def test_leaky_strategies_are_detected(ohlcv, cls):
    res = check_lookahead(cls(), ohlcv)
    assert not res["passed"] and res["violations"]
