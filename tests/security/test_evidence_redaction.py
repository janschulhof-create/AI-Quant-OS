"""Committed evidence holds no credentials, provider request/message ids or local home paths (owner review
2026-12-13, PR #7)."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PATTERNS = {
    "anthropic key": re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"),
    "provider request id": re.compile(r"\breq_[A-Za-z0-9]{16,}"),
    "provider message id": re.compile(r"\bmsg_[A-Za-z0-9]{16,}"),
    "home path": re.compile(r"/home/[a-z_][a-z0-9_-]*/|/root/"),
    "bearer token": re.compile(r"Bearer [A-Za-z0-9._-]{16,}"),
    "credential in url": re.compile(r"(?:api_?key|token|password|mailto)=[^&\s\"]+", re.I),
}


def test_committed_evidence_is_redacted():
    hits = []
    for f in (REPO / "docs" / "evidence").rglob("*"):
        if f.is_file() and f.suffix in {".md", ".json", ".log", ".txt", ".py", ".diff"}:
            text = f.read_text(errors="replace")
            hits += [f"{f.relative_to(REPO)}: {name}" for name, rx in PATTERNS.items() if rx.search(text)]
    assert not hits, hits


def test_export_script_redacts():
    import importlib.util
    spec = importlib.util.spec_from_file_location("export_ai_evidence", REPO / "scripts" / "export_ai_evidence.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = mod.redact(f'{{"request_id": "req_011ChxRm5BornEQZtB1KL145", "p": "{mod.REPO_ROOT}/x"}}')
    assert "req_011" not in out and "req_redacted_" in out and "<repo>/x" in out
