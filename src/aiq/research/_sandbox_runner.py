"""Sandbox worker process (runs isolated; see sandbox.py). Protocol: one JSON request per stdin line,
one JSON response per stdout line. Never imports aiq, never reads the environment for secrets."""
import json
import os
import sys

if os.environ.get("AIQ_SBX_DROP") == "1" and os.geteuid() == 0:
    # Drop to nobody before any untrusted input is read (after the network namespace exists).
    os.setgroups([])
    os.setgid(65534)
    os.setuid(65534)
if os.geteuid() == 0 and os.environ.get("AIQ_SBX_DROP") == "1":
    raise SystemExit("sandbox: failed to drop privileges")

for p in os.environ.get("AIQ_SBX_SITE", "").split(os.pathsep):
    if p:
        sys.path.append(p)

import builtins  # noqa: E402
import math  # noqa: E402
import resource  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

ALLOWED = {"numpy": np, "pandas": pd, "math": math}
SAFE = ["abs", "all", "any", "bool", "dict", "enumerate", "filter", "float", "int", "isinstance", "len", "list", "map",
        "max", "min", "pow", "range", "reversed", "round", "set", "slice", "sorted", "sum", "tuple", "zip",
        "ValueError", "ZeroDivisionError", "Exception", "True", "False", "None"]


def _import(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
    if level == 0 and name in ALLOWED:
        return ALLOWED[name]
    raise ImportError(f"import of {name} blocked by sandbox")


def _answer(signal, df, line: str) -> str:
    try:
        req = json.loads(line)
        part = df.iloc[: int(req["n"])].copy()
        s = signal(part, **req["params"])
        s = pd.Series(s, index=part.index) if not isinstance(s, pd.Series) else s.reindex(part.index)
        v = s.astype(float).replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(0.0, 1.0).to_numpy()
        return json.dumps({"ok": True, "values": [round(float(x), 10) for x in v]})
    except BaseException as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:2000]})


def _isolated(signal, df, line: str) -> str:
    """Answer one request in a forked child, so strategy code cannot carry state from one request to the next. A
    module-level cache filled from the full history would otherwise hand future values to the shorter prefixes of
    the look-ahead check and pass it. The CPU budget stays a total over all requests."""
    used = sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
    soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
    if soft != resource.RLIM_INFINITY and used >= soft:
        return json.dumps({"ok": False, "error": "CPU budget exhausted"})
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(r)
            if soft != resource.RLIM_INFINITY:
                resource.setrlimit(resource.RLIMIT_CPU, (max(1, int(soft - used)), hard))
            with os.fdopen(w, "w") as fh:
                fh.write(_answer(signal, df, line))
        finally:
            os._exit(0)
    os.close(w)
    with os.fdopen(r) as fh:
        reply = fh.read()
    _, status = os.waitpid(pid, 0)
    if status != 0 or not reply:
        return json.dumps({"ok": False, "error": f"strategy process died (wait status {status})"})
    return reply


def main(workdir: str) -> None:
    out = sys.stdout
    try:
        import socket
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=2).close()
            probe = "network reachable"
        except OSError as exc:
            probe = f"network blocked ({type(exc).__name__})"
        del socket
        df = pd.read_parquet(os.path.join(workdir, "data.parquet"))
        code = open(os.path.join(workdir, "code.py")).read()
        safe = {k: getattr(builtins, k) for k in SAFE if hasattr(builtins, k)}
        safe["__import__"] = _import
        g = {"__builtins__": safe, "__name__": "strategy"}
        exec(compile(code, "strategy.py", "exec"), g)  # noqa: S102  # nosec B102 - AST-checked code, isolated process
        signal = g["signal"]
    except BaseException as exc:  # noqa: BLE001
        out.write(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:2000]}) + "\n")
        out.flush()
        return
    out.write(json.dumps({"ok": True, "net_probe": probe}) + "\n")
    out.flush()
    for line in sys.stdin:
        out.write(_isolated(signal, df, line) + "\n")
        out.flush()


if __name__ == "__main__":
    main(sys.argv[1])
