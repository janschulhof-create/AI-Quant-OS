import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from aiq.registry.db import Registry, make_session_factory

REPO = Path(__file__).resolve().parents[1]


def synthetic_ohlcv(n=600, seed=1, freq="1D", start="2020-01-01", drift=0.0005, vol=0.02):
    """SYNTHETIC data for software tests only. Never used for research results."""
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, vol, n)
    close = 100 * np.exp(np.cumsum(r))
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.01, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.01, n))
    idx = pd.date_range(start, periods=n, freq=freq, tz="UTC", name="ts")
    vol_q = np.full(n, 1e9)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol_q / close,
                         "quote_volume": vol_q, "trades": np.full(n, 1000)}, index=idx)


@pytest.fixture
def ohlcv():
    return synthetic_ohlcv()


@pytest.fixture
def registry(tmp_path):
    return Registry(make_session_factory(f"sqlite:///{tmp_path / 'reg.db'}"))


@pytest.fixture
def pg_url():
    url = os.environ.get("AIQ_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AIQ_TEST_DATABASE_URL not set")
    return url


@pytest.fixture(autouse=True)
def _no_real_llm_or_network(request, monkeypatch):
    """Tests never spend money or depend on the network unless marked `real_llm` / `network`.
    The real-API integration test (tests/real/) is opt-in and needs an explicit credential."""
    if request.node.get_closest_marker("real_llm") is None:
        for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY_FILE", "ANTHROPIC_AUTH_TOKEN_FILE"):
            monkeypatch.delenv(k, raising=False)
    if request.node.get_closest_marker("network") is None and request.node.get_closest_marker("real_llm") is None:
        import aiq.research.sources as src

        def offline(*a, **k):
            raise src.SourceError("network disabled in tests (mark with @pytest.mark.network)")
        monkeypatch.setattr(src, "_get", offline)


_CREDENTIAL_VARS = ("ANTHROPIC_API_KEY", "AIQ_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY_FILE")


@pytest.fixture(autouse=True)
def _no_real_credentials(request, monkeypatch):
    """Hermetic tests: a real Anthropic key in the host environment (e.g. a cloud session that has
    AIQ_ANTHROPIC_API_KEY) must not change test outcomes or cause billed calls. Only tests marked real_llm see it."""
    if request.node.get_closest_marker("real_llm") is None:
        for k in _CREDENTIAL_VARS:
            monkeypatch.delenv(k, raising=False)
