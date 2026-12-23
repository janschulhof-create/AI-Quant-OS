"""Sandbox worker process (runs isolated; see sandbox.py). Protocol: one JSON request per stdin line (parameters and
only the bars this request may see), one JSON response per stdout line. Never imports aiq, never reads the
environment for secrets."""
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

# No Arrow in this process: its native file readers would bypass the audit hook below, and nothing here needs it.
sys.modules["pyarrow"] = None

import base64  # noqa: E402
import builtins  # noqa: E402
import math  # noqa: E402
import resource  # noqa: E402
import warnings  # noqa: E402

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


DENIED_EVENTS = ("ctypes.", "subprocess.", "socket.", "sqlite3.", "shutil.", "tempfile.", "urllib.", "os.exec",
                 "os.posix_spawn", "os.spawn", "os.system", "os.startfile", "os.kill", "os.remove", "os.rename",
                 "os.mkdir", "os.rmdir", "os.link", "os.symlink", "os.chmod", "os.chown", "os.putenv", "pty.",
                 "signal.", "mmap.")
PATH_EVENTS = ("open", "os.listdir", "os.scandir", "os.chdir", "os.walk", "glob.glob")


def _lock_down() -> None:
    """Applied before any strategy code runs and irreversible for this process and its children. The static check in
    sandbox.py cannot see methods that pandas dispatches by name (`df.apply("eval", ...)`), so the capabilities
    themselves go: no expression evaluation, no file access except reading installed library code, no native calls,
    processes or sockets."""
    def blocked(*_a, **_k):
        raise PermissionError("blocked by sandbox")
    for obj in (pd.DataFrame, pd.Series, pd):
        for name in dir(obj):
            io = name.startswith("read_") or (name.startswith("to_") and name in IO_WRITERS)
            if io or name in ("eval", "query", "ExcelFile", "ExcelWriter", "HDFStore"):
                setattr(obj, name, blocked)
    np.ctypeslib.load_library = blocked
    roots = tuple({os.path.realpath(p) + os.sep for p in sys.path if p and os.path.isdir(p)})
    code_ext = (".py", ".pyc", ".so")

    def hook(event, args):
        if event.startswith(DENIED_EVENTS):
            raise PermissionError(f"{event} blocked by sandbox")
        if event in PATH_EVENTS:
            path = args[0] if args else None
            if event == "open" and isinstance(path, int):        # the reply pipe of this runner
                return
            real = os.path.realpath(os.fsdecode(path)) if path is not None else ""
            # mode None is os.open(): never needed after start-up
            writes = event == "open" and (args[1] is None or any(c in args[1] for c in "wax+"))
            library = (real + os.sep).startswith(roots)
            if writes or not library or (event == "open" and not real.endswith(code_ext)):
                raise PermissionError(f"{event} blocked by sandbox")
    sys.addaudithook(hook)


IO_WRITERS = {"to_csv", "to_excel", "to_parquet", "to_feather", "to_hdf", "to_json", "to_pickle", "to_sql", "to_stata",
              "to_html", "to_latex", "to_markdown", "to_xml", "to_clipboard", "to_gbq", "to_orc", "to_iceberg",
              "to_string"}


def _frame(req: dict) -> pd.DataFrame:
    n, cols = int(req["n"]), req["columns"]
    data = np.frombuffer(base64.b64decode(req["data"]), dtype="<f8").reshape(len(cols), n)
    ts = np.frombuffer(base64.b64decode(req["index"]), dtype="<i8").astype(f"datetime64[{req['unit']}]")
    index = pd.DatetimeIndex(ts, name=req["index_name"])
    if req["tz"]:
        index = index.tz_localize("UTC")
    return pd.DataFrame({c: data[i].copy() for i, c in enumerate(cols)}, index=index)


def _answer(signal, line: str) -> str:
    try:
        req = json.loads(line)
        part = _frame(req)
        s = signal(part, **req["params"])
        s = pd.Series(s, index=part.index) if not isinstance(s, pd.Series) else s.reindex(part.index)
        v = s.astype(float).replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(0.0, 1.0).to_numpy()
        return json.dumps({"ok": True, "values": [round(float(x), 10) for x in v]})
    except BaseException as exc:  # noqa: BLE001
        return json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:2000]})


def _isolated(signal, line: str, devnull: int) -> str:
    """Answer one request in a forked child, so strategy code cannot carry state from one request to the next. A
    module-level cache filled from the full history would otherwise hand future values to the shorter prefixes of
    the look-ahead check and pass it. The child's stdout / stderr go nowhere: it can neither forge a reply nor block
    on a full pipe. The CPU budget stays a total over all requests."""
    used = sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])
    soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
    if soft != resource.RLIM_INFINITY and used >= soft:
        return json.dumps({"ok": False, "error": "CPU budget exhausted"})
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(r)
            os.dup2(devnull, 1)
            os.dup2(devnull, 2)
            if soft != resource.RLIM_INFINITY:
                resource.setrlimit(resource.RLIMIT_CPU, (max(1, int(soft - used)), hard))
            with os.fdopen(w, "w") as fh:
                fh.write(_answer(signal, line))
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
        code = open(os.path.join(workdir, "code.py")).read()
        devnull = os.open(os.devnull, os.O_WRONLY)
        warnings.simplefilter("ignore")
        _lock_down()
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
        out.write(_isolated(signal, line, devnull) + "\n")
        out.flush()


if __name__ == "__main__":
    main(sys.argv[1])
