"""Deterministic paper-promotion gate (§7, §19, §26: automated promotion through deterministic validation gates).

The research loop promotes a strategy from VALIDATED to PAPER_TRADING only when every check below passes. The
gate never lowers or reinterprets a validation threshold: it re-checks, at promotion time, facts that the earlier
Critic verdict relied on, and it adds operational conditions. Every decision (promoted or blocked) is written to
the tamper-evident experiment ledger with all checks, so a promotion is auditable and a blocked one is never silent.

Checks (all must pass; fail closed when a fact cannot be read):
- registry state is VALIDATED (REJECTED / FAILED / SUSPENDED / RETIRED strategies are never promoted);
- the strategy's LATEST verdict in the ledger (Critic or scheduled re-validation) is APPROVED_FOR_PAPER with no
  failed hard gate, for exactly the candidate's config hash; no AI Critic veto (candidate status or ledger review);
- the candidate's frozen configuration (config hash) is the strategy's latest registered version: a strategy that
  was modified after its verdict (re-optimised parameters, new code) must be validated again;
- the verdict is not older than `max_verdict_age_days` and not dated in the future (ledger time is real UTC);
- the verdict records the digest of the current `config/validation.yaml` (a verdict without one, or judged under
  other thresholds, waits for the strategy monitor's next re-validation);
- the paper kill switch is NORMAL (no promotions while trading is suspended);
- the number of strategies in PAPER_TRADING stays within `max_paper_strategies`;
- live trading stays impossible (`live_venue_available` false, live capital 0) — promotion is paper only.

The loop evaluates the gate before the one-time holdout confirmation (a blocked candidate never consumes it) and
again right before the transition. A blocked candidate stays VALIDATED and under the strategy monitor's
re-validation; it is not retried automatically in later cycles (known limitation, documented in
docs/evidence/AUTONOMOUS_PAPER_PROMOTION.md).

Paper promotion is not live eligibility: live states still require a genuine prospective PASS and a signed owner
authorisation (`registry.db`), which this module cannot create.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from ..config import load_yaml
from .db import ExperimentRow, Registry, StrategyRow, StrategyVersionRow
from .lifecycle import State

DECISION_KIND = "paper_promotion_decision"


class PromotionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    max_verdict_age_days: int = Field(30, ge=1, le=90)
    max_paper_strategies: int = Field(6, ge=1, le=20)
    require_kill_switch_normal: bool = True


CLOCK_SKEW = timedelta(minutes=5)


def _ledger_now() -> datetime:
    """The experiment ledger stamps records with real UTC time, so verdict age is measured on the same base."""
    return datetime.now(UTC)


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class PromotionDecision:
    strategy_id: str
    eligible: bool
    checks: list[Check] = field(default_factory=list)
    policy_version: int = 0
    validation_config_digest: str = ""

    @property
    def failed(self) -> list[str]:
        return [c.name for c in self.checks if not c.passed]

    def as_dict(self) -> dict:
        return {"strategy_id": self.strategy_id, "eligible": self.eligible, "failed": self.failed,
                "checks": [asdict(c) for c in self.checks], "policy_version": self.policy_version,
                "validation_config_digest": self.validation_config_digest}


def gates_digest(gates: dict) -> str:
    """Digest of the parsed validation thresholds (formatting and comments do not matter)."""
    return hashlib.sha256(json.dumps(gates, sort_keys=True, default=str).encode()).hexdigest()


def config_digest(path: Path) -> str:
    return gates_digest(load_yaml(path))


def _aware(ts: datetime) -> datetime:  # ledger timestamps are ISO strings written in UTC
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


class PaperPromotionGate:
    def __init__(self, registry: Registry, config_dir: Path, kill_switch_mode=None,
                 clock=lambda: datetime.now(UTC)):
        self.reg, self.sf, self.config_dir, self.clock = registry, registry.sf, config_dir, clock
        self.policy = PromotionPolicy(**load_yaml(config_dir / "promotion.yaml"))
        self.kill_switch_mode = kill_switch_mode  # () -> "NORMAL" | ... ; None = cannot be read -> fail closed

    # ---- facts -----------------------------------------------------------------------------------------------
    @staticmethod
    def _latest(s: Session, sid: str, kinds: tuple[str, ...]) -> ExperimentRow | None:
        return s.scalar(select(ExperimentRow).where(ExperimentRow.strategy_id == sid, ExperimentRow.kind.in_(kinds))
                        .order_by(ExperimentRow.seq.desc()).limit(1))

    def _live_impossible(self) -> tuple[bool, str]:
        try:
            autonomy = load_yaml(self.config_dir / "autonomy.yaml")
            live_venue = autonomy["live_venue_available"]
            capital = autonomy["mandate"]["max_capital_usd"]
            ok = live_venue is False and isinstance(capital, int | float) and float(capital) == 0.0
        except Exception as exc:  # noqa: BLE001 - unreadable safety configuration -> fail closed
            return False, f"cannot read live safety configuration: {type(exc).__name__}: {exc}"
        return ok, f"live_venue_available={live_venue}, authorized live capital={capital}"

    # ---- decision --------------------------------------------------------------------------------------------
    def evaluate(self, candidate: dict[str, Any], replacing: str | None = None) -> PromotionDecision:
        """`replacing`: the paper champion this candidate would replace (it is retired on promotion, so it does
        not count against the capacity). Never raises: an unreadable fact is a failed check (fail closed)."""
        d = PromotionDecision(str(candidate.get("strategy_id")), False, policy_version=self.policy.version)
        try:
            self._evaluate(d, candidate, replacing)
        except Exception as exc:  # noqa: BLE001 - malformed ledger/config data blocks this candidate only
            d.checks.append(Check("gate_error", False, f"{type(exc).__name__}: {str(exc)[:300]}"))
        d.eligible = bool(d.checks) and all(c.passed for c in d.checks)
        return d

    def _evaluate(self, d: PromotionDecision, candidate: dict[str, Any], replacing: str | None) -> None:
        sid = candidate["strategy_id"]
        val_digest = config_digest(self.config_dir / "validation.yaml")
        d.validation_config_digest = val_digest
        add = d.checks.append
        metrics = candidate.get("metrics") or {}
        with self.sf() as s:
            strat = s.get(StrategyRow, sid)
            state = strat.state if strat is not None else None
            add(Check("registry_state_validated", state == State.VALIDATED.value, f"state={state}"))

            add(Check("critic_approved",
                      candidate.get("verdict") == "APPROVED_FOR_PAPER" and not candidate.get("failed_hard"),
                      f"verdict={candidate.get('verdict')}, failed_hard={candidate.get('failed_hard')}"))
            cfg = metrics.get("config_hash")
            verdict = self._latest(s, sid, ("critic_verdict", "monitor_verdict"))
            if verdict is None:
                add(Check("verdict_recorded", False, "no critic_verdict in the experiment ledger"))
                add(Check("verdict_fresh", False, "no verdict"))
                add(Check("thresholds_unchanged", False, "no verdict"))
            else:
                payload = json.loads(verdict.payload)
                dec = payload.get("decision") or {}
                # the LATEST verdict of the strategy (Critic or scheduled re-validation) must approve this exact config
                ledger_ok = (dec.get("verdict") == "APPROVED_FOR_PAPER" and dec.get("failed_hard") == []
                             and cfg is not None and verdict.config_hash == cfg)
                add(Check("verdict_recorded", ledger_ok,
                          f"latest {verdict.kind} #{verdict.seq} for config {verdict.config_hash[:12]}: "
                          f"verdict={dec.get('verdict')}, failed_hard={dec.get('failed_hard')}"))
                age = _ledger_now() - _aware(datetime.fromisoformat(verdict.ts))
                add(Check("verdict_fresh",
                          -CLOCK_SKEW <= age <= timedelta(days=self.policy.max_verdict_age_days),
                          f"verdict age {age} (max {self.policy.max_verdict_age_days} d)"))
                recorded = payload.get("validation_config_digest")
                add(Check("thresholds_unchanged", recorded == val_digest,
                          f"verdict judged under {str(recorded)[:12]}, current thresholds {val_digest[:12]}"
                          + ("; needs a re-validation by the strategy monitor" if recorded != val_digest else "")))

            review = self._latest(s, sid, ("ai_critic_review",))
            veto = bool((json.loads(review.payload).get("review") or {}).get("veto")) if review else False
            add(Check("no_critic_veto", candidate.get("status") != "CRITIC_VETO" and not veto,
                      f"candidate status={candidate.get('status')}, ai critic veto={veto}"))

            latest_ver = s.scalar(select(StrategyVersionRow).where(StrategyVersionRow.strategy_id == sid)
                                  .order_by(StrategyVersionRow.id.desc()).limit(1))
            add(Check("frozen_config_is_latest_version",
                      latest_ver is not None and cfg is not None and latest_ver.config_hash == cfg,
                      f"candidate {str(cfg)[:12]}, latest version "
                      f"{latest_ver.config_hash[:12] if latest_ver else None}"))
            add(Check("frozen_params_present", isinstance(metrics.get("params"), dict),
                      "spec + params are frozen at enrolment"))

            n_paper = s.scalar(select(func.count()).select_from(StrategyRow)
                               .where(StrategyRow.state == State.PAPER_TRADING.value)) or 0
            if replacing is not None:
                old = s.get(StrategyRow, replacing)
                n_paper -= int(old is not None and old.state == State.PAPER_TRADING.value)
            add(Check("paper_capacity", n_paper < self.policy.max_paper_strategies,
                      f"{n_paper} in PAPER_TRADING (max {self.policy.max_paper_strategies})"))

        if self.policy.require_kill_switch_normal:
            try:
                mode = self.kill_switch_mode() if self.kill_switch_mode else None
            except Exception as exc:  # noqa: BLE001 - unreadable switch -> fail closed
                mode = f"unreadable: {type(exc).__name__}"
            add(Check("kill_switch_normal", mode == "NORMAL", f"paper kill switch {mode}"))

        ok, detail = self._live_impossible()
        add(Check("live_trading_impossible", ok, detail))

    def record(self, decision: PromotionDecision, config_hash: str, dataset_id: str = "n/a") -> None:
        """Append the decision (eligible or not) to the tamper-evident experiment ledger."""
        self.reg.record_experiment(decision.strategy_id, config_hash or "unknown", dataset_id, "validation",
                                   DECISION_KIND, decision.as_dict())


def promotion_decisions(sf: sessionmaker[Session], strategy_id: str | None = None) -> list[dict]:
    with sf() as s:
        q = select(ExperimentRow).where(ExperimentRow.kind == DECISION_KIND)
        if strategy_id:
            q = q.where(ExperimentRow.strategy_id == strategy_id)
        rows = list(s.scalars(q.order_by(ExperimentRow.seq)))
    return [{"seq": r.seq, "ts": r.ts, **json.loads(r.payload)}
            for r in rows]
