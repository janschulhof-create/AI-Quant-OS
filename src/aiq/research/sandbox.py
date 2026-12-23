"""Isolated execution of AI-generated strategy code.

Layers (defence in depth; any layer alone should stop a typical attack):
1. Static contract check (AST): only `import numpy`, `import pandas`, `import math`; no dunder access, no exec/eval/
   open/compile/getattr/globals...; no pandas/numpy I/O or eval entry points; size limits. Must define
   `PARAMS: dict[str, list]` (<= 16 combinations) and `signal(df, **params) -> exposure series`.
2. Separate OS process (`python -I`), empty working directory, empty environment (no secrets), restricted builtins,
   import hook that only admits numpy/pandas/math.
3. Resource limits: CPU seconds, address space, file size, open files. Dropped to user `nobody` when started as root.
4. Kernel filter (seccomp, installed by the worker itself, needs no privileges, works in an unprivileged container):
   strategy code runs only in processes that can compute, allocate memory and write their reply. Opening files,
   sockets, new processes, signals, reading other processes and new executable memory are refused by the kernel, also
   for native code. Mandatory: on a host that cannot enforce it, nothing runs (`SandboxUnavailable`).
5. Network namespace without interfaces (`unshare -n`) when the host allows it; the isolation level actually
   achieved is recorded with every result (Docker's default profile does not allow it).
The worker is persistent for one evaluation: data and code are loaded once, then exposures for (params, prefix
length) requests are computed. Outputs are validated (finite, in [0, 1], aligned index).
Each request gets its own process, which inherits no memory of other requests. Not closed: a hostile strategy could
still signal a few bits between requests through its run time (it can read the clock).
"""
from __future__ import annotations

import ast
import base64
import hashlib
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..strategies.base import Strategy

ALLOWED_IMPORTS = {"numpy", "pandas", "math"}
BANNED_NAMES = {"exec", "eval", "compile", "open", "__import__", "globals", "locals", "vars", "getattr", "setattr",
                "delattr", "input", "breakpoint", "help", "dir", "memoryview", "type", "object", "super", "classmethod",
                "staticmethod", "property", "exit", "quit", "print"}
BANNED_ATTRS = {"eval", "query", "load", "loads", "save", "savez", "savez_compressed", "fromfile", "tofile", "memmap",
                "ctypes", "pipe", "lib", "testing", "os", "sys", "system", "popen", "io", "api", "core", "f2py",
                "distutils", "frombuffer", "fromregex", "genfromtxt", "loadtxt", "savetxt", "DataSource", "set_option",
                "options", "plotting", "style", "to_clipboard", "read_clipboard"}
IO_ATTR = re.compile(r"^(read_|to_(?!numpy$|list$|dict$|frame$|series$))")
MAX_CODE_CHARS = 20_000
MAX_COMBOS = 16


class SandboxViolation(ValueError):
    pass


class SandboxError(RuntimeError):
    pass


class SandboxUnavailable(RuntimeError):
    """The host cannot provide the mandatory isolation. Not a SandboxError: the strategy code is not at fault, so it
    must not be sent back to the AI for repair."""


def check_code(code: str) -> dict[str, list]:
    """Static contract check. Returns the parameter grid literal. Raises SandboxViolation."""
    if len(code) > MAX_CODE_CHARS:
        raise SandboxViolation("code too long")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise SandboxViolation(f"syntax error: {exc}") from exc
    params = None
    has_signal = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS or "." in a.name:
                    raise SandboxViolation(f"import not allowed: {a.name}")
        elif isinstance(node, ast.ImportFrom):
            raise SandboxViolation("from-imports are not allowed")
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            raise SandboxViolation(f"name not allowed: {node.id}")
        elif isinstance(node, ast.Name) and node.id.startswith("__"):
            raise SandboxViolation(f"dunder name not allowed: {node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in BANNED_ATTRS or IO_ATTR.match(node.attr):
                raise SandboxViolation(f"attribute not allowed: {node.attr}")
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await, ast.Yield, ast.YieldFrom,
                               ast.ClassDef, ast.Try, ast.With, ast.AsyncWith, ast.Raise, ast.Delete)):
            raise SandboxViolation(f"construct not allowed: {type(node).__name__}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value:
            raise SandboxViolation("dunder strings are not allowed")
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "PARAMS" for t in node.targets):
            try:
                params = ast.literal_eval(node.value)
            except ValueError as exc:
                raise SandboxViolation("PARAMS must be a literal dict of lists") from exc
        if isinstance(node, ast.FunctionDef) and node.name == "signal":
            has_signal = True
        if not isinstance(node, (ast.Import, ast.Assign, ast.FunctionDef, ast.Expr)):
            raise SandboxViolation(f"top-level {type(node).__name__} not allowed")
    if not has_signal:
        raise SandboxViolation("missing `def signal(df, **params)`")
    if not isinstance(params, dict) or not params or not all(
            isinstance(k, str) and k.isidentifier() and isinstance(v, list) and 0 < len(v) <= 8 and
            all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v) for k, v in params.items()):
        raise SandboxViolation("PARAMS must map identifiers to non-empty numeric lists (<= 8 values)")
    combos = int(np.prod([len(v) for v in params.values()]))
    if combos > MAX_COMBOS:
        raise SandboxViolation(f"PARAMS grid has {combos} combinations (> {MAX_COMBOS})")
    return params


def _unshare_args() -> list[str] | None:
    """`unshare -n` (root / CAP_SYS_ADMIN) or, as an unprivileged fallback, `unshare -rn` (user + network namespace,
    e.g. a non-root container user where the host allows unprivileged user namespaces). None: not available."""
    exe = shutil.which("unshare")
    if not exe:
        return None
    for flags in (["-n"], ["-r", "-n"]):
        try:
            if subprocess.run([exe, *flags, "true"], capture_output=True, timeout=5).returncode == 0:
                return [exe, *flags]
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def _unshare_available() -> bool:
    return _unshare_args() is not None


SANDBOX_COLUMNS = ["open", "high", "low", "close", "volume"]


class SandboxWorker:
    """One isolated worker process for one code + one dataset."""

    def __init__(self, code: str, df: pd.DataFrame, *, cpu_seconds: int = 300, memory_mb: int = 2048,
                 request_timeout: float = 60.0):
        self.params_grid = check_code(code)
        self.code, self.full, self.timeout = code, df, request_timeout
        self.dir = Path(tempfile.mkdtemp(prefix="aiq-sbx-"))
        (self.dir / "code.py").write_text(code)
        # the bars never touch the disk and are never all in the worker: each request carries only its own prefix
        self._data = df[SANDBOX_COLUMNS].to_numpy(dtype="<f8").T
        self._index = df.index.asi8.astype("<i8")
        runner = Path(__file__).with_name("_sandbox_runner.py")
        shutil.copy(runner, self.dir / "runner.py")
        drop = os.geteuid() == 0
        if drop:
            os.chmod(self.dir, 0o755)  # nosec B103 - read-only for the dropped `nobody` runner
            for f in self.dir.iterdir():
                os.chmod(f, 0o644)
        ns = _unshare_args()
        self.network_isolated = ns is not None
        cmd = (ns or []) + \
              [sys.executable, "-I", "-S", str(self.dir / "runner.py"), str(self.dir)]
        site = [p for p in sys.path if p.endswith("site-packages")]
        env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "OMP_NUM_THREADS": "1",
               "OPENBLAS_NUM_THREADS": "1", "AIQ_SBX_SITE": os.pathsep.join(site), "HOME": str(self.dir),
               "AIQ_SBX_DROP": "1" if drop else "0"}

        def limits():
            import resource
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
            resource.setrlimit(resource.RLIMIT_AS, (memory_mb << 20, memory_mb << 20))
            resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
            os.setsid()
            # The privilege drop happens inside the runner (AIQ_SBX_DROP), after `unshare -n` has created the
            # network namespace: unshare needs CAP_SYS_ADMIN, so dropping here first would make it fail.

        self.isolation = {"process": True, "empty_env": True, "rlimits": True, "dropped_to_nobody": drop,
                          "network_namespace": self.network_isolated, "static_check": True}
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     cwd=self.dir, env=env, preexec_fn=limits, text=True)
        self.cpu_seconds, self.cpu_used = cpu_seconds, 0.0
        hello = self._read()
        if hello.get("unavailable"):
            self.close()
            raise SandboxUnavailable(f"sandbox isolation unavailable: {str(hello.get('error'))[:2000]}")
        if hello.get("ok") is not True or hello.get("seccomp") is not True:
            self.close()
            raise SandboxError(f"sandbox failed to start: {str(hello.get('error'))[:2000]}")
        self.isolation["seccomp"] = True
        self.net_probe = hello.get("net_probe")

    def _read(self) -> dict:
        import select
        r, _, _ = select.select([self.proc.stdout], [], [], self.timeout)
        if not r:
            self.close()
            raise SandboxError("sandbox timed out")
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read()[-2000:] if self.proc.stderr else ""
            self.close()
            raise SandboxError(f"sandbox exited (code {self.proc.poll()}): {err}")
        try:
            cpu, reply = line.split(" ", 1)
            self.cpu_used += float(cpu)
            out = json.loads(reply)
        except (ValueError, RecursionError) as exc:
            self.close()
            raise SandboxError("malformed sandbox reply") from exc
        if not isinstance(out, dict):
            self.close()
            raise SandboxError("malformed sandbox reply")
        return out

    def exposure(self, params: dict, n_rows: int) -> np.ndarray:
        # Counted here and not in the worker, where it would tell one request about the ones before. A request may
        # exceed the rest of the budget, but never the request timeout.
        if self.cpu_used >= self.cpu_seconds:
            raise SandboxError("CPU budget exhausted")
        n, ix = int(n_rows), self.full.index
        req = {"params": params, "n": n, "columns": SANDBOX_COLUMNS, "unit": ix.unit, "tz": ix.tz is not None,
               "index_name": ix.name, "index": base64.b64encode(self._index[:n].tobytes()).decode(),
               "data": base64.b64encode(self._data[:, :n].tobytes()).decode()}
        try:
            self.proc.stdin.write(json.dumps(req) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError) as exc:
            self.close()
            raise SandboxError("sandbox exited") from exc
        out = self._read()
        if not out.get("ok"):
            raise SandboxError(f"strategy error: {str(out.get('error'))[:2000]}")
        try:
            v = np.asarray(out["values"], dtype=float)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise SandboxError("malformed sandbox reply") from exc
        if v.shape != (n,):
            raise SandboxError(f"exposure shape {v.shape} != ({n},)")
        if not ((v >= 0) & (v <= 1)).all():         # also false for NaN; the process that answered is not trusted
            raise SandboxError("exposure outside [0, 1]")
        return v

    def close(self) -> None:
        try:
            self.proc.stdin.close()     # an idle worker ends by itself and reaps its supervisor
        except OSError:
            pass
        try:
            clean = self.proc.wait(0.5) == 0
        except subprocess.TimeoutExpired:
            clean = False
        if not clean:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)   # session leader: also a per-request child it left behind
            except ProcessLookupError:
                pass
        try:
            self.proc.wait(5)
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(self.dir, ignore_errors=True)


_CHECK = "PARAMS = {'n': [1]}\ndef signal(df, n):\n    return df['close'] * 0 + 1\n"
_verified: dict | None = None


def verify_isolation(*, fresh: bool = False) -> dict:
    """Start one worker with a trivial built-in strategy and return the isolation it achieved. Raises
    SandboxUnavailable when AI-written code must not run on this host. A success is remembered for this process."""
    global _verified
    if _verified is None or fresh:
        df = pd.DataFrame({c: [1.0, 1.0] for c in SANDBOX_COLUMNS},
                          index=pd.date_range("2020-01-01", periods=2, tz="UTC"))
        w = SandboxWorker(_CHECK, df, cpu_seconds=60)
        try:
            w.exposure({"n": 1}, 2)
            _verified = {**w.isolation, "net_probe": w.net_probe}
        finally:
            w.close()
    return dict(_verified)


class SandboxedStrategy(Strategy):
    """Adapter so sandboxed code goes through the unchanged backtester, optimiser, look-ahead check and Critic."""
    name = "sandboxed"
    family = "ai_generated"
    rationale = "AI-generated; see research memory"
    known_weaknesses: list[str] = ["AI-generated code; selected among many trials"]
    source = "sandbox"
    default_params: dict[str, Any] = {}
    param_grid: dict[str, list] = {}

    def __init__(self, worker: SandboxWorker, **params: Any):
        grid = worker.params_grid
        if set(params) - set(grid):
            raise ValueError(f"unknown params {set(params) - set(grid)}")
        self.worker = worker
        self.params = {**{k: v[len(v) // 2] for k, v in grid.items()}, **params}

    @property
    def warmup(self) -> int:
        return int(max([v for v in self.params.values() if isinstance(v, (int, float))] + [30]))

    def config_hash(self) -> str:
        h = hashlib.sha256(self.worker.code.encode()).hexdigest()
        return hashlib.sha256(json.dumps({"code": h, "params": self.params}, sort_keys=True).encode()).hexdigest()[:16]

    def code_hash(self) -> str:  # type: ignore[override]
        return hashlib.sha256(self.worker.code.encode()).hexdigest()[:16]

    def _exposure(self, df: pd.DataFrame) -> pd.Series:
        n = len(df)
        full = self.worker.full
        if n == 0 or n > len(full) or df.index[0] != full.index[0] or df.index[-1] != full.index[n - 1]:
            raise SandboxError("sandbox only evaluates prefixes of its dataset")
        return pd.Series(self.worker.exposure(self.params, n), index=df.index)


def grid_combos(grid: dict[str, list]) -> list[dict]:
    keys = sorted(grid)
    return [dict(zip(keys, vals, strict=True)) for vals in itertools.product(*(grid[k] for k in keys))]
