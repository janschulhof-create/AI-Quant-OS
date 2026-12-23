"""Kernel filter of the AI-code sandbox. The attacks run WITHOUT the static check and the Python audit hook, so only the
kernel can stop them. All strategy code here is a HAND-WRITTEN TEST FIXTURE; market data is SYNTHETIC."""
import base64
import json
import os
import platform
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


FILTER_DUMP = """
import sys; sys.path.insert(0, sys.argv[1])
import json, _sandbox_runner as r
insns = r._kernel_filter().keep[0]
print(json.dumps([[i.code, i.jt, i.jf, i.k] for i in insns]))
"""
KILL, EPERM, ALLOW = 0x80000000, 0x00050001, 0x7FFF0000


def _verdict(prog: list, arch: int, nr: int, prot: int = 0) -> int:
    """Interpret the few classic BPF instructions the filter uses, on one `struct seccomp_data`."""
    pc, a, words = 0, 0, {0: nr, 4: arch, 32: prot}
    while True:
        op, jt, jf, k = prog[pc]
        pc += 1
        if op == 0x20:
            a = words[k]
        elif op == 0x06:
            return k
        else:
            pc += jt if {0x15: a == k, 0x45: bool(a & k)}[op] else jf


def test_the_filter_program_allows_exactly_the_reviewed_calls():
    if platform.machine() != "x86_64":
        pytest.skip("numbers below are for x86_64")
    env = {"PATH": os.environ["PATH"], "AIQ_SBX_SITE": os.pathsep.join(p for p in sys.path if p.endswith("site-packages"))}
    p = subprocess.run([sys.executable, "-c", FILTER_DUMP, str(RUNNER.parent)], env=env, text=True, capture_output=True)
    prog, x86 = json.loads(p.stdout), 0xC000003E
    # read write close fstat lseek mmap mprotect munmap brk rt_sig* sched_yield mremap madvise nanosleep getpid exit
    # gettimeofday getrusage sysinfo sigaltstack gettid futex sched_getaffinity restart_syscall clock_* exit_group
    # getcpu getrandom rseq. Extending this list needs a security review.
    reviewed = {0, 1, 3, 5, 8, 9, 10, 11, 12, 13, 14, 15, 24, 25, 28, 35, 39, 60, 96, 98, 99, 131, 186, 202, 204, 219,
                228, 229, 230, 231, 309, 318, 334}
    assert {n for n in range(1024) if _verdict(prog, x86, n) == ALLOW} == reviewed
    assert {_verdict(prog, x86, n) for n in set(range(1024)) - reviewed} == {EPERM}
    assert {_verdict(prog, x86, n | 0x40000000) for n in range(1024)} == {EPERM}                    # x32 ABI
    assert {_verdict(prog, arch, n) for arch in (0x40000003, 0xC00000B7) for n in range(512)} == {KILL}     # i386, arm
    assert {_verdict(prog, x86, n, prot) for n in (9, 10) for prot in (4, 5, 7)} == {EPERM}         # executable memory


def test_strategy_process_holds_only_its_reply_pipe(monkeypatch):
    body = """fds = []
    for fd in range(64):
        try:
            st = os.fstat(fd)
        except OSError:
            continue
        fds.append((fd, st.st_rdev == os.makedev(1, 3)))
    return df['close'] * 0 + float(fds == [(0, True), (1, True), (2, True), (3, False)])"""
    monkeypatch.setattr(sandbox, "check_code", lambda code: {"n": [1]})
    top = "os = pd.io.common.os\nOSError = os.error"
    code = f"import pandas as pd\n{top}\ndef signal(df, n):\n    {body}\n"
    w = SandboxWorker(code, synthetic_ohlcv(n=5, seed=1))
    try:
        assert w.exposure({"n": 1}, 5).tolist() == [1.0] * 5
    finally:
        w.close()


def test_strategy_process_inherits_no_memory_of_earlier_requests(tmp_path, monkeypatch):
    """An instrumented copy of the runner searches the whole memory of the strategy process, before the filter closes
    /proc, for a price only the first request contains (raw or as transmitted)."""
    df = synthetic_ohlcv(n=60, seed=1)
    price = df["close"].to_numpy(dtype="<f8")[45:55].tobytes()
    # three base64 alignments, without the characters that depend on the neighbours
    forms = [price[:16]] + [base64.b64encode(b"\0" * k + price)[4:-4] for k in range(3)]
    # the scanner holds the patterns only reversed, so that it cannot find itself
    scan = f"""                backwards = {[f[::-1] for f in forms]!r}
                with open("/proc/self/maps") as maps, open("/proc/self/mem", "rb", 0) as mem:
                    for m in maps:
                        lo, hi = (int(x, 16) for x in m.split()[0].split("-"))
                        if m.split()[1].startswith("rw") and "[v" not in m:
                            mem.seek(lo)
                            block = np.frombuffer(mem.read(hi - lo), dtype=np.uint8)
                            for f in backwards:
                                at = np.flatnonzero(block[: -len(f)] == f[-1])
                                for i in range(1, len(f)):
                                    at = at[block[at + i] == f[-1 - i]]
                                if len(at):
                                    raise RuntimeError("remnant found")
                            del block
                install()
"""
    src = RUNNER.read_text().replace("                install()\n", scan).replace("        _lock_down()\n", "")
    src = src.replace('AIQ_SBX_DROP") == "1"', 'AIQ_SBX_DROP") == "x"')
    assert src.count("remnant found") == 1
    (tmp_path / RUNNER.name).write_text(src)
    monkeypatch.setattr(sandbox, "__file__", str(tmp_path / "sandbox.py"))
    w = SandboxWorker(sandbox._CHECK, df, cpu_seconds=60)
    try:
        with pytest.raises(SandboxError, match="remnant found"):        # control: the scan does find it
            w.exposure({"n": 1}, 60)
        assert w.exposure({"n": 1}, 10).sum() == 10
    finally:
        w.close()


@pytest.mark.parametrize("signal", ["def signal(df, n): break", "def signal(df, n, n): return df['close']"])
def test_code_that_does_not_compile_is_the_strategys_fault(signal):
    """Accepted by ast.parse, refused by compile: must go back to the AI for repair, not count as a broken host."""
    with pytest.raises(SandboxError, match="SyntaxError"):
        SandboxWorker("PARAMS = {'n': [1]}\n" + signal, synthetic_ohlcv(n=5, seed=1))


def test_module_code_cannot_pose_as_a_broken_host_or_flood_the_error(monkeypatch):
    forged = json.dumps({"ok": False, "unavailable": True, "error": "x" * 100_000})
    with pytest.raises(SandboxError) as e:
        _run("return df['close'] * 0", monkeypatch, top=f"os.write(3, {forged!r}.encode()); os._exit(0)")
    assert len(str(e.value)) < 3000


def test_every_request_has_its_own_supervisor_and_close_leaves_no_process(tmp_path, monkeypatch):
    src, read = RUNNER.read_text(), "        line = sys.stdin.readline()\n"
    assert src.count(read) == 1
    report = '        _say(json.dumps({"ok": False, "error": f"{os.getpid()} {os.getppid()}"}))\n        return True\n'
    (tmp_path / RUNNER.name).write_text(src.replace(read, read + "        if not line:\n            return False\n" + report))
    monkeypatch.setattr(sandbox, "__file__", str(tmp_path / "sandbox.py"))
    w = SandboxWorker(sandbox._CHECK, synthetic_ohlcv(n=5, seed=1))
    seen = []
    for _ in range(3):
        with pytest.raises(SandboxError) as e:
            w.exposure({"n": 1}, 5)
        seen.append(tuple(int(x) for x in str(e.value).split()[-2:]))
    assert len({pid for pid, _ in seen}) == 3 and {parent for _, parent in seen} == {w.proc.pid}
    w.close()
    assert w.proc.returncode == 0       # ended by itself, so it reaped its supervisor; not killed
