"""ACCEPTANCE TOOL: import Market Intelligence items that the real collector stored on a GitHub Actions runner (the
sources are not reachable from the development container) into a THROW-AWAY local database, so the AI
interpretation can be tested end to end on real collected items.

Safeguards (the input is treated as untrusted, nothing in it is trusted as provenance):
- The items are read from the GitHub job log through the GitHub API, not from a local file: the job must belong to
  this repository's `ci` workflow, be named `intelligence…` and have completed successfully. (`--log-file` exists for
  tests only and marks every row `relay.verified = false`.)
- An explicit `--database-url` is required and the configured application database is refused.
- Authentication of the source is GitHub's: the log is fetched with the operator's GitHub credentials from this
  repository's Actions API. Replay: a job already imported into the target database is refused.
- Source register facts (kind, category, reliability, tier) are re-derived from config/intelligence/sources.yaml;
  unknown sources are refused. Injection flags and instruments are recomputed; links are re-sanitised.
- Point-in-time: in the target database the system only holds the item from the import time, so `available_at` is
  the import time and every relayed row is `prospective_only`; the runner's original timestamps are kept in
  `context.relay` for the record. Relayed items can therefore never become historical research input.

Usage: uv run python scripts/import_intel_relay.py --job-id 123 --database-url URL
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess  # nosec B404 - fixed argv to the gh CLI, no shell
import sys
from datetime import UTC, datetime

from sqlalchemy import select

from aiq.agents.untrusted import INJECTION_PATTERNS
from aiq.config import REPO_ROOT, Settings, load_yaml
from aiq.intelligence.collector import fingerprint, instruments_for
from aiq.intelligence.models import IntelItemRow
from aiq.intelligence.sources import _http_url
from aiq.registry.db import Base, make_session_factory

BEGIN, END = "=== INTEL EXPORT BEGIN ===", "=== INTEL EXPORT END ==="


def _gh(path: str) -> str:
    return subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True).stdout  # nosec B603 B607


def job_export_lines(job_id: str) -> tuple[list[str], dict]:
    if not job_id.isdigit():
        raise SystemExit("job id must be numeric")
    job = json.loads(_gh(f"repos/{{owner}}/{{repo}}/actions/jobs/{job_id}"))
    run = json.loads(_gh(f"repos/{{owner}}/{{repo}}/actions/runs/{job['run_id']}"))
    if not (job.get("name", "").startswith("intelligence") and job.get("conclusion") == "success"
            and run.get("name") == "ci"):
        raise SystemExit("job is not a successful `intelligence` job of the ci workflow in this repository")
    log = _gh(f"repos/{{owner}}/{{repo}}/actions/jobs/{job_id}/logs")
    meta = {"job_id": job_id, "run_id": job["run_id"], "head_sha": job.get("head_sha"),
            "completed_at": job.get("completed_at"), "verified": True}
    return [ln.split(" ", 1)[1] if " " in ln else ln for ln in log.splitlines()], meta


def extract(lines: list[str]) -> list[dict]:
    out, inside = [], False
    for ln in lines:
        s = ln.strip()
        if s == BEGIN:
            inside = True
        elif s == END:
            inside = False
        elif inside and s.startswith("{"):
            out.append(json.loads(s))
    return out


def already_imported(sf, job_id: str) -> bool:
    """Replay protection: one import per GitHub job and target database."""
    with sf() as s:
        for ctx in s.scalars(select(IntelItemRow.context)):
            if isinstance(ctx, dict) and str((ctx.get("relay") or {}).get("job_id")) == job_id:
                return True
    return False


def _dt(v):
    if v in (None, "None"):
        return None
    d = datetime.fromisoformat(v)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def import_rows(rows: list[dict], sf, meta: dict, now: datetime) -> dict:
    cfg = load_yaml(REPO_ROOT / "config" / "intelligence" / "sources.yaml")
    register = {s["id"]: s for s in cfg["sources"]}
    rep = {"imported": 0, "skipped_existing": 0, "refused": 0}
    idmap: dict[int, int] = {}
    with sf() as s, s.begin():
        for r in rows:
            src = register.get(r.get("source"))
            title, summary = str(r.get("title", ""))[:500], str(r.get("summary", ""))
            url = _http_url(str(r.get("url", "")))[:500]
            if src is None or not title:
                rep["refused"] += 1
                continue
            fp = fingerprint(title, url)
            if s.scalar(select(IntelItemRow.id).where(IntelItemRow.fingerprint == fp).limit(1)):
                rep["skipped_existing"] += 1
                continue
            text = f"{title}\n{summary}"
            ctx = {"values": (r.get("context") or {}).get("values") or {},
                   "relay": {**meta, "exported_id": r.get("id"), "imported_at": now.isoformat(),
                             "original": {k: r.get(k) for k in ("ingested_at", "available_at", "pit_status",
                                                               "duplicate_status")}}}
            row = IntelItemRow(source=src["id"], source_kind=src["kind"], category=src["category"], url=url,
                               title=title, summary=summary, published_at=_dt(r.get("published_at")),
                               ingested_at=now, available_at=now, event_at=_dt(r.get("event_at")),
                               instruments=instruments_for(text, src["category"], cfg),
                               reliability=float(src["reliability"]), reliability_tier=src["tier"], context=ctx,
                               fingerprint=fp, content_hash=hashlib.sha256(text.encode()).hexdigest(),
                               duplicate_status="near_duplicate" if r.get("duplicate_of") in idmap else "unique",
                               duplicate_of=idmap.get(r.get("duplicate_of")), pit_status="prospective_only",
                               injection_flags=[p.pattern for p in INJECTION_PATTERNS if p.search(text)])
            s.add(row)
            s.flush()
            idmap[r.get("id")] = row.id
            rep["imported"] += 1
    return rep


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--job-id")
    ap.add_argument("--log-file", help="TESTS ONLY: read a saved log; rows are marked unverified")
    ap.add_argument("--database-url", required=True)
    a = ap.parse_args()
    if a.database_url == Settings().database_url:
        raise SystemExit("refused: use a separate acceptance database, not the configured application database")
    if a.log_file:
        lines, meta = open(a.log_file, encoding="utf-8").read().splitlines(), {"job_id": a.job_id, "verified": False}
    elif a.job_id:
        lines, meta = job_export_lines(a.job_id)
    else:
        raise SystemExit("--job-id is required")
    sf = make_session_factory(a.database_url)
    Base.metadata.create_all(sf.kw["bind"], tables=[IntelItemRow.__table__])
    if meta.get("job_id") and already_imported(sf, str(meta["job_id"])):
        raise SystemExit(f"refused: job {meta['job_id']} was already imported (replay)")
    print(json.dumps(import_rows(extract(lines), sf, meta, datetime.now(UTC))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
