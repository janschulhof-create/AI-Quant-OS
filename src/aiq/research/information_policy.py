"""Information isolation (owner instruction 2026-12-14, item 4): which information may reach which purpose.

Five classes are kept apart:
  development / validation  historical research data (splits in config/research.yaml)
  holdout                   sealed; opened only by the ledgered Critic path (`ResearchSplits`)
  operational_monitoring    anything current (Market Intelligence, live conditions); never historical research input
  prospective_research      information that arrived after a strategy version and its protocol were frozen

Indirect leakage channels and where they are closed:
  literature / research memory / strategy-generation prompts  `screen_literature` before storage and prompting
  Market Intelligence items, conditions, AI reports            `require_purpose` in their accessors
  LLM knowledge of the holdout period                           `lineage`; holdout = supplementary evidence only
  cached LLM outputs                                            cache keys hash the full (screened) prompt
  derived features / model training / optimisation              computed only from `ResearchSplits.history_until`
                                                                (nothing after the validation end), see ml pipeline
Deterministic; no LLM dependency.
"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from ..config import load_yaml

HISTORICAL = "historical"
LLM_ASSISTED = "llm_assisted"
PURPOSES = ("historical_research", "operational_monitoring", "prospective_research")


class InformationPolicyError(PermissionError):
    pass


def _aware(d) -> datetime | None:
    """A timezone-aware datetime, or None when the value is not a valid date (fail closed: unknown = excluded)."""
    try:
        if d is None or d is pd.NaT or (isinstance(d, str) and d.strip() in ("", "None")):
            return None
        if isinstance(d, str):
            d = datetime.fromisoformat(d.strip())
        if isinstance(d, pd.Timestamp):
            if pd.isna(d):
                return None
            d = d.to_pydatetime()
        if not isinstance(d, datetime):          # date, numpy, int, float, NaN ... are not trusted timestamps
            return None
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except (ValueError, TypeError, OverflowError):
        return None


class InformationPolicy:
    def __init__(self, research_cfg: dict, policy_cfg: dict):
        start = research_cfg["splits"]["holdout"]["start"]
        self.holdout_start = pd.Timestamp(start, tz="UTC").to_pydatetime()
        self.validation_start = pd.Timestamp(research_cfg["splits"]["validation"]["start"], tz="UTC").to_pydatetime()
        self.cfg = policy_cfg
        eff = policy_cfg.get("effective_from")
        # LLM-written memory created before this time may derive from unscreened literature (kept, not prompted).
        self.effective_from = _aware(pd.Timestamp(eff).to_pydatetime() if eff else None) or datetime.max.replace(
            tzinfo=UTC)
        hr = policy_cfg.get("historical_research", {})
        self.require_before = bool(hr.get("require_publication_before_holdout", True))
        self.undated_providers = {p.lower() for p in hr.get("providers_without_reliable_dates", [])}
        self.llm_origins = {o.lower() for o in policy_cfg.get("llm_assisted_origins", ["llm", "ai"])}
        self.intel_purposes = set(policy_cfg.get("market_intelligence", {}).get(
            "allowed_purposes", ["operational_monitoring", "prospective_research"]))

    @classmethod
    def load(cls, config_dir: Path) -> InformationPolicy:
        f = config_dir / "information_policy.yaml"           # missing file -> the strict defaults above
        return cls(load_yaml(config_dir / "research.yaml"), load_yaml(f) if f.exists() else {})

    # ---- classes -------------------------------------------------------------------------------------------
    def information_class(self, ts) -> str:
        """Class of information dated `ts` for provenance records: development, validation, or holdout_sealed
        (anything on or after the holdout start, including today's information, as seen from historical research)."""
        t = _aware(ts)
        if t is None:
            return "potentially_contaminated"
        if t >= self.holdout_start:
            return "holdout_sealed"
        return "validation" if t >= self.validation_start else "development"

    @property
    def version(self) -> int:
        return int(self.cfg.get("version", 1))

    # ---- literature ----------------------------------------------------------------------------------------
    def lane(self, name: str) -> dict:
        lanes = self.cfg.get("lanes") or {"historical": {}}
        if name not in lanes:
            raise InformationPolicyError(f"unknown research lane {name!r}")
        return lanes[name]

    def screen_literature(self, items: list[dict], lane: str = "historical") -> tuple[list[dict], list[dict]]:
        """Split literature into (admitted, excluded with reason). Historical lane: excluded items may be kept for
        the record but must not reach research memory, prompts or hypotheses. Prospective lane: contemporary
        literature (any date, repositories) is admitted; its results are prospective-only (never holdout-independent)."""
        if self.lane(lane).get("literature") == "contemporary":
            return list(items), []
        admitted, excluded = [], []
        for it in items:
            provider = str(it.get("provider") or it.get("source") or "").strip().lower()
            if "." in provider:                              # a host name (github.com, www.github.com)
                parts = provider.removeprefix("www.").split(".")
                provider = parts[-2] if len(parts) >= 2 else parts[0]
            pub = _aware(it.get("published_at"))
            reason = None
            if provider in self.undated_providers:
                reason = f"provider {provider} has no content date that bounds its information"
            elif self.require_before and pub is None:
                reason = "unknown publication date"
            elif self.require_before and pub >= self.holdout_start:
                reason = f"published {pub.date()} on or after the sealed holdout start {self.holdout_start.date()}"
            if reason:
                excluded.append({**it, "excluded_reason": reason})
            else:
                admitted.append(it)
        return admitted, excluded

    def information_horizon(self, items: list[dict]) -> str | None:
        """Latest publication date among admitted items (provenance of a research run)."""
        dates = [d for d in (_aware(i.get("published_at")) for i in items) if d is not None]
        return max(dates).isoformat() if dates else None

    # ---- lineage -------------------------------------------------------------------------------------------
    def lineage(self, origin: str | None) -> str:
        return LLM_ASSISTED if str(origin or "").lower() in self.llm_origins else HISTORICAL

    def direct_llm_exposure(self, origin: str | None) -> bool:
        """True when an LLM proposed or wrote the candidate. False does NOT mean the holdout is an unbiased test:
        the platform itself was designed with LLM assistance in 2026 (indirect exposure)."""
        return self.lineage(origin) == LLM_ASSISTED

    # ---- purposes ------------------------------------------------------------------------------------------
    def require_intel_purpose(self, purpose: str) -> None:
        if purpose not in self.intel_purposes:
            raise InformationPolicyError(
                f"Market Intelligence may serve only {sorted(self.intel_purposes)}, not {purpose!r}: it is "
                "holdout-period information and must not reach historical strategy development")

    # ---- prospective windows -------------------------------------------------------------------------------
    @staticmethod
    def prospective_start(frozen_at, bar_opens: pd.DatetimeIndex) -> pd.Timestamp | None:
        """First bar that opens strictly after the freeze time; None if none has opened yet. Observations before
        it (including any retrospectively collected history) are never prospective evidence."""
        t = pd.Timestamp(_aware(frozen_at))
        later = bar_opens[bar_opens > t]
        return later[0] if len(later) else None
