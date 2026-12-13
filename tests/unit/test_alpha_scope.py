import pytest

from aiq.agents.alpha_discovery import Hypothesis, ScopeViolation, check_scope


def _h(symbols, timeframes=("1D",)):
    return Hypothesis(title="test hypothesis", family="momentum", source_citation="https://example.org/x",
                      economic_rationale="a rationale that is long enough", expected_market_conditions="trending",
                      entry_rule="enter long", exit_rule="exit flat", symbols=list(symbols), timeframes=list(timeframes),
                      required_data=["ohlcv"], long_only=True, uses_leverage=False, known_weaknesses=["costs"],
                      validation_method="walk-forward OOS")


def test_pair_spelling_is_normalised_but_universe_still_enforced():
    h = _h(["BTC/USDT", "eth-usdt"])
    assert h.symbols == ["BTCUSDT", "ETHUSDT"] and h.timeframes == ["1d"]
    check_scope(h, {"BTCUSDT", "ETHUSDT"}, {"1h", "4h", "1d"})
    with pytest.raises(ScopeViolation):
        check_scope(_h(["SOL/USDT"]), {"BTCUSDT", "ETHUSDT"}, {"1d"})
