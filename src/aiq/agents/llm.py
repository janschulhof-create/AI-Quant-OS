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
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import DateTime, Float, Integer, String, Text, func, inspect, or_, select, text
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, utcnow
from .untrusted import UNTRUSTED_POLICY, UntrustedContent

log = logging.getLogger("aiq.llm")
T = TypeVar("T", bound=BaseModel)
LOWER_EFFORT = {"max": "high", "xhigh": "high", "high": "medium", "medium": "low"}
BUDGET_LOCK_ID = 727_002          # PostgreSQL advisory lock: budget reservations are atomic across processes
_BUDGET_LOCK = threading.Lock()   # ... and across threads of one process


# ------------------------------------------------------------------ errors
class LLMError(RuntimeError):
    pass


class TransientProviderError(LLMError):
    """Retryable: rate limits, overload, timeouts, connection errors. `maybe_billed`: the request may have been
    processed although no answer arrived (timeout, lost connection), so its cost is unknown and must be assumed."""

    def __init__(self, msg: str, maybe_billed: bool = False):
        super().__init__(msg)
        self.maybe_billed = maybe_billed


NEVER_SENT = {"ConnectError", "ConnectTimeout", "PoolTimeout", "ProxyError", "UnsupportedProtocol",
              "LocalProtocolError"}


class FatalProviderError(LLMError):
    """Not retryable on this model: auth, bad request, refusal. `usage` carries billed tokens when the API
    produced output that was unusable (refusal, truncated or invalid structured output)."""

    def __init__(self, msg: str, usage: tuple[int, int, str, str] | None = None):
        super().__init__(msg)
        self.usage = usage  # (input_tokens, output_tokens, model, request_id)


class OutputTruncated(FatalProviderError):
    """The reply hit `max_tokens` (thinking plus answer). The next model is asked with less thinking effort."""


class AuthError(FatalProviderError):
    """Credential missing, invalid or revoked. Pauses all AI research until the credential changes."""


class BillingError(AuthError):
    """The provider account cannot pay for calls (credit balance exhausted, HTTP 402 or the 400 "credit balance is
    too low" reply). Like an auth error it pauses AI research (PAUSED_BILLING) instead of trying every fallback
    model; the free Models API probe cannot see it, so the pause holds for the auth cooldown and is re-tested with
    one real call (real check 2026-12-13)."""


def _is_billing(status_code: int, message: str) -> bool:
    m = (message or "").lower()
    return status_code == 402 or (status_code == 400 and ("credit balance" in m or "billing" in m))


class BudgetExceeded(LLMError):
    pass


class LLMUnavailable(LLMError):
    """All models failed. Callers must degrade safely (research pauses; trading is unaffected)."""


class LLMOutputRejected(LLMUnavailable):
    """Every model answered (and was billed) but no answer was usable (schema violation, refusal, truncation).
    Not an outage: it does not pause AI research. Callers retry like LLMUnavailable."""


class LLMDisabled(LLMError):
    pass


# ------------------------------------------------------------------ persistence
class UsageRow(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    agent: Mapped[str] = mapped_column(String(64), index=True)
    model: Mapped[str] = mapped_column(String(64))
    # status: reserved | ok | cached | transient_error | fatal_error | auth_error | billing_error | unavailable |
    # output_rejected
    #         | released | budget_refused | probe_ok
    status: Mapped[str] = mapped_column(String(32))
    request_id: Mapped[str | None] = mapped_column(String(160), nullable=True)  # "msg_... | req_..." from the API
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    request_hash: Mapped[str] = mapped_column(String(64))
    detail: Mapped[str] = mapped_column(Text, default="")


class LLMRuntimeEventRow(Base):
    """Every change of AI availability (ACTIVE <-> PAUSED_*), with the reason. Append-only evidence."""
    __tablename__ = "llm_runtime_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    status: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text, default="")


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
    request_id: str = ""


class Provider(Protocol):
    def complete(self, *, model: str, system: str, user: str, schema: type[T], max_tokens: int,
                 effort: str) -> ProviderResponse: ...


class AnthropicProvider:
    """Claude via the official Anthropic SDK, structured output through `messages.parse`.

    The credential object is revealed only here, straight into the SDK client; it is never logged or stored."""

    def __init__(self, timeout_seconds: float = 120.0, client=None, credential=None):
        if client is None:
            import anthropic  # imported lazily: research/trading code must not need it
            kw = {}
            if credential is not None and credential.present:
                key = "auth_token" if credential.name == "ANTHROPIC_AUTH_TOKEN" else "api_key"
                kw[key] = credential.reveal()
            client = anthropic.Anthropic(max_retries=0, timeout=timeout_seconds, **kw)  # gateway owns retries
        self.client = client

    def probe(self, model: str) -> str:
        """Free connectivity + authentication check (Models API, no tokens billed). Returns the resolved model id."""
        import anthropic
        try:
            return self.client.models.retrieve(model).id
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.APITimeoutError,
                anthropic.InternalServerError) as exc:
            raise TransientProviderError(f"{type(exc).__name__}") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code in (401, 403):  # an invalid key must keep the state PAUSED_AUTH, not PAUSED_PROVIDER
                raise AuthError(f"HTTP {exc.status_code}: authentication/permission failed") from exc
            raise FatalProviderError(f"HTTP {exc.status_code}") from exc

    def complete(self, *, model, system, user, schema, max_tokens, effort):
        """One billed call with a JSON-schema output format. Parsing is done here, not inside the SDK, so a reply
        that violates a constraint the API does not enforce (e.g. maxLength) still reports its billed usage and
        request id (real run 2026-12-12: the SDK's parse() raised before usage could be read)."""
        import anthropic
        from anthropic.lib._parse._transform import transformed_json_schema
        from pydantic import TypeAdapter
        fmt = {"type": "json_schema", "schema": transformed_json_schema(TypeAdapter(schema))}
        try:
            resp = self.client.messages.create(
                model=model, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": effort, "format": fmt},
            )
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.APITimeoutError,
                anthropic.InternalServerError) as exc:
            # a connection that was never established cannot have been billed; a timeout or a drop may have been
            # (by class name: the SDK's transport package is an implementation detail and has changed before)
            unsent = type(exc.__cause__).__name__ in NEVER_SENT
            raise TransientProviderError(f"{type(exc).__name__}", maybe_billed=isinstance(
                exc, anthropic.APIConnectionError) and not unsent) from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code in (408, 409, 429) or exc.status_code >= 500:
                raise TransientProviderError(f"HTTP {exc.status_code}") from exc
            if exc.status_code in (401, 403):
                raise AuthError(f"HTTP {exc.status_code}: authentication/permission failed") from exc
            if _is_billing(exc.status_code, str(exc.message)):
                raise BillingError(f"HTTP {exc.status_code}: provider account has no usable credit balance") from exc
            raise FatalProviderError(f"HTTP {exc.status_code}: {str(exc.message)[:300]}") from exc
        usage = resp.usage
        rid = f"{getattr(resp, 'id', None) or '-'} | {getattr(resp, '_request_id', None) or '-'}"
        billed = (usage.input_tokens, usage.output_tokens, resp.model, rid)
        if resp.stop_reason == "refusal":
            raise FatalProviderError(f"refusal: {getattr(resp.stop_details, 'category', None)}", billed)
        if resp.stop_reason == "max_tokens":
            raise OutputTruncated("no valid structured output (stop_reason=max_tokens)", billed)
        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", None) == "text")
        try:
            parsed = schema.model_validate_json(text)
        except ValidationError as exc:
            why = "; ".join(f"{'.'.join(map(str, e['loc'])) or '(root)'}: {e['msg']}"
                            for e in exc.errors(include_url=False, include_input=False))
            raise FatalProviderError(f"structured output failed schema validation: {why[:440]}", billed) from exc
        return ProviderResponse(parsed, usage.input_tokens, usage.output_tokens, resp.model, rid)


# ------------------------------------------------------------------ gateway
class LLMPolicy(BaseModel):
    version: int
    enabled: bool = False
    budgets: dict
    tiers: dict[str, list[str]]
    agents: dict[str, dict] = {}          # agent -> {tier, effort, max_tokens}: model choice by task complexity
    min_remaining_usd: float = 0.05       # below this remaining daily/monthly budget, AI research pauses
    reservation_ttl_seconds: int = 1800   # an unsettled reservation (crashed process) stops counting after this
    provider_cooldown_seconds: int = 900  # after the API was unreachable: wait, probe, then resume
    auth_cooldown_seconds: int = 3600
    pricing_usd_per_mtok: dict[str, dict[str, float]]
    retries_per_model: int = 2
    cache_ttl_seconds: int = 86400
    request_timeout_seconds: int = 120
    max_untrusted_chars: int = 60000


def estimate_tokens(text: str) -> int:
    return len(text) // 3 + 1  # conservative (real tokenizer averages ~3.5-4 chars per token)


class LLMGateway:
    def __init__(self, policy: LLMPolicy, provider: Provider, sf: sessionmaker[Session], *,
                 runtime_enabled: bool, clock=lambda: datetime.now(UTC), sleep=time.sleep,
                 credential_source: str = "unspecified"):
        self.p, self.provider, self.sf = policy, provider, sf
        self.enabled = policy.enabled and runtime_enabled
        self.clock, self.sleep = clock, sleep
        self.credential_source = credential_source
        self.reload = None  # optional: () -> (provider, credential_source) | None
        Base.metadata.create_all(sf.kw["bind"], tables=[UsageRow.__table__, CacheRow.__table__,
                                                        LLMRuntimeEventRow.__table__])
        _add_missing_columns(sf.kw["bind"], UsageRow.__table__)

    # ---- model choice by task complexity
    def agent_profile(self, agent: str) -> dict:
        prof = {"tier": "general", "effort": "medium", "max_tokens": 6000, **self.p.agents.get(agent, {})}
        if prof["tier"] not in self.p.tiers:
            raise FatalProviderError(f"agent {agent}: unknown tier {prof['tier']!r}")
        return prof

    # ---- availability: automatic pause and resume
    def _last_event(self) -> LLMRuntimeEventRow | None:
        with self.sf() as s:
            return s.scalar(select(LLMRuntimeEventRow).order_by(LLMRuntimeEventRow.id.desc()).limit(1))

    def _set_status(self, status: str, reason: str) -> None:
        last = self._last_event()
        if last is None or last.status != status or (status != "ACTIVE" and last.reason != reason):
            with self.sf.begin() as s:
                s.add(LLMRuntimeEventRow(ts=self.clock(), status=status, reason=reason[:1000]))
            (log.info if status == "ACTIVE" else log.warning)("AI research %s: %s", status, reason)

    def _credential_tag(self) -> str:
        """Non-secret marker (source + sha256 fingerprint prefix) of the credential an auth failure was seen with."""
        return f"[credential {self.credential_source}] "

    def _recent_failure(self) -> tuple[str, datetime, str] | None:
        """Most recent provider-level failure that has not been followed by a success."""
        with self.sf() as s:
            row = s.scalar(select(UsageRow).where(UsageRow.status.in_(["ok", "auth_error", "billing_error", "unavailable",
                                                                    "probe_ok"]))
                           .order_by(UsageRow.id.desc()).limit(1))
        if row is None or row.status in ("ok", "probe_ok"):
            return None
        ts = row.ts if row.ts.tzinfo else row.ts.replace(tzinfo=UTC)
        return row.status, ts, row.detail or ""

    def availability(self, probe: bool = True) -> dict:
        """Decide whether paid AI research may run now. Every state change is recorded in llm_runtime_events.
        Deterministic research never calls this and is never blocked by it."""
        now = self.clock()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        b = self.p.budgets
        spent_d, spent_m = self.spent_usd(day), self.spent_usd(day.replace(day=1))
        status, reason = "ACTIVE", "API reachable, credential present, budget available"
        if not self.enabled and self.credential_source == "missing" and self.reload is not None:
            got = self.reload()  # a key provided while the process runs is picked up without a restart
            if got is not None:
                self.provider, self.credential_source = got
                self.enabled = self.p.enabled
        if not self.p.enabled:
            status, reason = "PAUSED_DISABLED", "config/agents/llm.yaml enabled=false"
        elif not self.enabled and self.credential_source == "missing":
            status, reason = "PAUSED_NO_CREDENTIAL", ("no Anthropic credential (ANTHROPIC_API_KEY, AIQ_ANTHROPIC_API_KEY, *_FILE "
                                                      "or .env); resumes automatically once one is provided")
        elif not self.enabled:
            status, reason = "PAUSED_DISABLED", "kill switch AIQ_LLM_ENABLED=false"
        elif b["daily_usd"] - spent_d < self.p.min_remaining_usd:
            status, reason = "PAUSED_BUDGET", f"daily cap reached: {spent_d:.4f}/{b['daily_usd']} USD; resumes next UTC day"
        elif b["monthly_usd"] - spent_m < self.p.min_remaining_usd:
            status, reason = "PAUSED_BUDGET", (f"monthly cap reached: {spent_m:.4f}/{b['monthly_usd']} USD; "
                                               "resumes next UTC month")
        elif (fail := self._recent_failure()) is not None:
            kind, ts, detail = fail
            wait = self.p.auth_cooldown_seconds if kind in ("auth_error", "billing_error") \
                else self.p.provider_cooldown_seconds
            # an auth failure only pauses the credential it was seen with: a replaced key is probed at once
            replaced_key = kind == "auth_error" and not detail.startswith(self._credential_tag())
            if not replaced_key and now < ts + timedelta(seconds=wait):
                status = {"auth_error": "PAUSED_AUTH", "billing_error": "PAUSED_BILLING"}.get(kind, "PAUSED_PROVIDER")
                reason = f"last API failure ({kind}) at {ts.isoformat()}; next probe after {wait}s cooldown"
            elif probe and hasattr(self.provider, "probe"):
                model = self.p.tiers["cheap"][0] if "cheap" in self.p.tiers else next(iter(self.p.tiers.values()))[0]
                try:
                    self.provider.probe(model)
                    self._record(agent="runtime", model=model, status="probe_ok", request_hash="probe")
                except AuthError as exc:
                    self._record(agent="runtime", model=model, status="auth_error", request_hash="probe",
                                 detail=self._credential_tag() + str(exc))
                    status, reason = "PAUSED_AUTH", f"probe failed: {exc}"
                except (TransientProviderError, FatalProviderError) as exc:
                    self._record(agent="runtime", model=model, status="unavailable", request_hash="probe",
                                 detail=str(exc))
                    status, reason = "PAUSED_PROVIDER", f"probe failed: {exc}"
        self._set_status(status, reason)
        return {"status": status, "available": status == "ACTIVE", "reason": reason,
                "spent_today_usd": round(spent_d, 6), "spent_month_usd": round(spent_m, 6),
                "daily_cap_usd": b["daily_usd"], "monthly_cap_usd": b["monthly_usd"],
                "credential_source": self.credential_source}

    # ---- accounting
    def cost(self, model: str, inp: int, out: int) -> float:
        pr = self.p.pricing_usd_per_mtok.get(model)
        if pr is None:
            raise FatalProviderError(f"no pricing configured for {model} (fail closed)")
        return inp / 1e6 * pr["input"] + out / 1e6 * pr["output"]

    def _counted(self):
        """Settled rows always count; open reservations count until they expire (crashed process)."""
        fresh = self.clock() - timedelta(seconds=self.p.reservation_ttl_seconds)
        return or_(UsageRow.status != "reserved", UsageRow.ts >= fresh)

    def spent_usd(self, since: datetime, s: Session | None = None) -> float:
        q = select(func.coalesce(func.sum(UsageRow.cost_usd), 0.0)).where(UsageRow.ts >= since, self._counted())
        if s is not None:
            return float(s.scalar(q) or 0.0)
        with self.sf() as ss:
            return float(ss.scalar(q) or 0.0)

    def agent_tokens(self, agent: str, since: datetime, s: Session | None = None) -> int:
        q = select(func.coalesce(func.sum(UsageRow.input_tokens + UsageRow.output_tokens), 0)).where(
            UsageRow.ts >= since, UsageRow.agent == agent, self._counted())
        if s is not None:
            return int(s.scalar(q) or 0)
        with self.sf() as ss:
            return int(ss.scalar(q) or 0)

    def _record(self, **kw) -> None:
        with self.sf.begin() as s:
            s.add(UsageRow(ts=self.clock(), **kw))

    def _reserve(self, agent: str, model: str, est_in: int, max_out: int, h: str) -> int:
        """Atomically check the caps against spent + open reservations and reserve the worst-case cost.
        Serialised by a thread lock and a PostgreSQL advisory transaction lock, so concurrent calls (threads or
        processes) can never together exceed a cap."""
        now = self.clock()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month = day.replace(day=1)
        worst = self.cost(model, est_in, max_out)
        b = self.p.budgets
        per_agent = b.get("per_agent_daily_tokens", {})
        cap = per_agent.get(agent, per_agent.get("default", 0))
        with _BUDGET_LOCK, self.sf.begin() as s:
            if s.bind.dialect.name == "postgresql":
                s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": BUDGET_LOCK_ID})
            d, m = self.spent_usd(day, s), self.spent_usd(month, s)
            if d + worst > b["daily_usd"]:
                raise BudgetExceeded(f"daily cap {b['daily_usd']} USD: spent+reserved {d:.4f}, "
                                     f"request worst case {worst:.4f}")
            if m + worst > b["monthly_usd"]:
                raise BudgetExceeded(f"monthly cap {b['monthly_usd']} USD: spent+reserved {m:.4f}, "
                                     f"request worst case {worst:.4f}")
            used = self.agent_tokens(agent, day, s)
            if used + est_in + max_out > cap:
                raise BudgetExceeded(f"agent {agent} daily token budget {cap}: used+reserved {used}")
            row = UsageRow(ts=now, agent=agent, model=model, status="reserved", request_hash=h, cost_usd=worst,
                           input_tokens=est_in, output_tokens=max_out, detail="worst-case reservation")
            s.add(row)
            s.flush()
            return row.id

    def _reserve_or_refuse(self, agent: str, model: str, est_in: int, max_out: int, h: str) -> int:
        try:
            return self._reserve(agent, model, est_in, max_out, h)
        except BudgetExceeded as exc:
            self._record(agent=agent, model=model, status="budget_refused", request_hash=h, detail=str(exc))
            raise

    def _settle(self, rid: int, **fields) -> None:
        """Replace a reservation by the actual outcome (tokens and cost as billed)."""
        with self.sf.begin() as s:
            row = s.get(UsageRow, rid)
            for k, v in {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, **fields}.items():
                setattr(row, k, v)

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
        errors, transient_seen = [], False
        for model in models:
            h = hashlib.sha256("\x1f".join([model, system, user, schema_json, str(max_tokens), effort]).encode()).hexdigest()
            if use_cache and (hit := self._cache_get(h, schema)) is not None:
                self._record(agent=agent, model=model, status="cached", request_hash=h)
                return hit
            est_in = estimate_tokens(system + user + schema_json)
            rid = self._reserve_or_refuse(agent, model, est_in, max_tokens, h)
            settled = False
            try:
                for attempt in range(self.p.retries_per_model + 1):
                    t0 = time.monotonic()
                    try:
                        resp = self.provider.complete(model=model, system=system, user=user, schema=schema,
                                                      max_tokens=max_tokens, effort=effort)
                        parsed = schema.model_validate(resp.parsed.model_dump())  # re-validate independently
                    except TransientProviderError as exc:
                        transient_seen = True
                        if exc.maybe_billed:     # assume the worst case; a retry needs its own reservation
                            self._settle(rid, status="transient_error", cost_usd=self.cost(model, est_in, max_tokens),
                                         input_tokens=est_in, output_tokens=max_tokens,
                                         latency_ms=int((time.monotonic() - t0) * 1000),
                                         detail=f"{exc}: no answer, worst-case cost assumed"[:500])
                            settled = True
                            errors.append(f"{model}: {exc}")
                            if attempt < self.p.retries_per_model:
                                self.sleep(min(2 ** attempt, 30))
                                rid = self._reserve_or_refuse(agent, model, est_in, max_tokens, h)
                                settled = False
                            continue
                        self._record(agent=agent, model=model, status="transient_error", request_hash=h,
                                     latency_ms=int((time.monotonic() - t0) * 1000), detail=str(exc)[:500])
                        errors.append(f"{model}: {exc}")
                        if attempt < self.p.retries_per_model:
                            self.sleep(min(2 ** attempt, 30))
                        continue
                    except AuthError as exc:
                        st = "billing_error" if isinstance(exc, BillingError) else "auth_error"
                        self._settle(rid, status=st, latency_ms=int((time.monotonic() - t0) * 1000),
                                     detail=(self._credential_tag() + str(exc))[:1000])
                        settled = True
                        raise LLMUnavailable(f"{model}: {exc}") from exc
                    except (FatalProviderError, ValidationError) as exc:
                        u = getattr(exc, "usage", None)
                        self._settle(rid, status="fatal_error", latency_ms=int((time.monotonic() - t0) * 1000),
                                     detail=str(exc)[:500], **({"input_tokens": u[0], "output_tokens": u[1],
                                                                "cost_usd": self.cost(model, u[0], u[1]),
                                                                "request_id": u[3][:160]} if u else {}))
                        settled = True
                        errors.append(f"{model}: {exc}")
                        if isinstance(exc, OutputTruncated):   # the same thinking would run into the same limit
                            effort = LOWER_EFFORT.get(effort, effort)
                        break  # try the next model
                    self._settle(rid, status="ok", model=resp.model, latency_ms=int((time.monotonic() - t0) * 1000),
                                 input_tokens=resp.input_tokens, output_tokens=resp.output_tokens,
                                 cost_usd=self.cost(model, resp.input_tokens, resp.output_tokens),
                                 request_id=(resp.request_id or None) and resp.request_id[:160], detail="")
                    settled = True
                    if use_cache:
                        self._cache_put(h, model, parsed)
                    return parsed
            finally:
                if not settled:  # transient failures only (not billed) or an unexpected crash: release it
                    self._settle(rid, status="released", detail="reservation released: " + "; ".join(errors)[-400:])
        if not transient_seen and errors:
            # real run 2026-12-12: schema-invalid replies from every tier model were recorded as an outage and paused
            # all AI research for the provider cooldown. They are output problems, not availability problems.
            self._record(agent=agent, model=models[0], status="output_rejected", request_hash="-",
                         detail="; ".join(errors)[:500])
            raise LLMOutputRejected("; ".join(errors))
        self._record(agent=agent, model=models[0], status="unavailable", request_hash="-",
                     detail="; ".join(errors)[:500])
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

    def run_agent(self, agent: str, escalate: bool = False, **kw):
        """`run` with the agent's configured tier / effort / max_tokens (see config/agents/llm.yaml `agents`).
        `escalate=True` switches to the agent's `escalation_tier` (e.g. after a failed attempt)."""
        prof = self.agent_profile(agent)
        if escalate and prof.get("escalation_tier") in self.p.tiers:
            kw.setdefault("tier", prof["escalation_tier"])
        kw.setdefault("tier", prof["tier"])
        kw.setdefault("effort", prof["effort"])
        kw.setdefault("max_tokens", int(prof["max_tokens"]))
        return self.run(agent=agent, **kw)

    def usage_by_agent(self, since: datetime | None = None) -> list[dict]:
        q = select(UsageRow.agent, UsageRow.model, UsageRow.status, func.count(), func.sum(UsageRow.input_tokens),
                   func.sum(UsageRow.output_tokens), func.sum(UsageRow.cost_usd), func.avg(UsageRow.latency_ms))
        if since is not None:
            q = q.where(UsageRow.ts >= since)
        with self.sf() as s:
            rows = s.execute(q.group_by(UsageRow.agent, UsageRow.model, UsageRow.status)).all()
        return [{"agent": a, "model": m, "status": st, "calls": int(n), "input_tokens": int(i or 0),
                 "output_tokens": int(o or 0), "cost_usd": round(float(c or 0), 6), "avg_latency_ms": int(lat or 0)}
                for a, m, st, n, i, o, c, lat in rows]

    def recent_events(self, limit: int = 20) -> list[dict]:
        with self.sf() as s:
            rows = s.scalars(select(LLMRuntimeEventRow).order_by(LLMRuntimeEventRow.id.desc()).limit(limit))
            return [{"ts": r.ts.isoformat(), "status": r.status, "reason": r.reason} for r in rows]

    def usage_summary(self) -> dict:
        now = self.clock()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return {"today_usd": self.spent_usd(day), "month_usd": self.spent_usd(day.replace(day=1)),
                "daily_cap_usd": self.p.budgets["daily_usd"], "monthly_cap_usd": self.p.budgets["monthly_usd"]}


def _add_missing_columns(engine, table) -> None:
    """Tiny forward-only migration: add nullable columns introduced after a table was first created."""
    try:
        have = {c["name"] for c in inspect(engine).get_columns(table.name)}
    except Exception:  # noqa: BLE001
        return
    for col in table.columns:
        if col.name not in have and col.nullable:
            ddl = f"ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}"
            with engine.begin() as conn:
                conn.execute(text(ddl))
