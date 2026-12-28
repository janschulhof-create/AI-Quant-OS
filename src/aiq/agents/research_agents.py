"""Runtime research agents of the AI engine. Each agent is ONE structured LLM call through LLMGateway (budgets,
model choice by task complexity, usage accounting) with a strict output schema. Agents never execute code, never
trade, never read the holdout and cannot change thresholds. Their outputs are data that deterministic code checks.

Agents: research_orchestrator, alpha_discovery (alpha_discovery.py), quant_research, strategy_developer,
optimization, critic.
"""
from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from .llm import LLMGateway
from .untrusted import UntrustedContent


class DirectionKind(StrEnum):
    new_edge_source = "new_edge_source"
    failure_repair = "failure_repair"
    new_feature = "new_feature"
    new_exit = "new_exit"
    new_sizing = "new_sizing"
    new_family = "new_family"
    grammar_extension = "grammar_extension"


class Direction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=5, max_length=200)
    kind: DirectionKind
    rationale: str = Field(min_length=20, max_length=1500)
    search_queries: list[str] = Field(min_length=1, max_length=3)
    builds_on_memory_keys: list[str] = Field(default_factory=list, max_length=10)
    why_not_a_repeat: str = Field(min_length=10, max_length=800)


class ResearchDirections(BaseModel):
    model_config = ConfigDict(extra="forbid")
    directions: list[Direction] = Field(max_length=3)
    idle_reason: str = Field(default="", max_length=1000)


ORCHESTRATOR = """You are the Research Orchestrator of an autonomous quantitative research system for long-only,
unleveraged BTCUSDT/ETHUSDT spot strategies on 1h/4h/1d OHLCV bars. You receive the research memory (tested
hypotheses, failures and their causes, family weaknesses, regime findings, open opportunities) and the current
failure analysis. Choose at most 3 research directions for this run that are genuinely NEW relative to memory and
most likely to address the dominant failure causes. Each direction needs 1-3 short literature search queries
(plain keywords, no boolean syntax). Do not propose anything memory marks REFUTED or CLOSED unless you state the new
evidence that justifies it. If no direction is justified, return no directions and explain why in idle_reason:
running meaningless experiments is worse than idling. Untested combinations of the existing grammar components are
explored automatically by the deterministic generator, so prefer directions that need new features, indicators or
mechanisms (kinds new_feature, new_family, new_exit, new_sizing) which are implemented as sandboxed code.
Never claim profitability."""


class ParamDef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,30}$")
    values: list[float] = Field(min_length=1, max_length=6)


class Approach(StrEnum):
    grammar = "grammar"   # already expressible in the closed grammar -> deterministic engine
    code = "code"         # needs new features / logic -> sandboxed code
    reject = "reject"


class FeatureDef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=60)
    definition: str = Field(max_length=600)


class StrategyDesign(BaseModel):
    # Descriptive fields: the description asks for the wanted length, the enforced limit is generous. The API does not
    # enforce lengths, so a tight limit throws away a whole billed reply. Rules, parameters and code stay strict.
    model_config = ConfigDict(extra="forbid")
    approach: Approach
    reject_reason: str = Field(default="", max_length=4000, description="at most 800 characters")
    symbol: str = Field(pattern=r"^(BTCUSDT|ETHUSDT)$")
    timeframe: str = Field(pattern=r"^(1h|4h|1d)$")
    features: list[FeatureDef] = Field(default_factory=list, max_length=6)
    entry_logic: str = Field(max_length=1200)
    exit_logic: str = Field(max_length=1200)
    sizing_logic: str = Field(max_length=600)
    parameters: list[ParamDef] = Field(default_factory=list, max_length=4)
    failure_modes: list[str] = Field(default_factory=list, max_length=40, description="at most 10 items")
    expected_time_in_market: str = Field(max_length=3000, description="one short sentence")
    novelty_vs_memory: str = Field(max_length=4000, description="at most 800 characters")


QUANT = """You are the Quantitative Research agent. Turn ONE hypothesis into a precise, testable strategy design for
a long-only, unleveraged spot strategy using only OHLCV bars of one symbol and timeframe. Exposure is a number in
[0, 1] decided at bar close and filled at the next open, so every feature must be causal (only past and current
bars). Define features exactly (formulas in words), entry/exit/sizing logic, at most 4 parameters with at most 6
values each (at most 16 combinations in total), and the failure modes you expect. Prefer slow, low-turnover logic:
costs of 10 bps per side plus slippage apply and are stress-tested at 2x. Use approach=reject when the hypothesis
is not testable with OHLCV or repeats something memory already refuted."""


class StrategyCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=50, max_length=20000)
    causality_argument: str = Field(min_length=20, max_length=8000, description="at most 1500 characters")
    notes: str = Field(default="", max_length=5000, description="at most 1000 characters")


SANDBOX_CONTRACT = """Code contract (enforced by a static checker and an isolated sandbox without network or files):
- Only `import numpy as np`, `import pandas as pd`, `import math`. No other imports, no from-imports.
- Define `PARAMS = {"name": [v1, v2, ...], ...}` as a literal dict of numeric lists (<= 8 values each, <= 16
  combinations in total) and `def signal(df, **params)` returning a pandas Series (or array) aligned to df.index with
  target exposure in [0, 1] (values are clipped; NaN becomes 0).
- `df` has columns open, high, low, close, volume and a UTC DatetimeIndex. Values at bar t may only use bars <= t:
  NEVER use shift with negative periods, centered rolling windows, future-looking resampling, bfill, or any
  statistic of the whole series (e.g. df["close"].mean() over all rows, rank over the full sample). The system
  re-runs signal on truncated prefixes and rejects the code if any past value changes.
- Not allowed: names starting with an underscore or dunder, eval/exec/open/getattr/print and similar, classes,
  try/except, with, raise, global, file or network I/O (read_*/to_* except to_numpy/to_list/to_dict/to_frame),
  DataFrame.eval/query, numpy load/save.
- Keep it deterministic and vectorised; it must finish in seconds on ~50k rows."""

DEVELOPER = """You are the Strategy Development agent. Implement the given strategy design as Python code that follows
the sandbox contract exactly. Return only the code in `code` (no markdown fences), plus an argument for why every
value is causal. If a previous attempt failed, fix the reported problem."""


class OptimizationProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep_original_grid: bool
    parameters: list[ParamDef] = Field(default_factory=list, max_length=4)
    rationale: str = Field(max_length=1200)


OPTIMIZER = """You are the Optimization agent. You see development-split results ONLY (never validation or holdout)
of a parameter grid for one strategy. Propose at most one refined grid (same parameter names, at most 16
combinations) that targets a broad, stable plateau rather than the single best point, or keep the original grid.
Every configuration you add counts as an additional trial in the multiple-testing correction, so only refine when
the development results clearly justify it."""


class Risk(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"


class CriticReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    concerns: list[str] = Field(default_factory=list, max_length=8)
    data_snooping_risk: Risk
    implementation_matches_hypothesis: bool
    veto: bool
    veto_reason: str = Field(default="", max_length=1000)
    follow_up_ideas: list[str] = Field(default_factory=list, max_length=4)
    lessons_for_memory: list[str] = Field(default_factory=list, max_length=4)


CRITIC = """You are the Independent Critic. You review an AI-generated strategy after the deterministic validation
pipeline has judged it. You cannot approve anything and cannot override failed gates; you can only add a veto
(e.g. the code does not implement the hypothesis, hidden look-ahead, an unrealistic assumption, results that look
like data snooping). Be specific and skeptical. Also extract short lessons for the research memory and at most 4
follow-up ideas that are genuinely different from what was tested."""


class ResearchAgents:
    """Thin wrappers: one structured call each, with the agent's configured model tier."""

    def __init__(self, llm: LLMGateway):
        self.llm = llm

    def orchestrate(self, memory_context: str, analysis: str) -> ResearchDirections:
        return self.llm.run_agent("research_orchestrator", instructions=ORCHESTRATOR, schema=ResearchDirections,
                                  task=f"<research_memory>\n{memory_context}\n</research_memory>\n"
                                       f"<failure_analysis>\n{analysis}\n</failure_analysis>\n"
                                       "Choose this run's research directions.")

    def design(self, hypothesis: dict, memory_context: str) -> StrategyDesign:
        return self.llm.run_agent("quant_research", instructions=QUANT, schema=StrategyDesign,
                                  task=f"<hypothesis>\n{hypothesis}\n</hypothesis>\n<research_memory>\n"
                                       f"{memory_context}\n</research_memory>\nProduce the strategy design.")

    def develop(self, design: dict, previous_code: str = "", error: str = "", escalate: bool = False) -> StrategyCode:
        fix = (f"\n<previous_attempt>\n{previous_code}\n</previous_attempt>\n<error>\n{error}\n</error>"
               if error else "")
        return self.llm.run_agent("strategy_developer", escalate=escalate, instructions=f"{DEVELOPER}\n\n{SANDBOX_CONTRACT}",
                                  schema=StrategyCode, use_cache=not error,
                                  task=f"<design>\n{design}\n</design>{fix}\nWrite the strategy code.")

    def optimize(self, params: dict, dev_table: str) -> OptimizationProposal:
        return self.llm.run_agent("optimization", instructions=OPTIMIZER, schema=OptimizationProposal,
                                  task=f"<current_grid>\n{params}\n</current_grid>\n<development_results>\n"
                                       f"{dev_table}\n</development_results>\nPropose the grid.")

    def critique(self, hypothesis: dict, code: str, verdict: dict,
                 untrusted: list[UntrustedContent] | None = None) -> CriticReview:
        return self.llm.run_agent("critic", instructions=CRITIC, schema=CriticReview, untrusted=untrusted,
                                  task=f"<hypothesis>\n{hypothesis}\n</hypothesis>\n<code>\n{code}\n</code>\n"
                                       f"<validation_result>\n{verdict}\n</validation_result>\nReview it.")
