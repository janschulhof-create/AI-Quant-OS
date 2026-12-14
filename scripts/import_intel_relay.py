"""Import Market Intelligence items that the real collector stored on a GitHub Actions runner (the sources are
not reachable from the development container) into a local database, for end-to-end acceptance runs.

Provenance is preserved, not re-created: every column keeps the collector's original value (published_at,
ingested_at, available_at, pit_status, duplicate status, injection flags), and `context.relay` records where the row
came from (GitHub job id) and when it was imported here. Integrity: the fingerprint and content hash are recomputed
from the text and must match, so an edited row is refused. Rows whose fingerprint already exists are skipped.
`duplicate_of` ids refer to the exporting database and are remapped to the local ids.

Usage: uv run python scripts/import_intel_relay.py EXPORT.jsonl --job-id 123 [--database-url URL]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime

from sqlalchemy import select

from aiq.config import Settings
from aiq.intelligence.collector import fingerprint
from aiq.intelligence.models import IntelItemRow
from aiq.registry.db import Base, make_session_factory

DATES = ("published_at", "ingested_at", "available_at", "event_at")


def _dt(v):
    if v in (None, "None"):
        return None
    d = datetime.fromisoformat(v)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("export")
    ap.add_argument("--job-id", required=True)
    ap.add_argument("--database-url", default=None)
    a = ap.parse_args()
    sf = make_session_factory(a.database_url or Settings().database_url)
    Base.metadata.create_all(sf.kw["bind"], tables=[IntelItemRow.__table__])
    now = datetime.now(UTC)
    rep = {"imported": 0, "skipped_existing": 0, "refused_integrity": 0}
    idmap: dict[int, int] = {}
    with sf() as s, s.begin():
        for line in open(a.export, encoding="utf-8"):
            line = line.strip()
            if not line.startswith("{"):
                continue
            r = json.loads(line)
            text = f"{r['title']}\n{r.get('summary', '')}"
            if (fingerprint(r["title"], r.get("url", "")) != r["fingerprint"]
                    or hashlib.sha256(text.encode()).hexdigest() != r["content_hash"]):
                rep["refused_integrity"] += 1
                continue
            if s.scalar(select(IntelItemRow.id).where(IntelItemRow.fingerprint == r["fingerprint"]).limit(1)):
                rep["skipped_existing"] += 1
                continue
            ctx = dict(r["context"] or {})
            ctx["relay"] = {"from": "github-actions intelligence job", "job_id": str(a.job_id),
                            "exported_id": r["id"], "imported_at": now.isoformat()}
            row = IntelItemRow(**{k: r[k] for k in ("source", "source_kind", "category", "url", "title", "summary",
                                                    "instruments", "reliability", "reliability_tier", "fingerprint",
                                                    "content_hash", "duplicate_status", "pit_status",
                                                    "injection_flags")},
                               **{k: _dt(r[k]) for k in DATES}, context=ctx,
                               duplicate_of=idmap.get(r["duplicate_of"]) if r.get("duplicate_of") else None)
            s.add(row)
            s.flush()
            idmap[r["id"]] = row.id
            rep["imported"] += 1
    print(json.dumps(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
