"""Model-provider interface and LLM gateway.

Every LLM call made by a runtime agent goes through LLMGateway, which enforces:
hard daily/monthly USD caps (checked against worst-case cost BEFORE sending), per-agent daily token budgets,
request caching, bounded retries, model fallback, structured-output validation, usage accounting and latency.
The deterministic trading plane never imports this module.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import DateTime, Float, Integer, String, Text, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, utcnow
from .untrusted import UNTRUSTED_POLICY, UntrustedContent

log = logging.getLogger("aiq.llm")
T = TypeVar("T", bound=BaseModel)


# ------------------------------------------------------------------ errors
class LLMError(RuntimeError):
    pass


class TransientProviderError(LLMError):
    """Retryable: rate limits, overload, timeouts, connection errors."""


class FatalProviderError(LLMError):
    """Not retryable on this model: auth, bad request, refusal."""


class BudgetExceeded(LLMError):
    pass


class LLMUnavailable(LLMError):
    """All models failed. Callers must degrade safely (research pauses; trading is unaffected)."""


class LLMDisabled(LLMError):
    pass


# ------------------------------------------------------------------ persistence
class UsageRow(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    agent: Mapped[str] = mapped_column(String(64), index=True)
    model: Mapped[str] = mapped_column(String(64))
    # status: ok | cached | transient_error | fatal_error | budget_refused
    status: Mapped[str] = mapped_column(String(32))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    request_hash: Mapped[str] = mapped_column(String(64))
    detail: Mapped[str] = mapped_column(Text, default="")


class CacheRow(Base):
    __tablename__ = "llm_cache"
    request_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    model: Mapped[str] = mapped_column(String(64))
    response_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ------------------------------------------------------------------ provider interface
@dataclass
class ProviderResponse:
    parsed: BaseModel
    input_tokens: int
    output_tokens: int
    model: str


class Provider(Protocol):
    def complete(self, *, model: str, system: str, user: str, schema: type[T], max_tokens: int,
                 effort: str) -> ProviderResponse: ...


class AnthropicProvider:
    """Claude via the official Anthropic SDK, structured output through `messages.parse`."""

    def __init__(self, timeout_seconds: float = 120.0, client=None):
        if client is None:
            import anthropic  # imported lazily: research/trading code must not need it
            client = anthropic.Anthropic(max_retries=0, timeout=timeout_seconds)  # gateway owns retries
        self.client = client

    def complete(self, *, model, system, user, schema, max_tokens, effort):
        import anthropic
        try:
            resp = self.client.messages.parse(
                model=model, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": user}],
                output_format=schema, output_config={"effort": effort},
            )
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.APITimeoutError,
                anthropic.InternalServerError) as exc:
            raise TransientProviderError(f"{type(exc).__name__}: {exc}") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code in (408, 409, 429) or exc.status_code >= 500:
                raise TransientProviderError(f"HTTP {exc.status_code}") from exc
            raise FatalProviderError(f"HTTP {exc.status_code}: {exc.message}") from exc
        usage = resp.usage
        if resp.stop_reason == "refusal":
            raise FatalProviderError(f"refusal: {getattr(resp.stop_details, 'category', None)}")
        if resp.stop_reason == "max_tokens" or resp.parsed_output is None:
            raise FatalProviderError(f"no valid structured output (stop_reason={resp.stop_reason})")
        return ProviderResponse(resp.parsed_output, usage.input_tokens, usage.output_tokens, resp.model)


# ------------------------------------------------------------------ gateway
class LLMPolicy(BaseModel):
    version: int
    enabled: bool = False
    budgets: dict
    tiers: dict[str, list[str]]
    pricing_usd_per_mtok: dict[str, dict[str, float]]
    retries_per_model: int = 2
    cache_ttl_seconds: int = 86400
    request_timeout_seconds: int = 120
    max_untrusted_chars: int = 60000


def estimate_tokens(text: str) -> int:
    return len(text) // 3 + 1  # conservative (real tokenizer averages ~3.5-4 chars per token)


class LLMGateway:
    def __init__(self, policy: LLMPolicy, provider: Provider, sf: sessionmaker[Session], *,
                 runtime_enabled: bool, clock=lambda: datetime.now(UTC), sleep=time.sleep):
        self.p, self.provider, self.sf = policy, provider, sf
        self.enabled = policy.enabled and runtime_enabled
        self.clock, self.sleep = clock, sleep

    # ---- accounting
    def cost(self, model: str, inp: int, out: int) -> float:
        pr = self.p.pricing_usd_per_mtok.get(model)
        if pr is None:
            raise FatalProviderError(f"no pricing configured for {model} (fail closed)")
        return inp / 1e6 * pr["input"] + out / 1e6 * pr["output"]

    def spent_usd(self, since: datetime) -> float:
        with self.sf() as s:
            return float(s.scalar(select(func.coalesce(func.sum(UsageRow.cost_usd), 0.0))
                                  .where(UsageRow.ts >= since)) or 0.0)

    def agent_tokens(self, agent: str, since: datetime) -> int:
        with self.sf() as s:
            return int(s.scalar(select(func.coalesce(func.sum(UsageRow.input_tokens + UsageRow.output_tokens), 0))
                                .where(UsageRow.ts >= since, UsageRow.agent == agent)) or 0)

    def _record(self, **kw) -> None:
        with self.sf.begin() as s:
            s.add(UsageRow(ts=self.clock(), **kw))

    def _check_budget(self, agent: str, model: str, est_in: int, max_out: int) -> None:
        now = self.clock()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month = day.replace(day=1)
        worst = self.cost(model, est_in, max_out)
        b = self.p.budgets
        d, m = self.spent_usd(day), self.spent_usd(month)
        if d + worst > b["daily_usd"]:
            raise BudgetExceeded(f"daily cap {b['daily_usd']} USD: spent {d:.4f}, request worst case {worst:.4f}")
        if m + worst > b["monthly_usd"]:
            raise BudgetExceeded(f"monthly cap {b['monthly_usd']} USD: spent {m:.4f}, request worst case {worst:.4f}")
        per_agent = b.get("per_agent_daily_tokens", {})
        cap = per_agent.get(agent, per_agent.get("default", 0))
        used = self.agent_tokens(agent, day)
        if used + est_in + max_out > cap:
            raise BudgetExceeded(f"agent {agent} daily token budget {cap}: used {used}")

    # ---- main entry
    def run(self, *, agent: str, tier: str, instructions: str, task: str, schema: type[T],
            untrusted: list[UntrustedContent] | None = None, max_tokens: int = 8000,
            effort: str = "medium", use_cache: bool = True) -> T:
        if not self.enabled:
            raise LLMDisabled("LLM use is disabled (config/agents/llm.yaml enabled=false or AIQ_LLM_ENABLED unset)")
        system = f"{instructions}\n\n{UNTRUSTED_POLICY}"
        blocks = [u.render(self.p.max_untrusted_chars) for u in (untrusted or [])]
        user = "\n\n".join([*blocks, f"<task>\n{task}\n</task>"])
        schema_json = json.dumps(schema.model_json_schema(), sort_keys=True)
        models = self.p.tiers.get(tier)
        if not models:
            raise FatalProviderError(f"unknown tier {tier!r}")
        errors = []
        for model in models:
            h = hashlib.sha256("\x1f".join([model, system, user, schema_json, str(max_tokens), effort]).encode()).hexdigest()
            if use_cache and (hit := self._cache_get(h, schema)) is not None:
                self._record(agent=agent, model=model, status="cached", request_hash=h)
                return hit
            est_in = estimate_tokens(system + user + schema_json)
            try:
                self._check_budget(agent, model, est_in, max_tokens)
            except BudgetExceeded as exc:
                self._record(agent=agent, model=model, status="budget_refused", request_hash=h, detail=str(exc))
                raise
            for attempt in range(self.p.retries_per_model + 1):
                t0 = time.monotonic()
                try:
                    resp = self.provider.complete(model=model, system=system, user=user, schema=schema,
                                                  max_tokens=max_tokens, effort=effort)
                    parsed = schema.model_validate(resp.parsed.model_dump())  # re-validate independently
                except TransientProviderError as exc:
                    self._record(agent=agent, model=model, status="transient_error", request_hash=h,
                                 latency_ms=int((time.monotonic() - t0) * 1000), detail=str(exc)[:500])
                    errors.append(f"{model}: {exc}")
                    if attempt < self.p.retries_per_model:
                        self.sleep(min(2 ** attempt, 30))
                    continue
                except (FatalProviderError, ValidationError) as exc:
                    self._record(agent=agent, model=model, status="fatal_error", request_hash=h,
                                 latency_ms=int((time.monotonic() - t0) * 1000), detail=str(exc)[:500])
                    errors.append(f"{model}: {exc}")
                    break  # try the next model
                latency = int((time.monotonic() - t0) * 1000)
                self._record(agent=agent, model=resp.model, status="ok", request_hash=h, latency_ms=latency,
                             input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                             cost_usd=self.cost(model, resp.input_tokens, resp.output_tokens))
                if use_cache:
                    self._cache_put(h, model, parsed)
                return parsed
        raise LLMUnavailable("; ".join(errors) or "no model available")

    def _cache_get(self, h: str, schema: type[T]) -> T | None:
        with self.sf() as s:
            row = s.get(CacheRow, h)
            if row is None:
                return None
            created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
            if created < self.clock() - timedelta(seconds=self.p.cache_ttl_seconds):
                return None
            try:
                return schema.model_validate_json(row.response_json)
            except ValidationError:
                return None

    def _cache_put(self, h: str, model: str, parsed: BaseModel) -> None:
        with self.sf.begin() as s:
            s.merge(CacheRow(request_hash=h, model=model, response_json=parsed.model_dump_json(), created_at=self.clock()))

    def usage_summary(self) -> dict:
        now = self.clock()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return {"today_usd": self.spent_usd(day), "month_usd": self.spent_usd(day.replace(day=1)),
                "daily_cap_usd": self.p.budgets["daily_usd"], "monthly_cap_usd": self.p.budgets["monthly_usd"]}
