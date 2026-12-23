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


@pytest.fixture
def fresh_db(pg_url):
    """A brand-new, empty PostgreSQL database (dropped afterwards)."""
    import uuid

    from sqlalchemy import create_engine, text
    name = f"aiq_mig_{uuid.uuid4().hex[:10]}"
    admin = create_engine(pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    url = pg_url.rsplit("/", 1)[0] + "/" + name
    yield url
    with admin.connect() as c:
        c.execute(text(f"""SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='{name}'
                           AND pid <> pg_backend_pid()"""))
        c.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    admin.dispose()


@pytest.fixture(autouse=True)
def _no_real_llm_or_network(request, monkeypatch):
    """Tests never spend money or depend on the network unless marked `real_llm` / `network`.
    The real-API integration test (tests/real/) is opt-in and needs an explicit credential."""
    if request.node.get_closest_marker("real_llm") is None:
        for k in ("ANTHROPIC_API_KEY", "AIQ_ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY_FILE",
                  "ANTHROPIC_AUTH_TOKEN_FILE", "AIQ_LLM_ENABLED"):   # tests set the kill switch explicitly
            monkeypatch.delenv(k, raising=False)
    if request.node.get_closest_marker("network") is None and request.node.get_closest_marker("real_llm") is None:
        import aiq.research.sources as src

        def offline(*a, **k):
            raise src.SourceError("network disabled in tests (mark with @pytest.mark.network)")
        monkeypatch.setattr(src, "_get", offline)



class OwnerKit:
    """TEST owner key pair (generated per test, never persisted outside tmp). Signs owner authorisations."""

    def __init__(self, tmp_path):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.key = Ed25519PrivateKey.generate()
        pub = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        import base64
        self.entry = {"key_id": "test-owner", "public_key": base64.b64encode(pub).decode()}
        self.config_dir = tmp_path / "owner_config"
        self.install(self.config_dir)

    def install(self, config_dir):
        import yaml
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "owner_keys.yaml").write_text(yaml.safe_dump({"keys": [self.entry]}))
        return config_dir

    def verifier(self, sf=None, config_dir=None):
        from aiq.security.owner_auth import OwnerVerifier
        return OwnerVerifier(config_dir or self.config_dir, sf)

    def token(self, action, scope, **kw):
        from aiq.security.owner_auth import sign_authorization
        return sign_authorization(self.key, "test-owner", action, scope, **kw)


@pytest.fixture
def owner(tmp_path):
    return OwnerKit(tmp_path)


def signed_reinstatement(reg, owner, strategy_id: str, reason: str = "owner reinstated after review (test)") -> None:
    """SUSPENDED -> PAPER_TRADING with a TEST owner's signature."""
    from aiq.registry.db import Registry
    from aiq.registry.lifecycle import Actor, State
    Registry(reg.sf, verifier=owner.verifier(reg.sf)).transition(
        strategy_id, State.PAPER_TRADING, Actor.OWNER, reason,
        owner_token=owner.token("lifecycle.owner_transition",
                                {"strategy_id": strategy_id, "version_id": None, "target": "PAPER_TRADING"}))
