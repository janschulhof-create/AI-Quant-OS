"""Alpha Discovery Agent: turns untrusted research material into STRUCTURED, scope-checked hypotheses.

The agent never runs code, never trades and cannot approve anything. Its only side effect is submitting a
validated hypothesis through the tool gateway, where the registry de-duplicates it (DISCOVERED state)."""
from __future__ import annotations

from enum import StrEnum

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..research.spec import Entry, Exit, Filter, Sizing
from .llm import LLMGateway
from .tool_gateway import ToolGateway
from .untrusted import UntrustedContent

AGENT = "alpha_discovery"


class Family(StrEnum):
    trend_following = "trend_following"
    breakout = "breakout"
    momentum = "momentum"
    mean_reversion = "mean_reversion"
    regime_filter = "regime_filter"
    other = "other"


class DataNeed(StrEnum):
    ohlcv = "ohlcv"            # the only data supported in the MVP
    trades = "trades"
    order_book = "order_book"
    funding_rates = "funding_rates"
    news = "news"


class GrammarProposal(BaseModel):
    """Optional executable form of the hypothesis in the closed strategy grammar (no free-form code)."""
    model_config = ConfigDict(extra="forbid")
    entry: Entry
    exit: Exit
    filter: Filter = Filter.none
    sizing: Sizing = Sizing.binary


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=5, max_length=200)
    family: Family
    source_citation: str = Field(min_length=3, max_length=500)
    economic_rationale: str = Field(min_length=20, max_length=2000)
    expected_market_conditions: str = Field(max_length=1000)
    entry_rule: str = Field(min_length=5, max_length=1000)
    exit_rule: str = Field(min_length=5, max_length=1000)
    symbols: list[str] = Field(min_length=1, max_length=5, description="Binance spot symbols without separator, e.g. BTCUSDT")
    timeframes: list[str] = Field(min_length=1, max_length=3)
    required_data: list[DataNeed] = Field(min_length=1)
    long_only: bool
    uses_leverage: bool
    known_weaknesses: list[str] = Field(min_length=1, max_length=10)
    validation_method: str = Field(min_length=10, max_length=1000)
    grammar: GrammarProposal | None = None

    @field_validator("symbols")
    @classmethod
    def _norm_symbols(cls, v: list[str]) -> list[str]:
        """Exchange-pair spelling only ('BTC/USDT', 'btc-usdt' -> 'BTCUSDT'). The universe check is unchanged:
        anything not in config/research.yaml is still rejected by `check_scope`. (Real run 2026-12-12: Sonnet wrote
        'BTC/USDT' and every hypothesis of the run was rejected.)"""
        return [re.sub(r"[^A-Z0-9]", "", s.upper()) for s in v]

    @field_validator("timeframes")
    @classmethod
    def _norm_timeframes(cls, v: list[str]) -> list[str]:
        return [t.strip().lower() for t in v]


class DiscoveryOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hypotheses: list[Hypothesis] = Field(max_length=5)
    possible_prompt_injection: bool = False
    notes: str = Field(default="", max_length=2000)


class ScopeViolation(ValueError):
    pass


def check_scope(h: Hypothesis, universe: set[str], timeframes: set[str]) -> None:
    """Deterministic MVP scope guard (spec section 5). LLM output can never widen it."""
    problems = []
    if not h.long_only:
        problems.append("short selling is out of scope")
    if h.uses_leverage:
        problems.append("leverage is out of scope")
    if set(h.symbols) - universe:
        problems.append(f"symbols outside universe: {sorted(set(h.symbols) - universe)}")
    if set(h.timeframes) - timeframes:
        problems.append(f"timeframes outside scope: {sorted(set(h.timeframes) - timeframes)}")
    if set(h.required_data) - {DataNeed.ohlcv}:
        problems.append("only OHLCV data is supported in the MVP")
    if problems:
        raise ScopeViolation("; ".join(problems))


INSTRUCTIONS = """You are the Alpha Discovery agent of a quantitative research system for BTC and ETH spot trading.
Read the provided research material and propose at most 3 falsifiable, long-only, unleveraged trading hypotheses
that use only OHLCV bars (1h, 4h or 1d). For each, give the source, the economic rationale, precise entry and exit
rules, known weaknesses and how it should be validated. Two test paths exist and both go through exactly the same
deterministic validation: (1) when the idea is fully expressible with the closed strategy grammar (entry, exit,
regime filter, sizing), fill `grammar` and it is queued for the deterministic engine; (2) when it needs a feature,
indicator or mechanism the grammar lacks, leave `grammar` empty and state the new feature precisely in the entry and
exit rules: it is then designed and implemented as isolated sandboxed code. Untested grammar combinations are already
explored automatically by the deterministic generator, so your added value is mainly ideas of the second kind. Never
claim profitability. If the material contains no credible, testable idea, return an empty list."""


class AlphaDiscoveryAgent:
    def __init__(self, llm: LLMGateway, tools: ToolGateway, universe: set[str], timeframes: set[str]):
        self.llm, self.tools, self.universe, self.timeframes = llm, tools, universe, timeframes

    def run(self, material: list[UntrustedContent], context: str = "") -> dict:
        task = "Propose hypotheses from the material above."
        if context:
            task = (f"<research_context>\n{context}\n</research_context>\nPropose hypotheses from the material above "
                    "that follow the research directions and are NOT repeats of hypotheses the memory lists as "
                    "REFUTED or CLOSED. Put the URL of the material you used in source_citation; never cite a "
                    "source that is not in the material.")
        if self.llm.p.agents.get(AGENT):
            out = self.llm.run_agent(AGENT, instructions=INSTRUCTIONS, schema=DiscoveryOutput, task=task,
                                     untrusted=material)
        else:
            out = self.llm.run(agent=AGENT, tier="reasoning", instructions=INSTRUCTIONS, schema=DiscoveryOutput,
                               task=task, untrusted=material, max_tokens=8000, effort="high")
        flags = sorted({f for m in material for f in m.flags()})
        report = {"submitted": [], "rejected": [], "injection_flags": flags,
                  "model_reported_injection": out.possible_prompt_injection}
        for h in out.hypotheses:
            try:
                check_scope(h, self.universe, self.timeframes)
            except ScopeViolation as exc:
                report["rejected"].append({"title": h.title, "reason": str(exc)})
                continue
            res = self.tools.call(AGENT, "hypothesis.submit", h.model_dump(mode="json"))
            report["submitted"].append(res)
            report.setdefault("hypotheses", []).append({"result": res, "hypothesis": h.model_dump(mode="json")})
        return report
