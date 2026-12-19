"""Operational notifications (§6.14, §17, §27.2): notification-only Telegram delivery.

Design (owner instruction 2026-12-14: "Telegram must initially be a notification-only integration"):
- OUTBOUND ONLY. The Telegram adapter implements `sendMessage` and nothing else: no `getUpdates`, no webhook, no
  command handling. Nothing a Telegram user writes can reach the platform, trade, reconfigure or approve anything.
- Notifications are DERIVED from trusted, append-only platform records (execution incidents, AI availability
  changes, lifecycle transitions, prospective verdicts, dead tasks, written reports) by fixed templates. Free text
  from external content (papers, news, Market Intelligence, LLM output) is never forwarded.
- Every message is redacted (known secret values and secret-shaped strings), plain text (no parse mode), link
  previews off, length-capped, labelled as coming from the SIMULATED paper environment.
- Durable: append-only outbox (unique dedupe key) and delivery log (migration 0009); per-source cursors; retries
  with a bound; old undelivered items expire instead of flooding the chat; rate limit with a suppressed count.
- Credentials only from the environment / `<NAME>_FILE` / gitignored `.env` (`TELEGRAM_BOT_TOKEN`,
  `TELEGRAM_CHAT_ID`, or the `AIQ_` aliases). Never in chat, code, logs, the database or a prompt. Without them,
  notifications stay queued (status NO_CREDENTIAL) and nothing is sent.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import httpx
from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
    inspect,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from .agents.credentials import get_credential, known_secret_values, redact
from .config import load_yaml
from .registry.db import Base, utcnow

SEVERITIES = ("info", "warning", "critical")
OUTCOMES = ("CLAIMED", "SENT", "FAILED", "RATE_LIMITED", "EXPIRED")
TELEGRAM_LIMIT = 4096
TOKEN_NAMES = ("TELEGRAM_BOT_TOKEN", "AIQ_TELEGRAM_BOT_TOKEN")
CHAT_NAMES = ("TELEGRAM_CHAT_ID", "AIQ_TELEGRAM_CHAT_ID")
# control characters, bidi overrides/isolates and zero-width characters (spoofing in chat clients)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_URL = re.compile(r"(?i)\b(?:https?|ftp)://\S+|\bwww\.\S+")


class NotificationRow(Base):
    __tablename__ = "notification_outbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dedupe_key: Mapped[str] = mapped_column(String(200), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    severity: Mapped[str] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    source: Mapped[dict] = mapped_column(JSON, default=dict)      # table + id of the trusted record


class DeliveryRow(Base):
    """CLAIMED (one per attempt, unique: two dispatchers can't send the same attempt), then SENT / FAILED /
    RATE_LIMITED; EXPIRED when an item is given up."""
    __tablename__ = "notification_deliveries"
    __table_args__ = (UniqueConstraint("notification_id", "attempt", "outcome", name="uq_notification_attempt"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    notification_id: Mapped[int] = mapped_column(ForeignKey("notification_outbox.id"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    channel: Mapped[str] = mapped_column(String(32))
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    outcome: Mapped[str] = mapped_column(String(16))
    error: Mapped[str] = mapped_column(Text, default="")


class CursorRow(Base):
    """Last processed id per source table (operational state, not evidence)."""
    __tablename__ = "notification_cursors"
    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_id: Mapped[int] = mapped_column(Integer, default=0)


@event.listens_for(NotificationRow, "before_update")
@event.listens_for(NotificationRow, "before_delete")
@event.listens_for(DeliveryRow, "before_update")
@event.listens_for(DeliveryRow, "before_delete")
def _append_only(*_):
    raise PermissionError("notification records are append-only")


# ---- adapters ---------------------------------------------------------------------------------------------------
class DeliveryError(RuntimeError):
    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class Adapter(Protocol):
    channel: str

    def send(self, text_: str) -> None: ...


class RecordingAdapter:
    """TEST ADAPTER: records messages in memory instead of sending them. Used by tests and by `aiq notify test
    --dry-run`; no network."""
    channel = "test"

    def __init__(self, fail: int = 0):
        self.sent: list[str] = []
        self.fail = fail

    def send(self, text_: str) -> None:
        if self.fail > 0:
            self.fail -= 1
            raise DeliveryError("simulated delivery failure")
        self.sent.append(text_)


@dataclass
class TelegramCredentials:
    token: str
    chat_id: str


def telegram_credentials(env: dict | None = None) -> TelegramCredentials | None:
    tok = next((c for c in (get_credential(n, env) for n in TOKEN_NAMES) if c.present), None)
    chat = next((c for c in (get_credential(n, env) for n in CHAT_NAMES) if c.present), None)
    if tok is None or chat is None:
        return None
    return TelegramCredentials(tok.reveal(), chat.reveal())


class TelegramAdapter:
    """Telegram Bot API, OUTBOUND ONLY (sendMessage). There is deliberately no method that reads updates."""
    channel = "telegram"
    API = "https://api.telegram.org"

    def __init__(self, creds: TelegramCredentials, *, transport: httpx.BaseTransport | None = None,
                 timeout: float = 10.0):
        self._creds = creds
        self._client = httpx.Client(transport=transport, timeout=timeout, follow_redirects=False)
        for name in ("httpx", "httpcore"):          # request URLs contain the token: never log them
            logging.getLogger(name).setLevel(logging.WARNING)

    def close(self) -> None:
        self._client.close()

    def __repr__(self) -> str:      # never show the token, even in tracebacks
        return "TelegramAdapter(<credentials redacted>)"

    def _clean(self, s: str) -> str:
        return redact(s.replace(self._creds.token, "[REDACTED]"), [self._creds.token, self._creds.chat_id])

    def send(self, text_: str) -> None:
        url = f"{self.API}/bot{self._creds.token}/sendMessage"
        try:
            r = self._client.post(url, json={"chat_id": self._creds.chat_id, "text": text_,
                                             "link_preview_options": {"is_disabled": True},
                                             "disable_notification": False})
        except httpx.HTTPError as exc:
            raise DeliveryError(self._clean(f"{type(exc).__name__}: {exc}")) from None
        except Exception as exc:  # noqa: BLE001 - anything else: type only, never a message that may hold the URL
            raise DeliveryError(f"delivery error ({type(exc).__name__})") from None
        if r.status_code == 429:
            try:
                retry = float(r.json().get("parameters", {}).get("retry_after") or 30)
            except Exception:  # noqa: BLE001
                retry = 30.0
            raise DeliveryError("rate limited by Telegram", retry_after=retry)
        if r.status_code != 200:
            try:
                desc = str(r.json().get("description", ""))[:200]
            except Exception:  # noqa: BLE001
                desc = ""
            raise DeliveryError(self._clean(f"HTTP {r.status_code}: {desc}"))


# ---- formatting -------------------------------------------------------------------------------------------------
def render(n: NotificationRow, secrets: list[str]) -> str:
    """Plain text, redacted, length-capped. Labels the environment: no live trading exists."""
    ts = n.created_at if n.created_at.tzinfo else n.created_at.replace(tzinfo=UTC)
    head = f"[AI Quant OS | paper/simulated] {n.severity.upper()} | {n.category}"
    msg = f"{head}\n{n.title}\n\n{n.body}\n\n{ts:%Y-%m-%d %H:%M} UTC\nNotification only: replies are not read."
    msg = _URL.sub("[link removed]", _CTRL.sub(" ", redact(msg, secrets)))
    return msg if len(msg) <= TELEGRAM_LIMIT else msg[:TELEGRAM_LIMIT - 20] + "\n[truncated]"


def _short(v, n: int = 300) -> str:
    """Neutralised text from platform records: no control/bidi/zero-width characters, no links."""
    return _URL.sub("[link removed]", _CTRL.sub(" ", str(v)))[:n]


# ---- service ----------------------------------------------------------------------------------------------------
class Notifier:
    def __init__(self, sf: sessionmaker[Session], config_dir: Path, adapter: Adapter | None = None,
                 env: dict | None = None, clock=lambda: datetime.now(UTC)):
        # tables come from migration 0009 (PostgreSQL) or create_all of the session factory (SQLite)
        self.sf, self.cfg, self.env, self.clock = sf, load_yaml(config_dir / "notifications.yaml"), env, clock
        if adapter is None and self.cfg.get("channel") == "telegram":
            creds = telegram_credentials(env)
            adapter = TelegramAdapter(creds) if creds else None
        self.adapter = adapter
        self.sleep = time.sleep

    def close(self) -> None:
        if hasattr(self.adapter, "close"):
            self.adapter.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- outbox
    def _row(self, dedupe_key, severity, category, title, body, source) -> dict | None:
        if severity not in SEVERITIES:
            raise ValueError(f"unknown severity {severity!r}")
        if SEVERITIES.index(severity) < SEVERITIES.index(self.cfg.get("min_severity", "info")):
            return None
        return {"dedupe_key": dedupe_key[:200], "created_at": self.clock(), "severity": severity,
                "category": category[:32], "title": _short(title, 200), "body": _short(body, 3000),
                "source": source or {}}

    @staticmethod
    def _insert(s: Session, rows: list[dict]) -> int:
        if not rows:
            return 0
        ins = pg_insert if s.get_bind().dialect.name == "postgresql" else sqlite_insert
        # RETURNING, not rowcount: psycopg reports rowcount -1 for this statement, which counted every insert as 0
        res = s.execute(ins(NotificationRow).values(rows).on_conflict_do_nothing(index_elements=["dedupe_key"])
                        .returning(NotificationRow.id))
        return len(res.all())

    def enqueue(self, dedupe_key: str, severity: str, category: str, title: str, body: str,
                source: dict | None = None) -> bool:
        """Queue one notification (idempotent by dedupe key; below `min_severity` it is not queued)."""
        row = self._row(dedupe_key, severity, category, title, body, source)
        if row is None:
            return False
        with self.sf.begin() as s:
            return self._insert(s, [row]) > 0

    # -- collection from trusted records
    def _has(self, s: Session, table: str) -> bool:
        return inspect(s.get_bind()).has_table(table)

    def _cursor(self, s: Session, src: str) -> int:
        row = s.get(CursorRow, src)
        if row is None:
            # first run: start at the records of the last `first_run_lookback_hours`, never replay older history
            since = self.clock() - timedelta(hours=float(self.cfg.get("first_run_lookback_hours", 24)))
            first = s.execute(text(f"SELECT MIN(id) FROM {src} WHERE ts >= :t"), {"t": since}).scalar()  # noqa: S608  # nosec B608 - fixed names
            start = int(first) - 1 if first is not None else self._max_id(s, src)
            ins = pg_insert if s.get_bind().dialect.name == "postgresql" else sqlite_insert
            s.execute(ins(CursorRow).values(source=src, last_id=start).on_conflict_do_nothing(
                index_elements=["source"]))
            row = s.get(CursorRow, src)
        return row.last_id

    @staticmethod
    def _max_id(s: Session, table: str) -> int:
        return int(s.execute(text(f"SELECT COALESCE(MAX(id), 0) FROM {table}")).scalar() or 0)  # noqa: S608  # nosec B608 - fixed names

    def _rows(self, s: Session, table: str, cols: str, after: int) -> list[dict]:
        """Rows after the cursor (minus the rescan margin), never older than the lookback: the margin can't replay
        history."""
        since = self.clock() - timedelta(hours=float(self.cfg.get("first_run_lookback_hours", 24)))
        q = f"SELECT {cols} FROM {table} WHERE id > :a AND ts >= :t ORDER BY id LIMIT 500"  # nosec B608 - fixed names
        return [dict(r._mapping) for r in s.execute(text(q), {"a": after, "t": since})]

    def collect(self) -> int:
        """Derive notifications from trusted records since the last run, in ONE transaction with the cursor update
        (nothing is lost on a crash). Each scan re-reads `rescan_margin` ids below the cursor, because ids can
        commit out of order; dedupe keys make the overlap idempotent. Returns the number newly queued."""
        rules = self.cfg.get("rules", {})
        margin = int(self.cfg.get("rescan_margin", 200))
        n = 0
        with self.sf.begin() as s:
            made: list[dict] = []
            sources = {"exec_events": self._exec, "llm_runtime_events": self._llm,
                       "lifecycle_transitions": self._lifecycle, "prospective_decisions": self._prospective}
            for table, fn in sources.items():
                if not self._has(s, table) or not rules.get(table, {}).get("enabled", True):
                    continue
                cur = self._cursor(s, table)
                rows = fn(s, max(0, cur - margin))
                for r in rows:
                    item = self._build(table, r)
                    row = item and self._row(*item)
                    if row:
                        made.append(row)
                if rows:
                    c = s.get(CursorRow, table)
                    c.last_id = max(c.last_id, max(int(r["id"]) for r in rows))
            if self._has(s, "tasks") and rules.get("tasks", {}).get("enabled", True):
                since = self.clock() - timedelta(hours=float(rules.get("tasks", {}).get("lookback_hours", 24)))
                for r in s.execute(text("SELECT id, kind, attempts, updated_at FROM tasks WHERE status = 'DEAD' "
                                        "AND updated_at >= :t"), {"t": since}):
                    row = self._row(f"task:{r.id}", "warning", "orchestrator", f"Task {r.kind} failed permanently",
                                    f"Task {r.kind} gave up after {r.attempts} attempts. The scheduler continues "
                                    "with the next period.", {"table": "tasks", "id": r.id})
                    if row:
                        made.append(row)
            for i in range(0, len(made), 200):
                n += self._insert(s, made[i:i + 200])
        return n

    def _exec(self, s, after):
        sev = tuple(self.cfg.get("rules", {}).get("exec_events", {}).get(
            "severities", ["warning", "incident", "critical", "error"]))
        rows = self._rows(s, "exec_events", "id, ts, account, kind, severity, detail", after)
        return [r if r["severity"] in sev else {"id": r["id"], "_skip": True} for r in rows]

    def _llm(self, s, after):
        return self._rows(s, "llm_runtime_events", "id, ts, status, reason", after)

    def _lifecycle(self, s, after):
        states = set(self.cfg.get("rules", {}).get("lifecycle_transitions", {}).get(
            "to_states", ["SUSPENDED", "RETIRED", "LIVE_CANDIDATE", "LIVE_APPROVED", "ACTIVE"]))
        rows = self._rows(s, "lifecycle_transitions", "id, ts, strategy_id, from_state, to_state, actor", after)
        return [r if r["to_state"] in states else {"id": r["id"], "_skip": True} for r in rows]

    def _prospective(self, s, after):
        from .validation.prospective import FINAL
        rows = self._rows(s, "prospective_decisions", "id, ts, registration_id, look, status", after)
        return [r if r["status"] in FINAL else {"id": r["id"], "_skip": True} for r in rows]

    def _build(self, table: str, r: dict):
        if r.get("_skip"):
            return None
        src = {"table": table, "id": int(r["id"])}
        if table == "exec_events":
            sev = "critical" if r["severity"] in ("incident", "critical", "error") else "warning"
            d = r.get("detail") or {}
            if isinstance(d, str):          # raw JSON text on SQLite
                try:
                    d = json.loads(d)
                except ValueError:
                    d = {}
            d = d if isinstance(d, dict) else {}
            facts = [f"{k}: {_short(d[k], 120)}" for k in ("strategy_id", "reason", "state", "symbol") if k in d]
            return (f"exec:{r['id']}", sev, "execution", f"Execution {r['severity']}: {_short(r['kind'], 80)}",
                    "\n".join([f"account: {_short(r['account'], 40)}", *facts]), src)
        if table == "llm_runtime_events":
            sev = "info" if r["status"] == "ACTIVE" else "warning"
            return (f"llm:{r['id']}", sev, "ai_agents", f"AI agents {_short(r['status'], 32)}",
                    f"reason: {_short(r['reason'])}", src)
        if table == "lifecycle_transitions":
            sev = "warning" if r["to_state"] in ("SUSPENDED", "RETIRED") else "info"
            return (f"lifecycle:{r['id']}", sev, "strategy", f"Strategy {_short(r['strategy_id'], 80)} -> "
                    f"{r['to_state']}", f"from {r['from_state']} (by {r['actor']})", src)
        if table == "prospective_decisions":
            sev = "info" if r["status"] == "PASS" else "warning"
            return (f"prospective:{r['id']}", sev, "validation",
                    f"Prospective validation {r['status']}",
                    f"registration {r['registration_id']}, look {r['look']}. PASS is not live authorisation.", src)
        return None

    # -- delivery
    _RANK = {"critical": 0, "warning": 1, "info": 2}

    def pending(self) -> list[NotificationRow]:
        """Undelivered items, critical first, then oldest first."""
        with self.sf() as s:
            done = select(DeliveryRow.notification_id).where(DeliveryRow.outcome.in_(("SENT", "EXPIRED")))
            rows = list(s.scalars(select(NotificationRow).where(NotificationRow.id.not_in(done))
                                  .order_by(NotificationRow.id)))
        return sorted(rows, key=lambda r: (self._RANK.get(r.severity, 3), r.id))

    def _record(self, nid: int, outcome: str, attempt: int = 0, error: str = "") -> bool:
        try:
            with self.sf.begin() as s:
                s.add(DeliveryRow(notification_id=nid, ts=self.clock(), attempt=attempt,
                                  channel=getattr(self.adapter, "channel", "none"), outcome=outcome,
                                  error=error[:500]))
            return True
        except IntegrityError:           # another dispatcher holds this attempt
            return False

    def dispatch(self) -> dict:
        """Deliver queued notifications. Each attempt is CLAIMED first (unique), so concurrent dispatchers never
        send the same attempt twice. Critical items first and never held back by the hourly cap; provider
        throttling (429) is not counted as a failed attempt; old or repeatedly failing items are EXPIRED."""
        out = {"sent": 0, "failed": 0, "expired": 0, "rate_limited": 0, "status": "OK"}
        if not self.cfg.get("enabled", False):
            out["status"] = "DISABLED"
            return out
        now = self.clock()
        max_age = timedelta(hours=float(self.cfg.get("max_age_hours", 48)))
        secrets = known_secret_values(self.env)
        with self.sf() as s:
            sent_last_hour = int(s.scalar(select(func.count(DeliveryRow.id)).where(
                DeliveryRow.outcome == "SENT", DeliveryRow.ts >= now - timedelta(hours=1))) or 0)
            counts: dict[tuple[int, str], int] = {
                (nid, oc): c for nid, oc, c in s.execute(
                    select(DeliveryRow.notification_id, DeliveryRow.outcome, func.count(DeliveryRow.id))
                    .group_by(DeliveryRow.notification_id, DeliveryRow.outcome)).all()}
        for n in self.pending():
            created = n.created_at if n.created_at.tzinfo else n.created_at.replace(tzinfo=UTC)
            if now - created > max_age or counts.get((n.id, "FAILED"), 0) >= int(self.cfg.get("max_attempts", 5)):
                self._record(n.id, "EXPIRED", error="too old or too many failed attempts")
                out["expired"] += 1
                continue
            if self.adapter is None:
                out["status"] = "NO_CREDENTIAL"      # stays queued; nothing is sent
                continue
            exempt = n.severity == "critical" or n.category == "notifications"
            if not exempt and sent_last_hour >= int(self.cfg.get("max_per_hour", 20)):
                out["rate_limited"] += 1
                out["status"] = "RATE_LIMITED"
                continue
            attempt = counts.get((n.id, "CLAIMED"), 0) + 1
            if not self._record(n.id, "CLAIMED", attempt):
                continue                             # a concurrent dispatcher is sending it
            try:
                self.adapter.send(render(n, secrets))
            except DeliveryError as exc:
                if exc.retry_after is not None:      # provider asked to slow down: stop this run, no failure
                    self._record(n.id, "RATE_LIMITED", attempt, "provider rate limit")
                    out["status"] = "RATE_LIMITED"
                    break
                self._record(n.id, "FAILED", attempt, redact(str(exc), secrets))
                out["failed"] += 1
                continue
            self._record(n.id, "SENT", attempt)
            out["sent"] += 1
            sent_last_hour += 1
            self.sleep(float(self.cfg.get("send_interval_seconds", 0)))
        if out["rate_limited"]:
            self.enqueue(f"suppressed:{now:%Y%m%d%H}", "warning", "notifications",
                         "Notifications held back by the rate limit",
                         f"{out['rate_limited']} notifications are waiting (limit {self.cfg.get('max_per_hour')}/h).")
        return out

    def status(self) -> dict:
        with self.sf() as s:
            last = s.scalars(select(DeliveryRow).order_by(DeliveryRow.id.desc())).first()
            total = int(s.scalar(select(func.count(NotificationRow.id))) or 0)
        return {"enabled": bool(self.cfg.get("enabled")), "channel": self.cfg.get("channel"),
                "credential_present": self.adapter is not None, "queued": len(self.pending()), "total": total,
                "last_delivery": None if last is None else {"ts": str(last.ts), "outcome": last.outcome}}
