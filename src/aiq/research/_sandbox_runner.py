"""Sandbox worker process (runs isolated; see sandbox.py). Protocol: one JSON request per stdin line (parameters and
only the bars this request may see), one line per answer: CPU seconds used, a space, a JSON object. Never imports aiq,
never reads the environment for secrets.

Three levels of processes. This one (the template) has the libraries loaded and never sees a request or an answer. For
each request it forks a supervisor (trusted code only), which reads the request and forks the strategy process. Strategy
code therefore never inherits memory that held another request or its answer. The strategy process first installs a
kernel filter (seccomp) it cannot remove: even native code gets no files, sockets, processes or signals. It needs no
privileges."""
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
import ctypes  # noqa: E402
import errno  # noqa: E402
import importlib  # noqa: E402
import math  # noqa: E402
import platform  # noqa: E402
import resource  # noqa: E402
import warnings  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

# The kernel filter forbids opening files, so whatever pandas would import on first use is imported up front.
for _name in ("_strptime", "numpy.char", "numpy.fft", "numpy.linalg", "numpy.ma", "numpy.polynomial", "numpy.random",
              "numpy.rec", "numpy.strings", "pandas.core.methods.describe", "pandas.core.methods.to_dict",
              "pandas.core.reshape.reshape", "pandas.io.formats.format", "pandas.io.formats.info",
              "pandas.io.formats.string", "scipy.interpolate", "scipy.signal", "scipy.sparse", "scipy.stats"):
    try:
        importlib.import_module(_name)
    except ImportError:         # optional, or moved in another version: only the feature that needs it is missing
        pass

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


class KernelFilterError(RuntimeError):
    """This host cannot enforce the kernel filter; no strategy code may run."""


# Everything a child needs after start-up: compute, memory, its already open pipe. The rest fails with EPERM.
# name: (x86_64, aarch64)
SYSCALLS = {
    "read": (0, 63), "write": (1, 64), "close": (3, 57), "fstat": (5, 80), "lseek": (8, 62), "munmap": (11, 215),
    "brk": (12, 214), "mremap": (25, 216), "madvise": (28, 233), "rt_sigaction": (13, 134),
    "rt_sigprocmask": (14, 135), "rt_sigreturn": (15, 139), "sigaltstack": (131, 132), "restart_syscall": (219, 128),
    "sched_yield": (24, 124), "sched_getaffinity": (204, 123), "futex": (202, 98), "rseq": (334, 293),
    "getpid": (39, 172), "gettid": (186, 178), "getcpu": (309, 168), "getrusage": (98, 165), "sysinfo": (99, 179),
    "gettimeofday": (96, 169), "clock_gettime": (228, 113), "clock_getres": (229, 114), "nanosleep": (35, 101),
    "clock_nanosleep": (230, 115), "getrandom": (318, 278), "exit": (60, 93), "exit_group": (231, 94),
}
NO_EXEC_MEMORY = {"mmap": (9, 222), "mprotect": (10, 226)}      # allowed without PROT_EXEC: no new native code
# Must be refused once the filter is active. The arguments are harmless if a call gets through.
PROBES = {"openat": (257, 56), "socket": (41, 198), "clone": (56, 220), "execve": (59, 221), "kill": (62, 129),
          "process_vm_readv": (310, 270), "io_uring_setup": (425, 425)}
ARCHES = {"x86_64": (0, 0xC000003E), "aarch64": (1, 0xC00000B7)}


class _Insn(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte), ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint32)]


class _Prog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_Insn))]


def _kernel_filter():
    """Prepare the filter (before the audit hook forbids native calls). Returns `install()` for a forked child: it
    applies the filter to that process for good, checks that the kernel enforces it, and raises otherwise."""
    if sys.platform != "linux" or platform.machine() not in ARCHES or sys.maxsize < 2**32:
        raise KernelFilterError(f"no kernel filter for {sys.platform} {platform.machine()}")
    col, audit_arch = ARCHES[platform.machine()]
    ld, jeq, jset, ret = 0x20, 0x15, 0x45, 0x06                 # classic BPF: load word, jump if equal / bits set
    allow, deny, kill = 0x7FFF0000, 0x00050000 | errno.EPERM, 0x80000000
    code = [(ld, 0, 0, 4), (jeq, 1, 0, audit_arch), (ret, 0, 0, kill), (ld, 0, 0, 0)]    # foreign ABI: killed
    for nr in SYSCALLS.values():
        code += [(jeq, 0, 1, nr[col]), (ret, 0, 0, allow)]
    mem = [nr[col] for nr in NO_EXEC_MEMORY.values()]
    code += [(jeq, 2, 0, mem[0]), (jeq, 1, 0, mem[1]), (ret, 0, 0, deny),
             (ld, 0, 0, 16 + 2 * 8), (jset, 0, 1, 4), (ret, 0, 0, deny), (ret, 0, 0, allow)]     # prot & PROT_EXEC
    insns = (_Insn * len(code))(*code)
    prog = _Prog(len(code), insns)
    libc = ctypes.CDLL(None)
    prctl, syscall, errno_at = libc.prctl, libc.syscall, libc.__errno_location
    prctl.argtypes, prctl.restype = [ctypes.c_int] + [ctypes.c_ulong] * 4, ctypes.c_int
    syscall.argtypes, syscall.restype = [ctypes.c_long] * 7, ctypes.c_long
    errno_at.restype = ctypes.POINTER(ctypes.c_int)
    path = ctypes.create_string_buffer(b"/dev/null")
    address, null = ctypes.addressof(prog), ctypes.addressof(path)
    parent = os.getpid()                                        # the runner: parent of every strategy process
    args = {"openat": (-100, null, 0), "socket": (2, 1, 0), "clone": (0x10000,), "kill": (parent, 0),
            "process_vm_readv": (parent,)}                      # CLONE_THREAD alone is invalid
    probes = {name: (nr[col], *args.get(name, ()), *[0] * 6)[:7] for name, nr in PROBES.items()}
    probes["mmap executable"] = (mem[0], 0, 4096, 5, 0x22, -1, 0)
    probes["mprotect executable"] = (mem[1], 0, 4096, 5, 0, 0, 0)

    def install() -> None:
        # PR_SET_NO_NEW_PRIVS (lets an unprivileged process install a filter), then PR_SET_SECCOMP / MODE_FILTER
        if prctl(38, 1, 0, 0, 0) != 0 or prctl(22, 2, address, 0, 0) != 0:
            raise KernelFilterError(f"seccomp filter refused by this host (errno {errno_at()[0]})")
        for name, call in probes.items():
            if syscall(*call) != -1 or errno_at()[0] != errno.EPERM:
                raise KernelFilterError(f"seccomp filter does not block {name}")
    install.keep = (insns, prog, path)        # raw addresses do not keep these buffers alive
    return install


def _frame(req: dict) -> pd.DataFrame:
    n, cols = int(req["n"]), req["columns"]
    data = np.frombuffer(base64.b64decode(req["data"]), dtype="<f8").reshape(len(cols), n)
    ts = np.frombuffer(base64.b64decode(req["index"]), dtype="<i8").astype(f"datetime64[{req['unit']}]")
    index = pd.DatetimeIndex(ts, name=req["index_name"])
    if req["tz"]:
        index = index.tz_localize("UTC")
    return pd.DataFrame({c: data[i].copy() for i, c in enumerate(cols)}, index=index)


MAX_REPLY = 64 << 20


def _load(source: str):
    """Compile and execute the strategy module (inside a strategy process) and return its signal function."""
    safe = {k: getattr(builtins, k) for k in SAFE if hasattr(builtins, k)}
    safe["__import__"] = _import
    g = {"__builtins__": safe, "__name__": "strategy"}
    exec(compile(source, "strategy.py", "exec"), g)  # noqa: S102  # nosec B102 - AST-checked code, isolated process
    return g["signal"]


def _answer(source: str, line: str) -> dict:
    req = json.loads(line)
    part = _frame(req)
    s = _load(source)(part, **req["params"])
    s = pd.Series(s, index=part.index) if not isinstance(s, pd.Series) else s.reindex(part.index)
    v = s.astype(float).replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(0.0, 1.0).to_numpy()
    return {"ok": True, "values": [round(float(x), 10) for x in v]}


def _isolated(work, install, devnull: int) -> str:
    """Run `work` in a forked strategy process under the kernel filter and return its one-line reply (untrusted text).
    The process holds nothing but its reply pipe: it can neither read later requests nor write to the real output."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            for fd in (0, 1, 2):
                os.dup2(devnull, fd)
            os.dup2(w, 3)
            os.closerange(4, 64)                                # RLIMIT_NOFILE is 64
            try:
                install()
                reply = work()
            except BaseException as exc:  # noqa: BLE001
                reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:2000]}
            data = json.dumps(reply).encode()
            while data:
                data = data[os.write(3, data):]
        finally:
            os._exit(0)
    os.close(w)
    with os.fdopen(r, "rb") as fh:
        raw = fh.read(MAX_REPLY + 1)
    _, status = os.waitpid(pid, 0)
    if status != 0 or not raw:
        return json.dumps({"ok": False, "error": f"strategy process died (wait status {status})"})
    reply = raw.decode("ascii", "replace")
    # exactly one line: a second one would be taken for the answer to the next request
    if len(raw) > MAX_REPLY or not (reply.isascii() and reply.isprintable()):
        return json.dumps({"ok": False, "error": "malformed reply from the strategy process"})
    return reply


def _supervised(step) -> bool:
    """Run `step` in a forked supervisor. Only its exit status comes back to the template."""
    pid = os.fork()
    if pid == 0:
        status = 1
        try:
            status = 0 if step() else 1
        finally:
            os._exit(status)
    return os.waitpid(pid, 0)[1] == 0


def _say(reply: str) -> None:
    cpu = sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2])     # of this supervisor's strategy process
    sys.stdout.write(f"{cpu:.6f} {reply}\n")
    sys.stdout.flush()


def main(workdir: str) -> None:
    try:
        devnull = os.open(os.devnull, os.O_RDWR)
        install = _kernel_filter()
        source = open(os.path.join(workdir, "code.py")).read()
        warnings.simplefilter("ignore")
        _lock_down()
    except BaseException as exc:  # noqa: BLE001
        _say(json.dumps({"ok": False, "unavailable": True, "error": f"{type(exc).__name__}: {exc}"[:2000]}))
        return

    def load() -> dict:
        _load(source)
        return {"ok": True}

    def start() -> bool:
        # first without any strategy code, so this answer can be trusted
        check = json.loads(_isolated(lambda: {"ok": True}, install, devnull))
        if not check["ok"]:
            _say(json.dumps({"ok": False, "unavailable": True, "error": check["error"]}))
            return False
        loaded = json.loads(_isolated(load, install, devnull))
        if loaded != {"ok": True}:                              # pass on the error text only, never other fields
            error = loaded.get("error") if isinstance(loaded, dict) else None
            _say(json.dumps({"ok": False, "error": str(error or "malformed reply from the strategy process")[:2000]}))
            return False
        _say(json.dumps({"ok": True, "seccomp": True, "net_probe": "network blocked (seccomp, EPERM)"}))
        return True

    def serve() -> bool:
        line = sys.stdin.readline()
        if not line:
            return False
        _say(_isolated(lambda: _answer(source, line), install, devnull))
        return True
    if _supervised(start):
        while _supervised(serve):
            pass


if __name__ == "__main__":
    main(sys.argv[1])
