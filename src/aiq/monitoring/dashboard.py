"""Read-only operations dashboard (stdlib HTTP server, no new dependencies).

Shows real database state only: AI availability (ACTIVE / PAUSED_*), LLM spend today and this month against the
owner-approved caps, tokens and cost per agent and model, recent pause/resume events, AI research runs and
strategies, deterministic research cycles, connector health. Never shows secrets (only the credential *source*
and fingerprint). Binds to 127.0.0.1 by default; put an authenticating reverse proxy in front before exposing it.
"""
from __future__ import annotations

import html
import json
import os
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sqlalchemy import select


def snapshot(rt: dict) -> dict:
    llm = rt["llm"]
    now = datetime.now(UTC)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    avail = llm.availability(probe=False)
    from ..research.loop import ResearchCycleRow
    from ..research.sources import ConnectorHealthRow
    with rt["store"].sf() as s:
        cycles = [{"n": c.n, "status": c.status, "started": str(c.started_at)[:19],
                   "outcomes": (c.summary or {}).get("outcomes"), "output": (c.summary or {}).get("system_output")}
                  for c in s.scalars(select(ResearchCycleRow).order_by(ResearchCycleRow.n.desc()).limit(10))]
        conns = [{"provider": h.provider, "status": h.status, "calls": h.calls, "failures": h.failures,
                  "last_ok": str(h.last_ok_at)[:19] if h.last_ok_at else None, "last_error": (h.last_error or "")[:120]}
                 for h in s.scalars(select(ConnectorHealthRow))]
    return {"generated_at": now.isoformat(), "live_trading": "disabled", "ai": avail,
            "usage_today": llm.usage_by_agent(day), "usage_month": llm.usage_by_agent(day.replace(day=1)),
            "usage_all_time": llm.usage_by_agent(None), "events": llm.recent_events(15),
            "ai_engine": rt["ai"].status() if rt.get("ai") else {}, "research_cycles": cycles, "connectors": conns}


def _table(rows: list[dict], cols: list[str]) -> str:
    if not rows:
        return "<p class=muted>none</p>"
    head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(r.get(c, '')))}</td>" for c in cols) + "</tr>"
                   for r in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def _by_agent(rows: list[dict]) -> list[dict]:
    agg: dict[str, dict] = {}
    for r in rows:
        a = agg.setdefault(r["agent"], {"agent": r["agent"], "calls": 0, "input_tokens": 0, "output_tokens": 0,
                                        "cost_usd": 0.0})
        a["calls"] += r["calls"]
        a["input_tokens"] += r["input_tokens"]
        a["output_tokens"] += r["output_tokens"]
        a["cost_usd"] = round(a["cost_usd"] + r["cost_usd"], 6)
    return sorted(agg.values(), key=lambda x: -x["cost_usd"])


def render_html(snap: dict) -> str:
    ai = snap["ai"]
    pct_d = 100 * ai["spent_today_usd"] / ai["daily_cap_usd"] if ai["daily_cap_usd"] else 0
    pct_m = 100 * ai["spent_month_usd"] / ai["monthly_cap_usd"] if ai["monthly_cap_usd"] else 0
    color = "#1a7f37" if ai["status"] == "ACTIVE" else "#9a6700"
    runs = snap["ai_engine"].get("runs", [])
    strats = snap["ai_engine"].get("strategies", [])
    return f"""<!DOCTYPE html><html lang=en><head><meta charset=utf-8><title>AI Quant OS - operations</title>
<meta http-equiv=refresh content=60><style>
body{{font:14px system-ui,sans-serif;margin:24px;color:#1f2328;max-width:1200px}} h1{{font-size:20px}}
h2{{font-size:16px;margin-top:28px}} table{{border-collapse:collapse;width:100%}} td,th{{border-bottom:1px solid #d0d7de;
padding:4px 8px;text-align:left;font-variant-numeric:tabular-nums}} .muted{{color:#656d76}}
.kpi{{display:inline-block;margin-right:32px}} .kpi b{{font-size:22px;display:block}}
.bar{{background:#eaeef2;height:8px;width:220px;border-radius:4px}} .bar i{{display:block;height:8px;border-radius:4px;background:#0969da}}
</style></head><body>
<h1>AI Quant OS - operations <span class=muted>(read-only; live trading {snap['live_trading']})</span></h1>
<p>AI research: <b style="color:{color}">{html.escape(ai['status'])}</b> - {html.escape(ai['reason'])}<br>
<span class=muted>credential: {html.escape(str(ai.get('credential_source')))} | generated {snap['generated_at'][:19]} UTC</span></p>
<div class=kpi>Today<b>{ai['spent_today_usd']:.4f} / {ai['daily_cap_usd']:.2f} USD</b><div class=bar><i style="width:{min(pct_d, 100):.0f}%"></i></div></div>
<div class=kpi>This month<b>{ai['spent_month_usd']:.4f} / {ai['monthly_cap_usd']:.2f} USD</b><div class=bar><i style="width:{min(pct_m, 100):.0f}%"></i></div></div>
<h2>Cost per agent (this month)</h2>{_table(_by_agent(snap['usage_month']), ['agent', 'calls', 'input_tokens', 'output_tokens', 'cost_usd'])}
<h2>Calls by agent, model and status (today)</h2>{_table(snap['usage_today'], ['agent', 'model', 'status', 'calls', 'input_tokens', 'output_tokens', 'cost_usd', 'avg_latency_ms'])}
<h2>AI availability events (pause / resume)</h2>{_table(snap['events'], ['ts', 'status', 'reason'])}
<h2>AI research runs</h2>{_table([{**r, 'summary': json.dumps(r['summary'], default=str)[:160]} for r in runs], ['n', 'status', 'availability', 'started', 'summary'])}
<h2>AI-generated strategies</h2>{_table(strats, ['id', 'status', 'verdict', 'strategy_id', 'family', 'pass_fraction'])}
<h2>Deterministic research cycles</h2>{_table(snap['research_cycles'], ['n', 'status', 'started', 'outcomes', 'output'])}
<h2>Literature connectors</h2>{_table(snap['connectors'], ['provider', 'status', 'calls', 'failures', 'last_ok', 'last_error'])}
</body></html>"""


def serve(rt: dict, host: str = "127.0.0.1", port: int = 8765) -> None:
    token = os.environ.get("AIQ_DASHBOARD_TOKEN", "")

    class Handler(BaseHTTPRequestHandler):
        def _ok(self) -> bool:
            if not token:
                return True
            import hmac
            got = self.headers.get("Authorization", "")
            return hmac.compare_digest(got.encode(), f"Bearer {token}".encode())

        def do_GET(self):  # noqa: N802
            if self.path == "/healthz":                  # unauthenticated liveness probe: no data, no secrets
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"ok")
                return
            if not self._ok():
                self.send_response(401)
                self.end_headers()
                return
            snap = snapshot(rt)
            if self.path.startswith("/api/costs.json"):
                body, ctype = json.dumps(snap, default=str, indent=2).encode(), "application/json"
            else:
                body, ctype = render_html(snap).encode(), "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):  # request logs off (paths could carry the token)
            pass

    ThreadingHTTPServer((host, port), Handler).serve_forever()
