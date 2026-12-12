"""Print a factual snapshot of the autonomous research loop from the database (for evidence and monitoring).

Usage: AIQ_DATABASE_URL=... uv run python scripts/autonomy_snapshot.py
"""
from __future__ import annotations

import json
from collections import Counter

from sqlalchemy import select

from aiq.config import Settings
from aiq.orchestration.orchestrator import AgentStateRow
from aiq.orchestration.task_store import TaskRow
from aiq.registry.db import ExperimentRow, HoldoutAccessRow, Registry, make_session_factory
from aiq.research.loop import CandidateRow, ResearchCycleRow


def main() -> None:
    sf = make_session_factory(Settings().database_url)
    reg = Registry(sf)
    with sf() as s:
        cycles = list(s.scalars(select(ResearchCycleRow).order_by(ResearchCycleRow.n)))
        cands = list(s.scalars(select(CandidateRow)))
        agents = list(s.scalars(select(AgentStateRow).order_by(AgentStateRow.agent)))
        tasks = list(s.scalars(select(TaskRow)))
        holdout = len(list(s.scalars(select(HoldoutAccessRow))))
        kinds = Counter(s.scalars(select(ExperimentRow.kind)))
    print("## Research cycles")
    print("| n | status | started (UTC) | finished (UTC) | outcomes | system output | next cycle at |")
    print("|---|---|---|---|---|---|---|")
    for c in cycles:
        sm = c.summary or {}
        print(f"| {c.n} | {c.status} | {c.started_at:%H:%M:%S} | "
              f"{c.finished_at:%H:%M:%S} | {json.dumps(sm.get('outcomes'))} | {sm.get('system_output')} | "
              f"{c.next_cycle_at:%H:%M:%S} |" if c.finished_at and c.next_cycle_at else
              f"| {c.n} | {c.status} | {c.started_at:%H:%M:%S} | - | - | - | - |")
    st = Counter((c.status, c.verdict) for c in cands)
    print("\n## Candidates")
    print(f"total {len(cands)}, distinct structures {len({c.fingerprint for c in cands})}, by (status, verdict): "
          f"{dict(st)}")
    print("by entry:", dict(Counter(c.spec['entry'] for c in cands)))
    print("by timeframe:", dict(Counter(c.spec['timeframe'] for c in cands)))
    print("by origin/reason:", dict(Counter(c.reason.split(':')[0] for c in cands)))
    best = sorted((c for c in cands if c.pass_fraction is not None), key=lambda c: -c.pass_fraction)[:5]
    print("\n## Nearest misses (share of hard gates passed)")
    for c in best:
        m = c.metrics or {}
        print(f"- {c.strategy_id} {c.spec['entry']}/{c.spec['exit']}/{c.spec['filter']}/{c.spec['sizing']} "
              f"{c.spec['symbol']} {c.spec['timeframe']}: pass {c.pass_fraction:.2f}, OOS SR {m.get('oos_sharpe'):.2f}, "
              f"DSR {m.get('dsr'):.3f} (trials in context {m.get('n_trials_context')}), failed {c.failed_hard}")
    print("\n## Agent state (persistent)")
    print("| agent | status | runs | failures | last outcome |")
    print("|---|---|---|---|---|")
    for a in agents:
        print(f"| {a.agent} | {a.status} | {a.runs} | {a.failures} | {a.last_outcome} |")
    tk = Counter((t.kind, t.status) for t in tasks)
    print("\n## Tasks by (kind, status)")
    for k, v in sorted(tk.items()):
        print(f"- {k[0]} {k[1]}: {v}")
    print(f"- tasks recovered after restart: {sum('recovered after worker restart' in (t.error or '') for t in tasks)}")
    ok, n = reg.verify_ledger()
    print(f"\n## Ledger\nverified: {ok}, records: {n}, by kind: {dict(kinds)}, holdout accesses: {holdout}")


if __name__ == "__main__":
    main()
