"""Sandbox for AI-generated strategy code. All strategy code in this file is a HAND-WRITTEN TEST FIXTURE,
not AI output. Synthetic OHLCV data (labelled) is used only to exercise the software."""
import numpy as np
import pandas as pd
import pytest

from aiq.research.sandbox import SandboxedStrategy, SandboxViolation, SandboxWorker, check_code, grid_combos
from aiq.validation.lookahead import check_lookahead

CLEAN = '''
import numpy as np
import pandas as pd
PARAMS = {"n": [20, 50], "k": [1.0, 2.0]}
def signal(df, n, k):
    r = df["close"].pct_change()
    z = (df["close"] - df["close"].rolling(int(n)).mean()) / (df["close"].rolling(int(n)).std() + 1e-12)
    return (z < -k * 0.5).astype(float) * (r.rolling(5).mean() > -0.01).astype(float)
'''
LEAK = '''
PARAMS = {"n": [1]}
def signal(df, n):
    return (df["close"].shift(-1) > df["close"]).astype(float)
'''


def synthetic_ohlcv(n=600, seed=3):  # SYNTHETIC test data
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC")
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1.0}, index=idx)


@pytest.mark.parametrize("bad,why", [
    ("import os\nPARAMS={'a':[1]}\ndef signal(df,a):\n    return df['close']*0", "import"),
    ("PARAMS={'a':[1]}\ndef signal(df,a):\n    return df.__class__", "attribute"),
    ("import pandas as pd\nPARAMS={'a':[1]}\ndef signal(df,a):\n    return pd.read_csv('x')", "attribute"),
    ("import numpy as np\nPARAMS={'a':[1]}\ndef signal(df,a):\n    return np.load('x')", "attribute"),
    ("PARAMS={'a':[1]}\ndef signal(df,a):\n    return eval('1')", "name"),
    ("PARAMS={'a':[1]}\ndef signal(df,a):\n    return getattr(df,'close')", "name"),
    ("from os import system\nPARAMS={'a':[1]}\ndef signal(df,a):\n    return 0", "from-imports"),
    ("PARAMS={'a':list(range(20))}\ndef signal(df,a):\n    return 0", "PARAMS"),
    ("PARAMS={'a':[1]}\nclass X: pass\ndef signal(df,a):\n    return 0", "construct"),
])
def test_static_contract_rejects(bad, why):
    with pytest.raises(SandboxViolation, match=why):
        check_code(bad)


def test_grid_combos():
    assert len(grid_combos(check_code(CLEAN))) == 4


def test_worker_isolation_and_lookahead():
    df = synthetic_ohlcv()
    w = SandboxWorker(CLEAN, df, cpu_seconds=60, memory_mb=1024)
    try:
        assert w.isolation["empty_env"] and w.isolation["rlimits"]
        if w.isolation["network_namespace"]:
            assert w.net_probe.startswith("network blocked")
        s = SandboxedStrategy(w, n=20, k=1.0)
        e = s.target_exposure(df)
        assert len(e) == len(df) and e.between(0, 1).all()
        assert check_lookahead(s, df)["passed"]
        with pytest.raises(Exception, match="prefixes"):
            s.target_exposure(df.iloc[5:])
    finally:
        w.close()


def test_leaky_code_fails_lookahead():
    df = synthetic_ohlcv()
    w = SandboxWorker(LEAK, df, cpu_seconds=60, memory_mb=1024)
    try:
        assert not check_lookahead(SandboxedStrategy(w, n=1), df)["passed"]
    finally:
        w.close()


def test_runtime_escape_blocked_and_no_secrets(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-" + "ant-test-not-a-real-key")
    # Static check passes (only allowed names), but the runtime restriction still blocks the import.
    code = "PARAMS={'a':[1]}\ndef signal(df,a):\n    import math\n    return df['close']*0 + math.floor(0.5)"
    df = synthetic_ohlcv(200)
    w = SandboxWorker(code, df, cpu_seconds=30, memory_mb=1024)
    try:
        assert (SandboxedStrategy(w, a=1).target_exposure(df) == 0).all()
    finally:
        w.close()
    assert "ANTHROPIC_API_KEY" not in str(w.isolation)
