"""Export the evidence of real AI research runs from the platform database to a JSON file (read-only).

Usage: uv run python scripts/export_ai_evidence.py docs/evidence/real_llm/db_export.json
Never exports secrets: the LLM usage table stores no credential, only a fingerprint-free model/agent/token record.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from sqlalchemy import text

from aiq.agents.credentials import load_dotenv
from aiq.config import REPO_ROOT, Settings
from aiq.registry.db import make_session_factory

QUERIES = {
    "llm_usage": "select id, ts, agent, model, status, request_id, input_tokens, output_tokens, cost_usd, latency_ms, "
                 "left(detail, 400) as detail from llm_usage order by id",
    "llm_usage_by_agent": "select agent, model, status, count(*) calls, sum(input_tokens) input_tokens, "
                          "sum(output_tokens) output_tokens, round(sum(cost_usd)::numeric, 6) cost_usd "
                          "from llm_usage group by 1,2,3 order by 1,2,3",
    "llm_runtime_events": "select * from llm_runtime_events order by id",
    "source_calls": "select id, ts, provider, query, status, http_status, n_items, latency_ms, left(error, 200) error "
                    "from source_calls order by id",
    "connector_health": "select * from connector_health",
    "ai_research_runs": "select * from ai_research_runs order by n",
    "ai_strategies": "select * from ai_strategies order by created_at",
    "grammar_extensions": "select * from grammar_extensions",
    "llm_candidates": "select fingerprint, strategy_id, origin, cycle, status, reason, spec, verdict, pass_fraction, "
                      "failed_hard from research_candidates where origin <> 'generator' order by created_at",
    "research_cycles": "select n, status, started_at, finished_at, summary, next_cycle_at from research_cycles order by n",
    "candidate_verdicts": "select origin, status, verdict, count(*) from research_candidates group by 1,2,3 order by 1,2,3",
    "memory_by_kind_status": "select kind, status, count(*) from research_memory group by 1,2 order by 1,2",
    "tool_audit": "select * from tool_audit order by id",
    "holdout_access_count": "select count(*) n from holdout_access_ledger",
    "experiments_by_kind": "select kind, split, count(*) from experiments group by 1,2 order by 1,2",
    "tasks_by_kind_status": "select kind, status, count(*) from tasks group by 1,2 order by 1,2",
}


def redact(text_: str) -> str:
    """Evidence is committed: provider request/message ids become stable hashes and local paths become
    placeholders. Credentials never reach the database (only a fingerprint and the source name)."""
    import re
    text_ = re.sub(r"\b(req|msg)_[A-Za-z0-9]{16,}",
                   lambda m: m.group(1) + "_redacted_" + hashlib.sha256(m.group().encode()).hexdigest()[:8], text_)
    return text_.replace(str(REPO_ROOT), "<repo>").replace(str(Path.home()), "<home>")


def main(out: str) -> int:
    load_dotenv(REPO_ROOT / ".env")
    s = Settings()
    sf = make_session_factory(s.database_url)
    res: dict = {}
    with sf() as ses:
        for name, q in QUERIES.items():
            try:
                rows = ses.execute(text(q)).mappings().all()
                res[name] = [dict(r) for r in rows]
            except Exception as exc:  # noqa: BLE001 - a missing column must not hide the rest
                ses.rollback()
                res[name] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    res["config_hashes"] = {p: hashlib.sha256((REPO_ROOT / p).read_bytes()).hexdigest()
                            for p in ("config/validation.yaml", "config/risk/limits.v1.yaml", "config/agents/llm.yaml")}
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(redact(json.dumps(res, indent=1, default=str)))
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "docs/evidence/real_llm/db_export.json"))
