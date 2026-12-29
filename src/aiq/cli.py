"""Command line entry point: `aiq <command>`."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .config import REPO_ROOT, Settings


def _heartbeat_file() -> str:
    from .monitoring.health import DEFAULT_HEARTBEAT
    return os.environ.get("AIQ_HEARTBEAT_FILE", DEFAULT_HEARTBEAT)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="aiq", description="AI Quant OS")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("data-build", help="download, verify and build datasets")
    d.add_argument("--symbols", default="BTCUSDT,ETHUSDT")
    d.add_argument("--timeframes", default="1h,4h,1d")
    d.add_argument("--offline", action="store_true", help="rebuild from local raw archives only")
    r = sub.add_parser("research", help="run the deterministic end-to-end research workflow")
    r.add_argument("--strategies", default=None)
    r.add_argument("--symbols", default=None)
    r.add_argument("--timeframes", default=None)
    r.add_argument("--workers", type=int, default=4)
    st = sub.add_parser("study", help="study protocol v2 (preregistered portfolio hypotheses): data | register | run | status")
    st.add_argument("action", choices=["data", "register", "run", "status"])
    st.add_argument("--study", default="v2-001", help="study id, e.g. v2-002")
    st.add_argument("--offline", action="store_true", help="data: rebuild from local raw archives only")
    sub.add_parser("verify-ledger", help="verify the tamper-evident experiment ledger")
    au = sub.add_parser("autonomy", help="§26 Full Autonomy Mode: status / authorize (owner only) / revoke")
    au.add_argument("action", choices=["status", "authorize", "revoke"])
    au.add_argument("--days", type=int, default=None, help="authorisation validity (capped by the mandate)")
    au.add_argument("--reason", default="")
    au.add_argument("--token-file", default=None,
                    help="owner-signed authorisation (aiq owner sign --action autonomy.authorize ...) - required")
    ow = sub.add_parser("owner", help="owner keys and signed authorisations (run on the OWNER's machine, not the server)")
    ow.add_argument("action", choices=["keygen", "protect", "fingerprint", "sign", "binding",
                                       "keyset", "rotate", "recover"],
                    help="owner machine: keygen|protect|fingerprint|sign; server: binding|keyset|rotate|recover")
    ow.add_argument("--encrypt", action="store_true", help="keygen: protect the private key with a passphrase")
    ow.add_argument("--out", default=None, help="protect: path of the NEW encrypted key file")
    ow.add_argument("--token-file", default=None, help="rotate: owner-signed keys.rotate authorisation")
    ow.add_argument("--confirm-recovery", action="store_true",
                    help="recover: start the 72 h recovery of the configured key set (all pinned keys lost)")
    ow.add_argument("--key", default="~/.aiq/owner_ed25519.pem", help="owner PRIVATE key path (outside the repo)")
    ow.add_argument("--key-id", default="owner-1")
    ow.add_argument("--auth-action", default=None, help="owner action to authorise, e.g. autonomy.authorize")
    ow.add_argument("--scope", default="{}", help="JSON scope the authorisation is bound to")
    ow.add_argument("--ttl-hours", type=float, default=1.0)
    o = sub.add_parser("orchestrator", help="run the scheduler + durable task orchestrator until interrupted")
    o.add_argument("--concurrency", type=int, default=2)
    o.add_argument("--poll", type=float, default=5.0)
    o.add_argument("--lease", type=int, default=300, help="task lease seconds (renewed by heartbeat)")
    o.add_argument("--worker-id", default="orchestrator-1")
    sub.add_parser("status", help="task counts, agent state, research cycles and LLM spend")
    sub.add_parser("llm-check", help="real Claude API integration check: credential, probe, one tiny call, costs")
    ar = sub.add_parser("ai-run", help="run one AI research run now (all stages) and print the evidence")
    ar.add_argument("--timeout", type=int, default=3600)
    ds = sub.add_parser("dashboard", help="read-only operations dashboard (LLM costs per agent, AI status)")
    ds.add_argument("--host", default="127.0.0.1")
    ds.add_argument("--port", type=int, default=8765)
    api = sub.add_parser("api", help="dashboard web app: FastAPI backend + static frontend (login required)")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8000)
    pv = sub.add_parser("provenance", help="contamination lineage audit (read-only unless --record)")
    pv.add_argument("action", choices=["audit"])
    pv.add_argument("--record", action="store_true", help="append the lineage to the exposure ledger")
    pv.add_argument("--details", action="store_true", help="print every affected artefact")
    nt = sub.add_parser("notify", help="notification-only Telegram: status | collect | dispatch | test")
    nt.add_argument("action", choices=["status", "collect", "dispatch", "test"])
    nt.add_argument("--dry-run", action="store_true", help="test: render with the test adapter, send nothing")
    it = sub.add_parser("intel", help="market intelligence: collect | conditions | analyze | status | export")
    it.add_argument("action", choices=["collect", "conditions", "analyze", "status", "export"])
    it.add_argument("--source", action="append", default=None, help="collect only these source ids")
    us = sub.add_parser("user", help="dashboard users (RBAC): add | list | disable | enable | passwd | role")
    us.add_argument("action", choices=["add", "list", "disable", "enable", "passwd", "role"])
    us.add_argument("username", nargs="?")
    us.add_argument("--role", choices=["viewer", "operator", "admin"], default=None,
                    help="role for add (default viewer); required for role")
    cr = sub.add_parser("cost-report", help="write the dashboard as a static HTML file")
    cr.add_argument("--out", default="reports/operations_dashboard.html")
    g = sub.add_parser("grammar", help="grammar extensions: list / registry / auto-adopt (research scope) / "
                                       "adopt / reject / retire (owner)")
    g.add_argument("action", choices=["list", "registry", "auto-adopt", "adopt", "reject", "retire"])
    g.add_argument("ext_id", nargs="?")
    g.add_argument("--note", default="")
    cc = sub.add_parser("contests", help="Champion–Challenger forward contests and their decisions (read-only)")
    cc.add_argument("slot", nargs="?")
    dg = sub.add_parser("degradation", help="latest strategy degradation checks; `replace` runs the replacement step")
    dg.add_argument("action", nargs="?", choices=["status", "replace"], default="status")
    ri = sub.add_parser("reinstate", help="return a SUSPENDED strategy to paper trading (owner-signed; restarts its "
                                          "prospective validation from zero)")
    ri.add_argument("strategy_id")
    ri.add_argument("--version-id", type=int, default=None)
    ri.add_argument("--token-file", default=None, help="owner-signed lifecycle.owner_transition authorisation")
    ri.add_argument("--reason", default="")
    pp = sub.add_parser("promotion", help="paper-promotion gate decisions from the ledger (read-only)")
    pp.add_argument("strategy_id", nargs="?")
    sub.add_parser("secret-scan", help="scan git-tracked files for secret-shaped strings (exit 3 if any)")
    sub.add_parser("sandbox-check", help="verify the isolation of AI-written strategy code on this host (exit 1 if the "
                                         "mandatory kernel filter is missing)")
    rp = sub.add_parser("report", help="write the daily / weekly / monthly operating report (default: last closed period)")
    rp.add_argument("period", choices=["daily", "weekly", "monthly", "due"])
    rp.add_argument("--label", default=None, help="e.g. 2026-12-11, 2026-W50, 2026-11")
    rp.add_argument("--overwrite", action="store_true")
    pp = sub.add_parser("paper", help="paper trading (SIMULATED venue, real market data): status/step/reconcile/audit")
    pp.add_argument("action", choices=["status", "step", "reconcile", "audit", "feed-check"])
    ks = sub.add_parser("kill-switch", help="paper kill switch: show, engage a mode, or release (owner only)")
    ks.add_argument("action", choices=["show", "engage", "release"])
    ks.add_argument("--mode", choices=["HALT_NEW_ORDERS", "CANCEL_AND_HALT", "FLATTEN"], default="HALT_NEW_ORDERS")
    ks.add_argument("--reason", default="")
    ks.add_argument("--token-file", default=None, help="owner-signed kill_switch.release authorisation (release)")
    ml = sub.add_parser("ml", help="§9 ML baselines: study / models / activate / rollback / drift")
    ml.add_argument("action", choices=["study", "models", "activate", "rollback", "drift"])
    ml.add_argument("--symbols", default=None)
    ml.add_argument("--timeframes", default=None)
    ml.add_argument("--workers", type=int, default=4)
    ml.add_argument("--model-key", default=None, help="e.g. lightgbm_BTCUSDT_1d")
    ml.add_argument("--version", default=None)
    ml.add_argument("--actor", default="critic")
    ml.add_argument("--scope", choices=["research", "production"], default="research",
                    help="production needs --token-file (owner-signed ml.activate_production)")
    ml.add_argument("--token-file", default=None)
    ml.add_argument("--reason", default="")
    ml.add_argument("--auto-rollback", action="store_true", help="drift: roll back automatically on PSI alert")
    hc = sub.add_parser("health", help="container health check: database reachable, schema current, orchestrator "
                                       "heartbeat fresh (exit 0 healthy, 1 unhealthy)")
    hc.add_argument("--orchestrator", action="store_true", help="also require a fresh orchestrator heartbeat")
    hc.add_argument("--max-age", type=float, default=180.0, help="heartbeat max age in seconds")
    gd = sub.add_parser("guardian", help="§6.14 System Guardian: check (record + alert + recover) | status (read-only)"
                                         " | history; exit 0 OK/WARN, 2 CRITICAL")
    gd.add_argument("action", choices=["check", "status", "history"])
    gd.add_argument("--notify", action="store_true", help="check: also deliver queued notifications (host cron "
                                                          "dead-man path, works while the orchestrator is down)")
    gd.add_argument("--no-recover", action="store_true", help="check: record and alert only")
    gd.add_argument("--limit", type=int, default=24)
    md = sub.add_parser("market-data-check", help="per-provider availability, freshness and integrity of public market "
                                                  "data for every configured symbol/timeframe (JSON)")
    md.add_argument("--provider", action="append", default=None)
    md.add_argument("--require-fresh", action="store_true", help="exit 1 unless the first provider is fresh+valid")
    db = sub.add_parser("db", help="versioned PostgreSQL schema: current / upgrade / backup (see BACKUP_AND_RECOVERY)")
    db.add_argument("action", choices=["current", "upgrade", "backup", "drill", "fingerprint", "manifest",
                                       "verify-restore", "record-backup", "record-failure", "prune"],
                    help="backup: fingerprint + pg_dump + manifest (recorded); drill: backup, restore into a scratch "
                         "database, verify, drop (recorded); fingerprint/manifest/verify-restore: the drill steps for "
                         "infrastructure/vps/dr_drill.sh (JSON on stdin/stdout); prune: retention")
    db.add_argument("--out", default=None, help="backup directory (default data/backups)")
    db.add_argument("--dump", default=None, help="drill: restore this dump (needs <dump>.manifest.json)")
    db.add_argument("--keep-scratch", action="store_true", help="drill: keep the scratch database for inspection")
    db.add_argument("--database", default=None, help="verify-restore: name of the restored scratch database")
    db.add_argument("--sha256", default=None, help="manifest: SHA-256 of the dump")
    db.add_argument("--bytes", type=int, default=None, help="manifest: size of the dump")
    db.add_argument("--file", default=None, help="manifest: file name of the dump")
    db.add_argument("--stage", default=None, help="record-failure: the failed step of dr_drill.sh")
    db.add_argument("--keep-daily", type=int, default=7)
    db.add_argument("--keep-weekly", type=int, default=4)
    ho = sub.add_parser("holding", help="market holding account (paper calculation, not a strategy): status | step")
    ho.add_argument("action", choices=["status", "step"])
    a = ap.parse_args(argv)
    # Secrets: gitignored .env (never overrides real environment variables), then redact secrets in every log line.
    from .agents.credentials import install_log_redaction, load_dotenv
    load_dotenv(REPO_ROOT / ".env")
    load_dotenv(".env")
    install_log_redaction()
    s = Settings()
    if a.cmd == "data-build":
        from .market_data.store import build_dataset
        for sym in a.symbols.split(","):
            for tf in a.timeframes.split(","):
                m = build_dataset(s.data_dir, sym, tf, download=not a.offline)
                print(json.dumps({"symbol": sym, "timeframe": tf, "dataset_id": m["dataset_id"],
                                  "rows": m["quality"]["rows"], "missing_bars": m["quality"]["missing_bars"]}))
    elif a.cmd == "research":
        from .orchestration.research_pipeline import run_research
        from .research.loop import search_pause
        if why := search_pause(s.config_dir):
            print(json.dumps({"error": f"v1 validation looks are paused: {why}"}))
            return 1
        split = lambda v: v.split(",") if v else None
        out = run_research(s.data_dir, s.config_dir, s.database_url, s.reports_dir, split(a.strategies),
                           split(a.symbols), split(a.timeframes), a.workers)
        print(json.dumps({k: out[k] for k in ("system_output", "jobs", "n_dev_trials", "ledger_verified",
                                              "report_path")}, indent=2))
        for row in out["results"]:
            print(f"{row['strategy_id']:45s} {row['verdict']:20s} "
                  f"OOS SR={row.get('oos_sharpe', float('nan')):6.2f} fails={row.get('failed_hard', '')}")
    elif a.cmd == "study":
        from .market_data.panel import build_panel, load_panel
        from .research.portfolio_study import Study, StudyError, load_study, panel_name
        try:
            if a.action == "data":
                _, cfg = load_study(s.config_dir, a.study)
                m = build_panel(s.data_dir, cfg.data, download=not a.offline, name=panel_name(a.study))
                out = {k: v for k, v in m.items() if k not in ("data_config", "perpetuals")}
            else:
                from .registry.db import Registry, make_session_factory
                study = Study(Registry(make_session_factory(s.database_url)), s.config_dir, a.study)
                if a.action == "status":
                    out = study.status()
                else:
                    panel = load_panel(s.data_dir, panel_name(a.study))
                    out = study.register(panel) if a.action == "register" else study.run(panel)
        except (StudyError, FileNotFoundError) as exc:
            print(json.dumps({"error": str(exc)}))
            return 1
        print(json.dumps(out, indent=2, default=str))
    elif a.cmd == "market-data-check":
        from .market_data.connectivity import market_data_check
        out = market_data_check(s, a.provider)
        print(json.dumps(out, indent=2, default=str))
        if a.require_fresh:
            first = [r for r in out["results"] if r["provider"] == out["results"][0]["provider"]] if out["results"] else []
            return 0 if first and all(r["tradable"] for r in first) else 1
        return 0
    elif a.cmd == "health":
        from .monitoring.health import check_health
        res = check_health(s.database_url, orchestrator=a.orchestrator, max_age=a.max_age,
                           heartbeat_path=_heartbeat_file())
        print(json.dumps(res))
        return 0 if res["healthy"] else 1
    elif a.cmd == "db":
        from sqlalchemy import create_engine

        from . import dbmigrate
        eng = create_engine(s.database_url, future=True)
        if a.action == "current":
            print(json.dumps({"dialect": eng.dialect.name, "current": dbmigrate.current_revision(eng)
                              if eng.dialect.name == "postgresql" else None, "head": dbmigrate.head_revision()}))
        elif a.action == "upgrade":
            print(json.dumps(dbmigrate.upgrade(eng)))
        else:
            eng.dispose()
            return _dr_cli(s, a)
        eng.dispose()
    elif a.cmd == "report":
        from datetime import UTC, datetime

        from .monitoring.reports import builder_for, generate_due, parse_period, write_report
        from .registry.db import make_session_factory
        b = builder_for(s, make_session_factory(s.database_url).kw["bind"])
        out_dir = s.reports_dir / "periodic"
        if a.period == "due":
            print(json.dumps(generate_due(b, out_dir), indent=2))
        else:
            path = write_report(b, parse_period(a.period, a.label, datetime.now(UTC)), out_dir, a.overwrite)
            print(path or "report exists (use --overwrite)")
    elif a.cmd == "owner":
        import getpass
        from datetime import timedelta

        from .security import owner_auth as oa

        def new_passphrase() -> bytes:
            p1 = getpass.getpass("New owner key passphrase (min 12 chars): ")
            if len(p1) < 12 or p1 != getpass.getpass("Repeat passphrase: "):
                raise SystemExit("passphrase too short or not repeated identically")
            return p1.encode()
        if a.action == "keygen":
            entry = oa.generate_keypair(Path(a.key), a.key_id, forbidden_roots=[REPO_ROOT, s.data_dir],
                                        passphrase=new_passphrase() if a.encrypt else None)
            print("Private key written to", Path(a.key).expanduser(), "(keep it OFF the server).")
            print("Public-key fingerprint:", oa.public_key_fingerprint(entry["public_key"]))
            print("Add this PUBLIC key to config/owner_keys.yaml under `keys:` (owner-reviewed change):")
            print(json.dumps(entry))
            return 0
        if a.action == "protect":
            if not a.out:
                raise SystemExit("protect needs --out <new encrypted key path>")
            out = oa.protect_private_key(Path(a.key), Path(a.out), new_passphrase())
            print("Encrypted copy written to", Path(a.out).expanduser(), "- fingerprint", out["fingerprint"])
            print("Check `aiq owner fingerprint --key", a.out, "` then securely delete the unencrypted file.")
            return 0
        if a.action == "fingerprint":
            from cryptography.hazmat.primitives import serialization
            pub = oa.load_private_key(Path(a.key)).public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw)
            pub_b64 = oa._b64(pub)
            print(json.dumps({"public_key": pub_b64, "fingerprint": oa.public_key_fingerprint(pub_b64)}))
            return 0
        if a.action == "sign":
            print(oa.sign_authorization(Path(a.key), a.key_id, a.auth_action, json.loads(a.scope),
                                        ttl=timedelta(hours=a.ttl_hours)))
            return 0
        if a.action in ("keyset", "rotate", "recover"):
            from datetime import UTC, datetime

            from .registry.db import make_session_factory
            v = oa.OwnerVerifier(s.config_dir, make_session_factory(s.database_url))
            configured = v.configured_keys()
            if a.action == "rotate":
                if not a.token_file:
                    print("rotate needs --token-file signed with a PINNED key for scope "
                          + json.dumps({"new_keyset_hash": oa.keyset_hash(configured)}))
                    return 2
                row = v.rotate(Path(a.token_file).read_text())
                print("rotated: key set", row.keyset_hash[:16], "authorised by", row.authorized_by)
                return 0
            if a.action == "recover":
                if not a.confirm_recovery:
                    print("recover replaces the pinned key set after a 72 h delay (owner actions disabled meanwhile)."
                          " Re-run with --confirm-recovery.")
                    return 2
                row = v.recover()
                print("recovery pending until", row.effective_at.isoformat(), "- key set", row.keyset_hash[:16])
                return 0
            with v.sf() as ss:
                eff, pending = v.pinned(ss, datetime.now(UTC))
            print(json.dumps({
                "configured_keyset": oa.keyset_hash(configured) if configured else None,
                "configured_keys": {k: oa.public_key_fingerprint(p) for k, p in configured.items()},
                "pinned_keyset": eff.keyset_hash if eff else None, "pinned_method": eff.method if eff else None,
                "pending_recovery_until": pending.effective_at.isoformat() if pending else None}, indent=2))
            return 0
        else:
            from .registry.db import make_session_factory
            from .risk.autonomy import AutonomyMode
            print(AutonomyMode(make_session_factory(s.database_url), s.config_dir).binding_hash())
        return 0
    elif a.cmd == "autonomy":
        from .registry.db import make_session_factory
        from .risk.autonomy import AutonomyMode
        from .risk.persistence import KillSwitchEventRow
        sf = make_session_factory(s.database_url)

        def ks_mode():
            with sf() as ss:
                last = ss.query(KillSwitchEventRow).order_by(KillSwitchEventRow.id.desc()).first()
            return last.mode if last else "NORMAL"
        am = AutonomyMode(sf, s.config_dir, kill_switch_mode=ks_mode)
        if a.action == "authorize":
            if not a.token_file or not a.days:
                print("authorize requires --days and --token-file with an owner-signed authorisation for scope "
                      + json.dumps({"binding_hash": am.binding_hash(), "days": a.days}))
                return 2
            try:
                out = am.authorize(Path(a.token_file).read_text(), a.days, a.reason or "owner authorisation")
            except PermissionError as exc:
                print(f"refused: {exc}")
                return 2
        elif a.action == "revoke":
            out = am.revoke("operator_cli", a.reason or "manual revoke")
        else:
            out = am.status_report()
        print(json.dumps(out, indent=2, default=str))
    elif a.cmd == "verify-ledger":
        from .registry.db import Registry, make_session_factory
        ok, n = Registry(make_session_factory(s.database_url)).verify_ledger()
        print(json.dumps({"ledger_ok": ok, "records_or_first_bad_seq": n}))
        return 0 if ok else 2
    elif a.cmd == "orchestrator":
        import logging
        import signal

        from .agents.runtime import build_runtime
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        rt = build_runtime(s, concurrency=a.concurrency, lease_seconds=a.lease, worker_id=a.worker_id)
        rt["orchestrator"].recover()
        logging.getLogger("aiq.orchestrator").info("orchestrator %s started: concurrency=%d lease=%ds poll=%.1fs",
                                                   a.worker_id, a.concurrency, a.lease, a.poll)
        signal.signal(signal.SIGTERM, lambda *_: rt["orchestrator"].stop())
        try:
            rt["orchestrator"].run_forever(a.poll, tick=rt["scheduler"].tick,
                                           heartbeat_path=_heartbeat_file())
        except KeyboardInterrupt:
            rt["orchestrator"].stop()
    elif a.cmd == "status":
        from sqlalchemy import select

        from .agents.runtime import build_runtime
        from .orchestration.orchestrator import AgentStateRow
        from .research.loop import CandidateRow, ResearchCycleRow
        rt = build_runtime(s)
        with rt["store"].sf() as ses:
            cycles = [{"n": c.n, "status": c.status, "started": str(c.started_at), "finished": str(c.finished_at),
                       "outcomes": (c.summary or {}).get("outcomes"), "next_cycle_at": str(c.next_cycle_at)}
                      for c in ses.scalars(select(ResearchCycleRow).order_by(ResearchCycleRow.n))]
            agents = {r.agent: {"status": r.status, "runs": r.runs, "failures": r.failures,
                                "last_outcome": r.last_outcome} for r in ses.scalars(select(AgentStateRow))}
            n_cand = len(list(ses.scalars(select(CandidateRow))))
        print(json.dumps({"tasks": rt["store"].counts(), "agents": agents, "research_cycles": cycles,
                          "candidates_total": n_cand, "llm": rt["llm"].usage_summary(),
                          "llm_enabled": rt["llm"].enabled}, indent=2, default=str))
    elif a.cmd == "llm-check":
        return _llm_check(s)
    elif a.cmd == "ai-run":
        return _ai_run(s, a.timeout)
    elif a.cmd == "api":
        from .api.app import serve as serve_api
        print(f"dashboard API on http://{a.host}:{a.port}/  (login required; create users with `aiq user add`)")
        serve_api(a.host, a.port)
    elif a.cmd == "user":
        return _user_cli(s, a)
    elif a.cmd == "contests":
        from .agents.runtime import build_runtime
        print(json.dumps(build_runtime(s)["loop"].champion_challenger.contests(a.slot), indent=2, default=str))
        return 0
    elif a.cmd == "degradation":
        from .registry.db import make_session_factory
        if a.action == "replace":
            from .agents.runtime import build_runtime
            from .portfolio.replacement import SlotSteward
            print(json.dumps(SlotSteward(build_runtime(s)["loop"], s.config_dir).run(), indent=2, default=str))
            return 0
        from .monitoring.degradation import latest_checks
        print(json.dumps(latest_checks(make_session_factory(s.database_url)), indent=2, default=str))
        return 0
    elif a.cmd == "reinstate":
        from .agents.runtime import build_runtime
        from .portfolio.replacement import ReinstatementRefused, SlotSteward
        from .registry.lifecycle import TransitionError
        from .security.owner_auth import OwnerAuthError, OwnerVerifier
        loop = build_runtime(s)["loop"]
        steward = SlotSteward(loop, s.config_dir)
        version = a.version_id if a.version_id is not None else steward.enrolled_version(a.strategy_id)
        if not a.token_file:
            scope = {"strategy_id": a.strategy_id, "version_id": version, "target": "PAPER_TRADING"}
            print("reinstate requires --token-file with an owner-signed lifecycle.owner_transition authorisation for "
                  f"scope {json.dumps(scope)}")
            return 2
        try:
            out = steward.reinstate(
                a.strategy_id, Path(a.token_file).read_text(), OwnerVerifier(s.config_dir, loop.sf),
                a.reason or "owner reinstatement", version)
        except (ReinstatementRefused, TransitionError, OwnerAuthError, KeyError) as exc:
            print(f"refused: {exc}")
            return 3
        print(json.dumps(out, indent=2, default=str))
        return 0
    elif a.cmd == "promotion":
        from .registry.db import make_session_factory
        from .registry.promotion import promotion_decisions
        print(json.dumps(promotion_decisions(make_session_factory(s.database_url), a.strategy_id), indent=2,
                         default=str))
        return 0
    elif a.cmd == "holding":
        from .portfolio.holding import HoldingAccount, run_scheduled
        from .registry.db import make_session_factory
        sf = make_session_factory(s.database_url)
        out = run_scheduled(s, sf) if a.action == "step" else HoldingAccount(sf, s.config_dir).status()
        print(json.dumps(out, indent=2, default=str))
    elif a.cmd == "intel":
        return _intel_cli(s, a)
    elif a.cmd == "provenance":
        return _provenance_cli(s, a)
    elif a.cmd == "notify":
        return _notify_cli(s, a)
    elif a.cmd == "guardian":
        return _guardian_cli(s, a)
    elif a.cmd in ("dashboard", "cost-report"):
        from .agents.runtime import build_runtime
        from .monitoring.dashboard import render_html, serve, snapshot
        rt = build_runtime(s)
        if a.cmd == "dashboard":
            print(f"dashboard on http://{a.host}:{a.port}/  (JSON: /api/costs.json)")
            serve(rt, a.host, a.port)
        else:
            Path(a.out).parent.mkdir(parents=True, exist_ok=True)
            Path(a.out).write_text(render_html(snapshot(rt)))
            print(a.out)
    elif a.cmd == "grammar":
        from .agents.runtime import build_runtime
        ai = build_runtime(s)["ai"]
        if a.action == "list":
            print(json.dumps(ai.extensions(), indent=2, default=str))
        elif a.action == "registry":
            print(json.dumps({"scope": "experimental_research", "log_verified": ai.adoption.verify_log(),
                              "components": ai.adoption.registry()}, indent=2))
        elif a.action == "auto-adopt":
            pending = [e["id"] for e in ai.extensions() if e["status"] == "PROPOSED"]
            print(json.dumps([ai.adoption.consider(x, ai.decide_extension) for x in pending], indent=2, default=str))
        elif a.action == "retire":
            if not a.ext_id:
                ap.error("ext_id required")
            print(json.dumps(ai.adoption.retire(a.ext_id, "owner", a.note), indent=2))
        else:
            if not a.ext_id:
                ap.error("ext_id required")
            print(json.dumps(ai.decide_extension(a.ext_id, a.action == "adopt", "owner", a.note), indent=2))
    elif a.cmd in ("paper", "kill-switch"):
        return _paper_cli(s, a)
    elif a.cmd == "ml":
        from .machine_learning.cli_ml import ml_cli
        return ml_cli(s, a)
    elif a.cmd == "sandbox-check":
        from .research.sandbox import SandboxError, SandboxUnavailable, verify_isolation
        try:
            print(json.dumps(verify_isolation(fresh=True), indent=2))
        except (SandboxError, SandboxUnavailable) as exc:
            raise SystemExit(f"AI-written code must not run on this host: {exc}") from exc
    elif a.cmd == "secret-scan":
        import subprocess

        from .agents.credentials import scan_for_secrets
        files = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True, text=True).stdout.split()
        hits = scan_for_secrets([REPO_ROOT / f for f in files if (REPO_ROOT / f).is_file()])
        print(json.dumps({"files_scanned": len(files), "hits": hits}, indent=2))
        return 3 if hits else 0
    return 0


def _dr_cli(s: Settings, a) -> int:
    """Backups and restore drills (docs/BACKUP_AND_RECOVERY.md). Exit 0 OK, 2 verification failed."""
    import sys

    from . import dr
    out = Path(a.out) if a.out else s.data_dir / "backups"
    if a.action == "backup":
        b = dr.verified_backup(s.database_url, out)
        print(json.dumps({"backup": str(b["path"]), "manifest": str(b["manifest"]), "sha256": b["sha256"],
                          "bytes": b["bytes"], "schema_revision": b["fingerprint"]["schema_revision"]}))
        return 0
    if a.action == "drill":
        rep = dr.drill(s.database_url, out, dump=Path(a.dump) if a.dump else None, keep_scratch=a.keep_scratch)
        print(json.dumps(rep, indent=2, default=str))
        return 0 if rep.get("ok") else 2
    if a.action == "fingerprint":
        print(json.dumps(dr.fingerprint(s.database_url)))
        return 0
    if a.action == "manifest":            # fingerprint JSON on stdin (taken BEFORE the dump) -> manifest JSON
        fp = json.loads(sys.stdin.read())
        if not (a.sha256 and a.file and a.bytes is not None):
            raise SystemExit("manifest needs --sha256, --bytes and --file")
        print(json.dumps({"backup_file": a.file, "sha256": a.sha256, "bytes": a.bytes, "fingerprint": fp}, indent=2))
        return 0
    if a.action == "record-backup":       # manifest JSON on stdin, AFTER it was written: BACKUP OK event
        man = json.loads(sys.stdin.read())
        dr.record(s.database_url, dr.BACKUP, "OK", sha=man["sha256"], size=man["bytes"],
                  revision=man["fingerprint"].get("schema_revision"), detail={"file": man["backup_file"]})
        return 0
    if a.action == "record-failure":      # a drill or backup stage failed in dr_drill.sh: recorded FAILED
        kind = dr.DRILL if a.stage in ("createdb", "restore", "verify") else dr.BACKUP
        dr.record(s.database_url, kind, "FAILED", detail={"stage": a.stage, "file": a.file, "runner": "dr_drill.sh",
                                                          "problems": [f"stage {a.stage} failed"]})
        return 0
    if a.action == "verify-restore":      # manifest JSON on stdin; verifies the scratch database, records the drill
        if not a.database or not a.database.startswith(dr.SCRATCH_PREFIX):
            raise SystemExit(f"--database must name a scratch database ({dr.SCRATCH_PREFIX}...)")
        man = json.loads(sys.stdin.read())
        try:
            v = dr.verify_restore(dr._scratch_url(s.database_url, a.database), man["fingerprint"])
        except Exception as exc:  # noqa: BLE001 - a failed verification is a recorded result
            v = {"ok": False, "problems": [f"{type(exc).__name__}: {str(exc)[:200]}"]}
        dr.record(s.database_url, dr.DRILL, "OK" if v["ok"] else "FAILED", sha=man.get("sha256"),
                  size=man.get("bytes"), revision=man["fingerprint"].get("schema_revision"),
                  detail={"backup_file": man.get("backup_file"), "scratch_database": a.database,
                          "problems": v.get("problems", []), "runner": "dr_drill.sh"})
        print(json.dumps(v, indent=2, default=str))
        return 0 if v["ok"] else 2
    print(json.dumps({"removed": dr.prune(out, a.keep_daily, a.keep_weekly)}))
    return 0


def _guardian_cli(s: Settings, a) -> int:
    from .monitoring.guardian import CRITICAL, GuardianRunRow, SystemGuardian
    from .registry.db import make_session_factory
    try:
        sf = make_session_factory(s.database_url)
        g = SystemGuardian(sf, s.config_dir, s.data_dir, s.reports_dir)
        if a.action != "check":
            return _guardian_read(sf, g, a, GuardianRunRow)
        rep = g.run("cli", recover=not a.no_recover)
    except Exception as exc:  # noqa: BLE001 - the database itself is down: the outbox lives there too
        rep = {"overall": CRITICAL, "checks": {"database": {"status": CRITICAL,
                                                           "summary": "Guardian could not run (database unreachable?): "
                                                                      f"{type(exc).__name__}"}}}
        if a.action == "check" and a.notify:     # dead-man path: deliver directly, no outbox
            from .notifications import TelegramAdapter, telegram_credentials
            creds = telegram_credentials()
            rep["delivery"] = "NO_CREDENTIAL"
            if creds is not None:
                ad = TelegramAdapter(creds)
                try:
                    ad.send(f"AI Quant OS System Guardian CRITICAL: could not run ({type(exc).__name__}; database "
                            "unreachable?). Nothing can be recorded or alerted through the outbox until it recovers.")
                    rep["delivery"] = "SENT"
                except Exception as dexc:  # noqa: BLE001
                    rep["delivery"] = f"FAILED: {type(dexc).__name__}"
                finally:
                    ad.close()
        print(json.dumps(rep, indent=2, default=str))
        return 2
    if a.notify:
        from .notifications import Notifier
        with Notifier(sf, s.config_dir) as n:
            rep["delivery"] = {"queued": n.collect(), **n.dispatch()}
    print(json.dumps(rep, indent=2, default=str))
    return 2 if rep["overall"] == CRITICAL else 0


def _guardian_read(sf, g, a, GuardianRunRow) -> int:  # noqa: N803 - model class passed in
    from sqlalchemy import select

    from .monitoring.guardian import CRITICAL
    if a.action == "history":
        with sf() as ss:
            rows = ss.scalars(select(GuardianRunRow).order_by(GuardianRunRow.id.desc()).limit(a.limit)).all()
            print(json.dumps([{"id": r.id, "ts": str(r.ts), "source": r.source, "overall": r.overall,
                               "not_ok": {k: v["status"] for k, v in r.checks.items() if v["status"] != "OK"},
                               "actions": r.actions} for r in rows], indent=2, default=str))
        return 0
    rep = g.report()
    print(json.dumps(rep, indent=2, default=str))
    return 2 if rep["overall"] == CRITICAL else 0


def _notify_cli(s: Settings, a) -> int:
    from datetime import UTC, datetime

    from .notifications import Notifier, RecordingAdapter
    from .registry.db import make_session_factory
    sf = make_session_factory(s.database_url)
    n = Notifier(sf, s.config_dir, adapter=RecordingAdapter() if a.dry_run else None)
    if a.action == "status":                 # never prints credentials: only whether they are present
        print(json.dumps(n.status(), indent=2, default=str))
    elif a.action == "collect":
        print(json.dumps({"queued": n.collect()}))
    elif a.action == "dispatch":
        print(json.dumps({"queued": n.collect(), **n.dispatch()}, default=str))
    else:
        now = datetime.now(UTC)
        n.enqueue(f"test:{now:%Y%m%dT%H%M%S}", "info", "notifications", "Test notification",
                  "If you can read this, notification-only delivery works. Nothing can be controlled from here.")
        out = n.dispatch()
        if a.dry_run:
            print(n.adapter.sent[-1] if n.adapter.sent else "(nothing rendered)")
        print(json.dumps(out))
        n.close()
        return 0 if out["status"] in ("OK",) else 2
    n.close()
    return 0


def _provenance_cli(s: Settings, a) -> int:
    from .registry.db import make_session_factory
    from .research.information_policy import InformationPolicy
    from .research.lineage import LineageAudit
    audit = LineageAudit(make_session_factory(s.database_url), InformationPolicy.load(s.config_dir))
    rep = audit.run()
    if a.record:
        rep["recorded"] = audit.record(rep)
    if not a.details:
        rep = {k: v for k, v in rep.items() if k != "artefacts"}
    print(json.dumps(rep, indent=2, default=str))
    return 0


def _intel_cli(s: Settings, a) -> int:
    from .intelligence.collector import IntelCollector
    from .intelligence.conditions import MarketConditions
    from .registry.db import make_session_factory
    sf = make_session_factory(s.database_url)
    cond = MarketConditions(sf, s.data_dir)
    if a.action == "collect":
        out = IntelCollector(sf, s.config_dir, conditions=cond.latest_regimes).collect(only=a.source)
    elif a.action == "conditions":
        out = cond.compute()
    elif a.action == "analyze":
        from .agents.runtime import build_llm_gateway
        from .intelligence.analyst import MarketIntelligenceAgent
        out = MarketIntelligenceAgent(sf, build_llm_gateway(s.config_dir, sf)).run()
    elif a.action == "export":                              # JSON lines with full provenance, oldest first
        from .intelligence.collector import export_items
        for row in export_items(sf):
            print(json.dumps(row, default=str))
        return 0
    else:
        from .api.intel import intelligence_view
        out = intelligence_view(sf, s.config_dir, limit=20)
    print(json.dumps(out, indent=2, default=str))
    return 0


def _user_cli(s: Settings, a) -> int:
    import getpass

    from .api.auth import AuthService
    from .registry.db import make_session_factory
    auth = AuthService(make_session_factory(s.database_url))
    if a.action == "list":
        print(json.dumps(auth.users(), indent=2, default=str))
        return 0
    if not a.username:
        print("username required")
        return 2
    try:
        if a.action in ("add", "passwd"):
            label = "new password" if a.action == "passwd" else "password"
            pw = getpass.getpass(f"{label} for {a.username} (min 12 chars): ")
            if pw != getpass.getpass("repeat password: "):
                print("passwords differ")
                return 2
            if a.action == "add":
                auth.add_user(a.username, a.role or "viewer", pw, created_by="cli")
            else:  # revokes every existing session of the user
                auth.set_password(a.username, pw, actor="cli")
        elif a.action == "role":
            if a.role is None:
                print("--role required")
                return 2
            auth.set_role(a.username, a.role, actor="cli")
        else:
            auth.set_active(a.username, a.action == "enable", "cli")
    except ValueError as exc:
        print(f"refused: {exc}")
        return 2
    print(json.dumps({"ok": True, "user": a.username, "action": a.action}))
    return 0


def _paper_cli(s: Settings, a) -> int:
    from datetime import UTC, datetime

    from .agents.runtime import build_runtime
    from .risk.engine import Mode
    p = build_runtime(s)["paper"]()
    now = datetime.now(UTC)
    if a.cmd == "kill-switch":
        if a.action == "engage":
            p["kill"].engage(Mode(a.mode), "operator_cli", a.reason or "manual")
        elif a.action == "release":
            if not a.token_file:
                print("release requires --token-file with an owner-signed authorisation for scope "
                      + json.dumps({"scope": p["kill"].scope}))
                return 2
            try:
                p["kill"].release("owner", a.reason or "manual release", Path(a.token_file).read_text())
            except PermissionError as exc:
                print(f"refused: {exc}")
                return 2
        print(json.dumps({"mode": p["kill"].refresh().value, "events": p["kill"].events()[-10:]}, indent=2))
        return 0
    if a.action == "step":
        out = p["engine"].step(now)
    elif a.action == "reconcile":
        p["service"].sync(now)
        out = p["service"].reconcile(now, p["cfg"]["quote_asset"])
    elif a.action == "audit":
        out = p["auditor"].audit(now)
    elif a.action == "feed-check":
        out = {}
        for sym in ("BTCUSDT", "ETHUSDT"):
            for tf in ("1h", "4h", "1d"):
                try:
                    df = p["engine"].feed.closed_bars(sym, tf, now, 3)
                    import pandas as pd

                    from .market_data.models import TIMEFRAME_FREQ
                    close = df.index[-1] + pd.Timedelta(TIMEFRAME_FREQ[tf])
                    age = (pd.Timestamp(now) - close).total_seconds()
                    lim = p["risk"].limits.max_data_age_seconds[tf]
                    out[f"{sym}:{tf}"] = {"last_bar_open": str(df.index[-1]), "last_close": float(df["close"].iloc[-1]),
                                          "age_s": round(age), "max_age_s": lim, "fresh_enough": age <= lim}
                except Exception as exc:  # noqa: BLE001
                    out[f"{sym}:{tf}"] = {"error": str(exc)}
    else:
        book = p["tracker"].book()
        out = {"simulated": True, "kill_switch": p["kill"].refresh().value, "cash": book["cash"],
               "positions": book["positions"], "realized_pnl": book["realized_pnl"], "fees": book["fees"],
               "enrollments": [{"strategy_id": e.strategy_id, "status": e.status, "symbol": e.symbol,
                                "timeframe": e.timeframe, "forward_start": str(e.period_start), "period": e.period,
                                "last_decision": e.last_decision} for e in p["engine"].enrollments()],
               "open_orders": [{"coid": o.client_order_id, "side": o.side, "type": o.type, "qty": o.quantity,
                                "status": o.status} for o in p["service"].orders({"NEW", "PARTIALLY_FILLED"})],
               "recent_incidents": [e for e in p["service"].events() if e["severity"] == "incident"][-10:]}
    print(json.dumps(out, indent=2, default=str))
    return 0


def _llm_check(s: Settings) -> int:
    """Real integration check. Spends at most a fraction of a cent (one cheap-tier call, cached afterwards)."""
    from pydantic import BaseModel, ConfigDict

    from .agents.llm import LLMError
    from .agents.runtime import build_runtime

    class Echo(BaseModel):
        model_config = ConfigDict(extra="forbid")
        ok: bool
        model_family: str
        one_line_summary: str

    rt = build_runtime(s)
    llm = rt["llm"]
    out = {"credential_source": llm.credential_source, "enabled": llm.enabled, "availability": llm.availability()}
    if out["availability"]["available"]:
        try:
            r = llm.run(agent="runtime_check", tier="cheap", schema=Echo, max_tokens=300, effort="low", use_cache=False,
                        instructions="You are a health-check endpoint. Answer briefly.",
                        task="Return ok=true, your model family name, and one sentence saying what a deflated Sharpe "
                             "ratio corrects for.")
            out["call"] = r.model_dump()
        except LLMError as exc:
            out["call_error"] = f"{type(exc).__name__}: {exc}"
    out["usage_all_time"] = llm.usage_by_agent(None)
    out["usage_summary"] = llm.usage_summary()
    print(json.dumps(out, indent=2, default=str))
    return 0 if "call" in out else 1


def _ai_run(s: Settings, timeout: int) -> int:
    import time
    import uuid

    from .agents.runtime import build_runtime
    from .orchestration.orchestrator import Orchestrator
    rt = build_runtime(s, worker_id="ai-run-cli")
    store = rt["store"]
    kinds = ["ai_research_cycle", "ai_develop", "ai_evaluate"]
    orch = Orchestrator(store, {k: rt["orchestrator"].handlers[k] for k in kinds}, "ai-run-cli", 1, 900)
    store.enqueue("ai_research_cycle", {"manual": True}, f"ai-manual:{uuid.uuid4().hex[:12]}", max_attempts=2)
    deadline = time.time() + timeout
    while time.time() < deadline:
        orch.run_once()
        if not store.active(kinds):
            break
        time.sleep(1)
    print(json.dumps({"ai_engine": rt["ai"].status(), "usage": rt["llm"].usage_by_agent(None),
                      "availability": rt["llm"].availability(probe=False)}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
