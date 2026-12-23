"""Kernel filter of the AI-code sandbox. The attacks run WITHOUT the static check and the Python audit hook, so only the
kernel can stop them. All strategy code here is a HAND-WRITTEN TEST FIXTURE; market data is SYNTHETIC."""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from aiq.research import sandbox
from aiq.research.sandbox import SandboxedStrategy, SandboxError, SandboxUnavailable, SandboxWorker, verify_isolation
from tests.conftest import synthetic_ohlcv

RUNNER = Path(sandbox.__file__).with_name("_sandbox_runner.py")

# Native-level attacks from a strategy process, with or without the filter.
ATTACK = '''
import sys; sys.path.insert(0, sys.argv[1])
import ctypes, errno, json, mmap, os, signal, socket
import _sandbox_runner as runner
install, parent, target = runner._kernel_filter(), os.getpid(), sys.argv[3]
r, w = os.pipe()

def fork():
    if (pid := os.fork()) == 0:
        os._exit(0)
    os.waitpid(pid, 0)

def execute():
    if ctypes.CDLL(None, use_errno=True).execve(None, None, None) == -1 and ctypes.get_errno() == errno.EPERM:
        raise PermissionError
attacks = {
    "read the secrets of the parent": lambda: open(f"/proc/{parent}/environ", "rb").read().index(b"FAKE-SECRET"),
    "read a file": lambda: open(target).read(),
    "write a file": lambda: open(target + ".new", "w").close(),
    "delete a file": lambda: os.unlink(target + ".victim"),
    "list a directory": lambda: os.listdir("/"),
    "open an internet socket": lambda: socket.socket(socket.AF_INET).close(),
    "open a unix socket": lambda: socket.socket(socket.AF_UNIX).close(),
    "start a process": fork,
    "execute a program": execute,
    "signal the parent": lambda: os.kill(parent, 0),
    "map executable memory": lambda: mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_EXEC).close(),
}
if os.fork() == 0:
    if sys.argv[2] == "filtered":
        install()
    out = {}
    for name, attack in attacks.items():
        try:
            attack()
            out[name] = "succeeded"
        except PermissionError:
            out[name] = "refused"
    out["compute"] = float(runner.pd.Series(range(100)).rolling(5).mean().sum())
    os.write(w, json.dumps(out).encode())
    os._exit(0)
os.close(w)
print(os.read(r, 65536).decode())
'''


def _attack(tmp_path, mode: str) -> dict:
    target = tmp_path / "file"
    target.write_text("x")
    Path(f"{target}.victim").write_text("x")
    env = {"PATH": os.environ["PATH"], "TOKEN": "FAKE-SECRET", "OPENBLAS_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "AIQ_SBX_SITE": os.pathsep.join(p for p in sys.path if p.endswith("site-packages"))}
    p = subprocess.run([sys.executable, "-c", ATTACK, str(RUNNER.parent), mode, str(target)], env=env, text=True,
                       capture_output=True, timeout=60)
    assert p.returncode == 0 and p.stdout.strip(), p.stderr
    return json.loads(p.stdout)


def test_kernel_refuses_native_attacks(tmp_path):
    out = _attack(tmp_path, "filtered")
    assert out.pop("compute") > 0
    assert set(out.values()) == {"refused"}, out


def test_the_same_attacks_succeed_without_the_filter(tmp_path):
    """Control: otherwise the test above could pass because of something else on this host."""
    out = _attack(tmp_path, "unfiltered")
    out.pop("compute")
    assert set(out.values()) == {"succeeded"}, out


def _run(body: str, monkeypatch, n: int = 60, top: str = "") -> np.ndarray:
    """One request to a real worker whose static check is switched off."""
    monkeypatch.setattr(sandbox, "check_code", lambda code: {"n": [1]})
    code = f"import pandas as pd\nos = pd.io.common.os\nPARAMS = {{'n': [1]}}\n{top}\ndef signal(df, n):\n    {body}\n"
    w = SandboxWorker(code, synthetic_ohlcv(n=n, seed=1), cpu_seconds=60)
    try:
        return w.exposure({"n": 1}, n)
    finally:
        w.close()


@pytest.mark.parametrize("call", ["os.fork()", "os.stat('/etc/passwd')", "os.setsid()"])
def test_calls_the_audit_hook_does_not_see_are_refused_in_a_real_worker(call, monkeypatch):
    with pytest.raises(SandboxError, match="PermissionError"):
        _run(f"x = {call}; return df['close'] * 0", monkeypatch)


@pytest.mark.parametrize("reply,error", [
    ('{"ok": true, "values": [0.5, 0.5, 0.5]}\n{"ok": true, "values": [1.0, 1.0, 1.0]}', "malformed"),
    ('{"ok": true, "values": [0.5, 0.5, 0.5]}\r{"ok": true, "values": [1.0, 1.0, 1.0]}', "malformed"),
    ('{"ok": true, "values": [5.0, 0.5, 0.5]}', "outside"),
    ('{"ok": true, "values": [NaN, 0.5, 0.5]}', "outside"),
    ('{"ok": true, "values": [0.5]}', "shape"),
    ('{"ok": true, "values": {"a": 1}}', "malformed"),
    ('{"ok": true}', "malformed"),
    ('[1, 2]', "malformed"),
    ('not json', "malformed"),
])
def test_forged_replies_are_rejected(reply, error, monkeypatch):
    """Native code can write to the reply pipe. It may choose its own exposure, nothing else."""
    with pytest.raises(SandboxError, match=error):
        _run(f"os.write(3, {reply!r}.encode()); os._exit(0)", monkeypatch, n=3)


def test_strategy_module_code_runs_under_the_filter_too(monkeypatch):
    with pytest.raises(SandboxError, match="Operation not permitted|PermissionError"):
        _run("return df['close'] * 0", monkeypatch, top="os.fork()")


def test_pandas_features_with_deferred_imports_still_work():
    """Nothing can be imported from disk under the filter, so the runner loads these modules up front."""
    code = '''
import numpy as np
import pandas as pd
PARAMS = {"n": [9]}
def signal(df, n):
    c, v = df["close"], df["volume"]
    x = c.rolling(n, win_type="gaussian").mean(std=2).fillna(0) + c.corr(v, method="spearman") + c.corr(v, method="kendall")
    x = x + c.where(c > c.median()).interpolate(method="cubic").fillna(0) + np.abs(np.fft.fft(c.to_numpy()))
    x = x + df.pivot_table(index=df.index.month, values="close")["close"].mean() + df.describe().loc["mean", "close"]
    x = x + np.linalg.svd(np.ones((200, 200)))[1][0] + np.random.default_rng(1).normal() + len(df.to_dict())
    return (x > x.rolling(n).mean()).astype(float)
'''
    df = synthetic_ohlcv(n=300, seed=1)
    df["volume"] = np.random.default_rng(2).uniform(1, 2, len(df))
    ns: dict = {}
    exec(code, ns)  # noqa: S102 - hand-written fixture above
    w = SandboxWorker(code, df, cpu_seconds=60)
    try:
        got = SandboxedStrategy(w, n=9).target_exposure(df)
    finally:
        w.close()
    assert got.to_numpy() == pytest.approx(ns["signal"](df, 9).to_numpy()) and 0 < got.mean() < 1


def test_isolation_is_verified_and_recorded():
    iso = verify_isolation(fresh=True)
    assert iso["seccomp"] is True and iso["net_probe"].startswith("network blocked")


@pytest.mark.parametrize("old,new,error", [
    ('ARCHES = {"x86_64"', 'ARCHES = {"other"', "no kernel filter|KernelFilterError"),       # unsupported machine
    ('"read": (0, 63),', '"read": (0, 63), "oops": (257, 56),', "does not block openat"),     # filter with a hole
    ("prctl(22, 2,", "prctl(22, 9,", "refused by this host"),                                 # kernel says no
])
def test_no_strategy_runs_without_an_enforced_filter(old, new, error, tmp_path, monkeypatch):
    src = RUNNER.read_text()
    if "ARCHES" in old:
        src = src.replace('"aarch64": (1,', '"other2": (1,')
    assert old in src
    (tmp_path / RUNNER.name).write_text(src.replace(old, new))
    monkeypatch.setattr(sandbox, "__file__", str(tmp_path / "sandbox.py"))
    with pytest.raises(SandboxUnavailable, match=error):
        verify_isolation(fresh=True)
