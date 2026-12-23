"""Paper Performance Auditor (deterministic). Watches every paper strategy and the paper account.

Per strategy it measures realised implementation shortfall (fill vs decision close, against the cost assumption),
paper P&L and drawdown on its allocated capital, and runs prospective forward validation of the frozen
configuration. Two result families are reported SEPARATELY and labelled:
- `paper_execution`: computed only from the paper fill ledger and portfolio snapshots (what the simulated paper
  account actually did, incl. causal fill delay, partial fills, fees and stops);
- `theoretical_forward_backtest`: the idealised backtest of the frozen configuration on the same forward bars.
Neither is ever fed back into research or optimisation.
It also runs the sequential degradation detector (monitoring/degradation.py) on the frozen configuration's forward
returns. The auditor may SUSPEND a strategy (lifecycle actor `performance_auditor`); a suspended champion vacates
its slot at once (portfolio/replacement.py fills it through the normal promotion path). It NEVER promotes anything
to LIVE_CANDIDATE or live. A forward PASS only marks the strategy as eligible for an owner review."""
from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd
from sqlalchemy import select

from ..backtesting.costs import CostModel
from ..backtesting.metrics import max_drawdown
from ..execution.paper_engine import PaperEnrollmentRow, PaperTradingEngine, _aware, pending_reinstatement
from ..market_data.live_feed import FeedUnavailable
from ..portfolio.tracker import PortfolioSnapshotRow
from ..registry.lifecycle import Actor, State
from ..research.spec import ComposedStrategy, StrategySpec
from ..validation.evidence import ForwardEvidenceRow
from ..validation.forward import forward_validate


class PaperAuditor:
    def __init__(self, engine: PaperTradingEngine, cfg: dict, costs: CostModel):
        self.e, self.cfg, self.costs = engine, cfg, costs
        from ..registry.db import Base, install_append_only
        bind = engine.sf.kw["bind"]
        Base.metadata.create_all(bind, tables=[ForwardEvidenceRow.__table__])
        install_append_only(bind, ["forward_evidence"])
        from .degradation import DegradationMonitor
        self.degradation = DegradationMonitor(engine.sf, engine.config_dir, costs)

    def _window(self, r: PaperEnrollmentRow, now: datetime) -> pd.DataFrame:
        """The whole forward window plus indicator warm-up. The engine's fixed decision lookback is shorter than the
        pre-registered looks on 1h/4h (90 d of 1h = 2160 bars), which made them undecidable."""
        from ..market_data.models import TIMEFRAME_FREQ
        from ..portfolio.champion_challenger import WARMUP_BARS
        freq = pd.Timedelta(TIMEFRAME_FREQ[r.timeframe])
        bars = int(np.ceil((pd.Timestamp(now) - pd.Timestamp(r.period_start)) / freq))
        return self.e.feed.closed_bars(r.symbol, r.timeframe, now, max(bars, 0) + WARMUP_BARS)

    def _prospective(self, r: PaperEnrollmentRow, now: datetime) -> dict:
        """Pre-registered prospective decision for the enrolment's frozen configuration (see validation/prospective)."""
        from ..validation.prospective import (
            PASS,
            ProspectiveError,
            ProspectiveValidator,
            advancing_clock,
            canonical_digest,
            composed_manifest,
        )
        pv = ProspectiveValidator(self.e.sf, clock=advancing_clock(now))
        running = composed_manifest(r.strategy_id, r.spec, r.params, self.e.config_dir, config_hash=r.config_hash)
        try:
            reg = pv.current(r.strategy_id)
            if reg is None:            # enrolled before prospective validation existed: freeze now, start after now
                reg = pv.register(running)
            try:
                df = self._window(r, now)
            except FeedUnavailable as exc:
                return {"status": "DATA_UNAVAILABLE", "registration": reg.id, "reasons": [str(exc)]}
            strat = ComposedStrategy(StrategySpec(**r.spec), **r.params)
            kw = {"running_manifest": running, "validation_max_drawdown": r.validation_max_drawdown}
            out = pv.evaluate(reg, strat, df, self.costs, **kw)
            stale_pass = out.get("status") == PASS and canonical_digest(running) != reg.manifest_digest
            if r.status == "ACTIVE" and (out.get("status") == "INVALIDATED_MODIFIED" or stale_pass):
                # material modification (also after a PASS: engine, costs, risk policy...): new version from zero.
                # A FAIL / INSUFFICIENT / TERMINATED verdict is never restarted automatically.
                new = pv.register(running)
                out = {**pv.evaluate(new, strat, df, self.costs, **kw), "restarted_from_version": reg.version}
            return out
        except ProspectiveError as exc:  # e.g. a replayed (simulated) clock against a genuine registration
            return {"status": "REFUSED", "reasons": [str(exc)]}

    def _degradation(self, r: PaperEnrollmentRow, now: datetime) -> dict:
        """Sequential degradation check of the frozen configuration; WATCH is announced once per episode."""
        before = self.degradation.last_status(r.strategy_id)
        try:
            df = self._window(r, now)
            strat = ComposedStrategy(StrategySpec(**r.spec), **r.params)
        except FeedUnavailable as exc:
            return {"status": "DATA_UNAVAILABLE", "reason": str(exc)}
        except Exception as exc:  # noqa: BLE001 - one enrolment never aborts the audit of the others
            out = {"status": "ERROR", "reason": f"{type(exc).__name__}: {str(exc)[:300]}"}
        else:
            out = self.degradation.check(r.strategy_id, r.config_hash, r.period_start, strat, df, now)
        if out["status"] in ("WATCH", "ERROR") and before != out["status"]:
            self.e.svc.log_event(now, f"degradation_{out['status'].lower()}", "warning", strategy_id=r.strategy_id,
                                 statistic=out.get("statistic"), threshold=out.get("threshold"),
                                 reason=out.get("reason"))
        return out

    def _shortfall_bps(self, sid: str, since: datetime | None = None) -> tuple[float | None, int]:
        xs = []
        for f in self._fills(sid, since):
            o = self.e.svc.order(f.client_order_id)
            if o is None or o.purpose != "rebalance" or not f.decision_price:
                continue
            sign = 1 if f.side == "buy" else -1
            xs.append(sign * (f.price / f.decision_price - 1) * 1e4)
        return (float(np.mean(xs)) if xs else None), len(xs)

    def _fills(self, sid: str, since: datetime | None) -> list:
        return [f for f in self.e.tracker.fills(sid) if since is None or _aware(f.ts) >= since]

    def _strategy_pnl(self, sid: str, since: datetime | None = None) -> pd.Series:
        """Cumulative paper P&L; with `since`, only of the forward period that began then (starting at zero)."""
        with self.e.sf() as s:
            rows = list(s.scalars(select(PortfolioSnapshotRow).where(PortfolioSnapshotRow.account == self.e.account)
                                  .order_by(PortfolioSnapshotRow.ts)))
        pnl = pd.Series({_aware(r.ts): (r.by_strategy.get(sid, {}).get("cash_flow", 0.0)
                                        + r.by_strategy.get(sid, {}).get("value", 0.0)) for r in rows}, dtype=float)
        if since is None or pnl.empty:
            return pnl
        # the old position is closed when a period starts: its result is the cash flow of the earlier fills plus the
        # value of a remainder too small to sell (at its last fill price)
        old = [f for f in self.e.tracker.fills(sid) if _aware(f.ts) < since]
        base = sum((-1 if f.side == "buy" else 1) * f.price * f.qty - f.fee for f in old)
        if old:
            base += sum((1 if f.side == "buy" else -1) * f.qty for f in old) * old[-1].price
        return pnl[pnl.index >= since] - base

    def _paper_execution(self, sid: str, weight: float, since: datetime | None = None) -> dict:
        pnl = self._strategy_pnl(sid, since)
        fills = self._fills(sid, since)
        capital = max(weight, 1e-9) * self.e.tracker.initial_cash
        out: dict = {"source": "paper fills and portfolio snapshots (SIMULATED execution)", "fills": len(fills),
                     "fees": float(sum(f.fee for f in fills)), "snapshots": int(len(pnl))}
        if len(pnl) < 2 or weight <= 0:
            return {**out, "return_on_allocation": None, "sharpe": None, "max_drawdown_pct_of_allocation": None}
        eq = capital + pnl
        rets = eq.pct_change().dropna()
        step = pd.Series(pnl.index).diff().median()
        ppy = pd.Timedelta("365D") / step if step and step > pd.Timedelta(0) else None
        sharpe = float(rets.mean() / rets.std() * np.sqrt(ppy)) if ppy and rets.std() > 0 else None
        return {**out, "return_on_allocation": float(pnl.iloc[-1] / capital), "sharpe": sharpe,
                "max_drawdown_pct_of_allocation": float(((pnl.cummax() - pnl).max() / capital) * 100),
                "since": str(pnl.index[0])}

    def audit(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(UTC)
        a = self.cfg["auditor"]
        assumed = self.costs.half_spread_bps + self.costs.slippage_bps
        out: dict = {"ts": now.isoformat(), "simulated": True, "strategies": {}}
        curve = self.e.tracker.equity_curve()
        if curve:
            eq = pd.Series([v for _, v in curve], index=[t for t, _ in curve])
            out["account"] = {"equity": float(eq.iloc[-1]), "return": float(eq.iloc[-1] / self.e.tracker.initial_cash - 1),
                              "max_drawdown": float(max_drawdown(eq)), "snapshots": len(eq),
                              "since": str(eq.index[0])}
        for r in self.e.enrollments():
            with self.e.sf() as s:
                if r.status == "ACTIVE" and pending_reinstatement(s, r.strategy_id) is not None:
                    r.status = "REINSTATING"       # detached copy: not judged until its new period has started
            res: dict = {"status": r.status, "config_hash": r.config_hash, "forward_start": str(r.period_start),
                         "period": r.period}
            since = r.period_since if r.period > 1 else None     # a reinstated strategy is judged on its new period
            sf_bps, n = self._shortfall_bps(r.strategy_id, since)
            res["shortfall"] = {"mean_bps": sf_bps, "fills": n, "assumed_bps": assumed}
            pnl = self._strategy_pnl(r.strategy_id, since)
            capital = max(r.weight, 1e-9) * self.e.tracker.initial_cash
            dd_pct = float(((pnl.cummax() - pnl).max() / capital) * 100) if len(pnl) and r.weight > 0 else 0.0
            res["paper_pnl"] = float(pnl.iloc[-1]) if len(pnl) else 0.0
            res["paper_drawdown_pct_of_allocation"] = dd_pct
            res["paper_execution"] = self._paper_execution(r.strategy_id, r.weight, since)
            try:
                df = self._window(r, now)
                strat = ComposedStrategy(StrategySpec(**r.spec), **r.params)
                res["forward_validation"] = forward_validate(
                    strat, df, r.timeframe, pd.Timestamp(r.period_start),
                    self.cfg["forward_validation"], self.costs, validation_max_drawdown=r.validation_max_drawdown,
                    now=pd.Timestamp(now))
            except FeedUnavailable as exc:
                res["forward_validation"] = {"status": "DATA_UNAVAILABLE", "reasons": [str(exc)],
                                             "source": "idealised backtest (data unavailable)"}
            res["theoretical_forward_backtest"] = res["forward_validation"]
            if r.status == "ACTIVE":
                res["degradation"] = self._degradation(r, now)
            res["prospective"] = self._prospective(r, now)
            reasons = []
            if r.status == "ACTIVE":
                if sf_bps is not None and n >= a["min_fills_for_shortfall"] and \
                        sf_bps > a["max_shortfall_multiple"] * assumed:
                    reasons.append(f"implementation shortfall {sf_bps:.1f} bps > {a['max_shortfall_multiple']}x "
                                   f"assumed {assumed} bps")
                if dd_pct > a["suspend_drawdown_pct"]:
                    reasons.append(f"paper drawdown {dd_pct:.1f}% of allocation > {a['suspend_drawdown_pct']}%")
                if res["forward_validation"].get("status") == "FAIL":
                    reasons.append("forward validation FAIL: " + "; ".join(res["forward_validation"]["reasons"]))
                if res["prospective"].get("status") in ("FAIL", "INSUFFICIENT_EVIDENCE", "TERMINATED_SAFETY"):
                    reasons.append(f"prospective validation {res['prospective']['status']}")
                if res["degradation"].get("status") == "DEGRADED":
                    reasons.append(res["degradation"]["reason"])
            if reasons:
                self.e.reg.transition(r.strategy_id, State.SUSPENDED, Actor.AUDITOR, "; ".join(reasons),
                                      {"audit": {k: v for k, v in res.items()
                                                if k not in ("forward_validation", "theoretical_forward_backtest")}})
                with self.e.sf.begin() as s:
                    row = s.get(PaperEnrollmentRow, r.strategy_id)
                    row.status, row.status_reason = "SUSPENDED", "; ".join(reasons)
                from ..validation.prospective import ProspectiveValidator, advancing_clock
                pv = ProspectiveValidator(self.e.sf, clock=advancing_clock(now))
                reg = pv.current(r.strategy_id)
                if reg is not None:      # early termination for safety: never a successful validation
                    pv.terminate(reg, "auditor suspension: " + "; ".join(reasons))
                from ..portfolio.replacement import vacate_champion
                vacated = vacate_champion(self.e.sf, r.strategy_id, "auditor suspension: " + "; ".join(reasons))
                if vacated:
                    res["vacated_slot"] = vacated
                res["action"] = "SUSPENDED"
                res["reasons"] = reasons
            else:
                res["action"] = "none"
            # mandatory prospective validation: the pre-registered decision, not the rolling forward check, decides
            res["eligible_for_owner_review"] = (r.status == "ACTIVE" and not reasons
                                                and res["forward_validation"].get("status") == "PASS"
                                                and res["prospective"].get("status") == "PASS")
            out["strategies"][r.strategy_id] = res
            fv = res["forward_validation"]
            with self.e.sf.begin() as s:     # trusted, append-only evidence for promotion guards (§26)
                s.add(ForwardEvidenceRow(
                    ts=now, strategy_id=r.strategy_id, config_hash=r.config_hash, forward_start=r.period_start,
                    forward_days=float(fv.get("forward_days") or 0.0), status=str(fv.get("status")),
                    eligible=bool(res["eligible_for_owner_review"]), kind="paper_forward", source="paper_auditor",
                    report={"paper_execution": res["paper_execution"], "metrics": fv.get("metrics"),
                            "prospective": {k: res["prospective"].get(k) for k in
                                            ("status", "registration", "version", "manifest_digest", "start")},
                            "data": fv.get("data"), "action": res["action"]}))
        self.e.svc.log_event(now, "paper_audit", report=out)
        return out
