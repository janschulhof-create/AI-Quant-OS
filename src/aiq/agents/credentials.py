"""Secret handling for runtime credentials (Anthropic API key and future secrets).

Sources, in order (first wins; values are never logged, printed, stored in the DB or sent to an LLM):
1. Process environment, e.g. `ANTHROPIC_API_KEY` set by the host, systemd, Docker `env_file`, or a cloud secret store.
2. `<NAME>_FILE` pointing to a file holding the secret (Docker/Kubernetes secrets, mode 0600 recommended).
3. A `.env` file (gitignored) loaded by `load_dotenv`, which never overrides variables already set.

Only the *source* of a credential (e.g. "env:ANTHROPIC_API_KEY") and a non-reversible fingerprint
(first 8 hex chars of SHA-256) are ever reported.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

# Alias for hosts that reserve or strip ANTHROPIC_API_KEY from child processes (e.g. Claude Code cloud
# sessions, which run on their own Anthropic auth): set AIQ_ANTHROPIC_API_KEY there instead.
ANTHROPIC_KEY_NAMES = ("ANTHROPIC_API_KEY", "AIQ_ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
SECRET_NAMES = ("ANTHROPIC_API_KEY", "AIQ_ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENALEX_API_KEY",
                "SEMANTIC_SCHOLAR_API_KEY", "TELEGRAM_BOT_TOKEN",
                "AIQ_TELEGRAM_BOT_TOKEN", "EXCHANGE_API_KEY", "EXCHANGE_API_SECRET",
                "AIQ_POSTGRES_PASSWORD")
# Patterns of well-known secret formats, used by the log filter and the repository secret scan.
SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),          # Anthropic keys (api03, admin, oat ...)
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),       # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                 # AWS access key ids
    re.compile(r"(?<![0-9])\d{8,10}:AA[A-Za-z0-9_\-]{33}(?![A-Za-z0-9_\-])"),  # Telegram bot tokens, also in URLs
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
REDACTED = "[REDACTED]"
_DOTENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


@dataclass(frozen=True)
class Credential:
    name: str
    source: str           # "env:NAME" | "file:/path" | "missing"
    fingerprint: str      # sha256 prefix, safe to log; "" when missing
    _value: str = ""

    @property
    def present(self) -> bool:
        return bool(self._value)

    def reveal(self) -> str:
        """The only way to read the value. Call sites: the provider client constructor."""
        return self._value

    def __repr__(self) -> str:  # never show the value, even in tracebacks / debug output
        return f"Credential(name={self.name!r}, source={self.source!r}, fingerprint={self.fingerprint!r})"

    __str__ = __repr__


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:8]


def load_dotenv(path: str | os.PathLike = ".env", *, override: bool = False) -> list[str]:
    """Minimal .env loader (no dependency). Returns the variable NAMES it set, never values."""
    p = Path(path)
    if not p.is_file():
        return []
    mode = p.stat().st_mode
    if mode & (stat.S_IRGRP | stat.S_IROTH):
        logging.getLogger("aiq.secrets").warning("%s is readable by group/others; run: chmod 600 %s", p, p)
    set_names = []
    for line in p.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _DOTENV_LINE.match(line)
        if not m:
            continue
        name, value = m.group(1), m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if value and (override or not os.environ.get(name)):
            os.environ[name] = value
            set_names.append(name)
    return set_names


def get_credential(name: str, env: dict | None = None) -> Credential:
    env = os.environ if env is None else env
    value = (env.get(name) or "").strip()
    if value:
        return Credential(name, f"env:{name}", _fingerprint(value), value)
    file_path = env.get(f"{name}_FILE")
    if file_path and Path(file_path).is_file():
        value = Path(file_path).read_text().strip()
        if value:
            return Credential(name, f"file:{file_path}", _fingerprint(value), value)
    return Credential(name, "missing", "")


def anthropic_credential(env: dict | None = None) -> Credential:
    c = get_credential(ANTHROPIC_KEY_NAMES[0], env)
    for name in ANTHROPIC_KEY_NAMES[1:]:
        if c.present:
            break
        c = get_credential(name, env)
    return c


def known_secret_values(env: dict | None = None) -> list[str]:
    vals = []
    for n in SECRET_NAMES:
        c = get_credential(n, env)
        if c.present and len(c.reveal()) >= 8:
            vals.append(c.reveal())
    return vals


def redact(text: str, extra_values: list[str] | None = None) -> str:
    for v in extra_values or []:
        if v:
            text = text.replace(v, REDACTED)
    for pat in SECRET_PATTERNS:
        text = pat.sub(REDACTED, text)
    return text


class SecretRedactionFilter(logging.Filter):
    """Rewrites every log record so that secret values and secret-shaped strings never reach a handler."""

    def __init__(self, env: dict | None = None):
        super().__init__()
        self.values = known_secret_values(env)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        clean = redact(msg, self.values)
        if record.exc_info and record.exc_info[1] is not None:
            # Format the traceback now, redacted, so handlers never see raw exception text.
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info), self.values)
            record.exc_info = None
        if clean != msg or record.args:
            record.msg, record.args = clean, None
        return True


def install_log_redaction(env: dict | None = None) -> SecretRedactionFilter:
    """Attach the filter to every handler of the root logger (filters on handlers also cover child loggers)."""
    f = SecretRedactionFilter(env)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.INFO)
    for h in root.handlers:
        if not any(isinstance(x, SecretRedactionFilter) for x in h.filters):
            h.addFilter(f)
    return f


def scan_for_secrets(paths: list[Path]) -> list[tuple[str, int, str]]:
    """Repository secret scan: (path, line, pattern) for every secret-shaped string. Used by tests and CI."""
    hits = []
    for p in paths:
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for pat in SECRET_PATTERNS:
                if pat.search(line):
                    hits.append((str(p), i, pat.pattern))
    return hits
