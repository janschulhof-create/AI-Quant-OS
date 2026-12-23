"""Persistent registry: strategies, versions, lifecycle log, tamper-evident experiment ledger,
holdout access ledger and hypothesis de-duplication. PostgreSQL in deployment; SQLite for local tests."""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .lifecycle import Actor, State, TransitionError, check_transition

GENESIS = "0" * 64
LEDGER_LOCK_ID = 727_001          # PostgreSQL advisory lock serialising ledger appends across processes
_LEDGER_LOCK = threading.Lock()   # ... and across threads of one process (SQLite has no advisory locks)


def utcnow() -> datetime:
    return datetime.now(UTC)


def _clean(obj: Any) -> Any:
    """Make metrics JSON-safe and canonical (NaN/inf -> None; date/datetime -> str(), identical to `canonical`'s
    default=str so ledger hashes are unchanged)."""
    if isinstance(obj, (date, datetime)):
        return str(obj)
    if isinstance(obj, float):
        return None if math.isnan(obj) or math.isinf(obj) else obj
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj


def canonical(obj: Any) -> str:
    return json.dumps(_clean(obj), sort_keys=True, separators=(",", ":"), default=str)


class Base(DeclarativeBase):
    pass


class StrategyRow(Base):
    __tablename__ = "strategies"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    family: Mapped[str] = mapped_column(String(64))
    hypothesis_fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    research_source: Mapped[str] = mapped_column(Text)
    economic_rationale: Mapped[str] = mapped_column(Text)
    known_weaknesses: Mapped[list] = mapped_column(JSON, default=list)
    state: Mapped[str] = mapped_column(String(32), default=State.DISCOVERED.value)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StrategyVersionRow(Base):
    __tablename__ = "strategy_versions"
    __table_args__ = (UniqueConstraint("strategy_id", "config_hash"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(ForeignKey("strategies.id"))
    code_hash: Mapped[str] = mapped_column(String(64))
    config_hash: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TransitionRow(Base):
    __tablename__ = "lifecycle_transitions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(ForeignKey("strategies.id"))
    version_id: Mapped[int | None] = mapped_column(ForeignKey("strategy_versions.id"), nullable=True)
    from_state: Mapped[str] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExperimentRow(Base):
    """Append-only, hash-chained experiment ledger (tamper-evident)."""
    __tablename__ = "experiments"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(String(64))
    config_hash: Mapped[str] = mapped_column(String(64))
    dataset_id: Mapped[str] = mapped_column(String(64))
    split: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    payload: Mapped[str] = mapped_column(Text)  # canonical JSON: params, symbol, timeframe, metrics, status
    prev_hash: Mapped[str] = mapped_column(String(64), unique=True)  # a chain has no forks: one successor per record
    record_hash: Mapped[str] = mapped_column(String(64), unique=True)
    ts: Mapped[str] = mapped_column(String(40))


class HoldoutAccessRow(Base):
    __tablename__ = "holdout_access_ledger"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dataset_key: Mapped[str] = mapped_column(String(128))
    strategy_id: Mapped[str] = mapped_column(String(64))
    config_hash: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(32))
    purpose: Mapped[str] = mapped_column(Text)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LiveAuthorizationRow(Base):
    __tablename__ = "live_authorizations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    strategy_id: Mapped[str] = mapped_column(String(64))
    version_id: Mapped[int] = mapped_column(Integer)
    mandate: Mapped[dict] = mapped_column(JSON)
    authorized_by: Mapped[str] = mapped_column(String(128))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


@event.listens_for(ExperimentRow, "before_update")
@event.listens_for(ExperimentRow, "before_delete")
def _immutable(*_):
    raise PermissionError("experiment records are append-only")


@event.listens_for(TransitionRow, "before_update")
@event.listens_for(TransitionRow, "before_delete")
def _immutable_log(*_):
    raise PermissionError("lifecycle log is append-only")


# Guard DDL (CREATE OR REPLACE FUNCTION / triggers) from concurrently starting services collides in the catalog
# ("tuple concurrently updated"): every transaction that installs guards takes this advisory lock first.
GUARD_DDL_LOCK = "SELECT pg_advisory_xact_lock(727101)"

_TRIGGER_SQL = ("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname='@T@_append_only') THEN "
                "CREATE TRIGGER @T@_append_only BEFORE UPDATE OR DELETE ON @T@ "
                "FOR EACH ROW EXECUTE FUNCTION aiq_append_only(); END IF; END $$")


def _trigger_sql(table: str) -> str:
    """Append-only trigger DDL for a code-defined table name (validated identifier, never user input)."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", table):
        raise ValueError(f"invalid table identifier {table!r}")
    return _TRIGGER_SQL.replace("@T@", table)


POSTGRES_GUARDS = [
    """CREATE OR REPLACE FUNCTION aiq_append_only() RETURNS trigger AS $$
       BEGIN RAISE EXCEPTION 'append-only table %%', TG_TABLE_NAME; END; $$ LANGUAGE plpgsql""",
    *[_trigger_sql(t) for t in ("experiments", "lifecycle_transitions", "holdout_access_ledger")],
    # Schema upgrade for databases created before prev_hash became unique. A ledger that already forked keeps
    # failing `verify-ledger` (correctly) and gets a warning instead of the index.
    """DO $$ BEGIN CREATE UNIQUE INDEX IF NOT EXISTS experiments_prev_hash_key ON experiments (prev_hash);
       EXCEPTION WHEN unique_violation THEN RAISE WARNING 'experiment ledger has forks; see verify-ledger'; END $$""",
]


def install_append_only(engine, tables: list[str]) -> None:
    """PostgreSQL: forbid UPDATE / DELETE on `tables` with a trigger (in addition to the ORM guards). Idempotent.
    A no-op on SQLite (tests), where the ORM listeners are the guard."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as con:
        con.exec_driver_sql(GUARD_DDL_LOCK)
        con.exec_driver_sql(POSTGRES_GUARDS[0])
        for t in tables:
            con.exec_driver_sql(_trigger_sql(t))


def _require_prospective_pass(s: Session, strategy_id: str, version_id: int | None) -> None:
    """Mandatory prospective validation (config/prospective.yaml): no production-path state without a genuine PASS
    of the strategy's CURRENT prospective registration, frozen for the exact registry version being promoted.
    Missing version, tables or records fail closed."""
    from ..validation.prospective import production_check
    if version_id is None:
        raise TransitionError("production eligibility requires the registry version (prospective PASS is bound to it)")
    ver = s.get(StrategyVersionRow, version_id)
    if ver is None or ver.strategy_id != strategy_id:
        raise TransitionError("unknown registry version for the prospective validation check")
    try:
        ok, why = production_check(s, strategy_id, config_hash=ver.config_hash)
    except Exception as exc:  # noqa: BLE001 - schema missing or unreadable: fail closed
        raise TransitionError(f"prospective validation status unavailable: {type(exc).__name__}") from exc
    if not ok:
        raise TransitionError(f"production eligibility requires a prospective validation PASS: {why}")


def make_session_factory(url: str, **engine_kw) -> sessionmaker[Session]:
    """PostgreSQL: the schema is versioned (Alembic, aiq/dbmigrate.py): the database is brought to the current
    revision with ADDITIVE migrations (legacy databases are verified, then stamped; nothing is recreated) or, with
    AIQ_DB_AUTO_MIGRATE=0, the call fails closed until `aiq db upgrade` was run. SQLite (tests, single-user dev):
    `create_all`."""
    import os
    engine = create_engine(url, future=True, **engine_kw)
    if engine.dialect.name == "postgresql":
        from ..dbmigrate import ensure_current
        ensure_current(engine, auto_upgrade=os.environ.get("AIQ_DB_AUTO_MIGRATE", "1") != "0")
        with engine.begin() as con:
            con.exec_driver_sql(GUARD_DDL_LOCK)
            for stmt in POSTGRES_GUARDS:
                con.exec_driver_sql(stmt)
    else:
        Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


OWNER_SIGNED_TARGETS = frozenset({State.LIVE_CANDIDATE, State.LIVE_APPROVED, State.ACTIVE})


class DuplicateHypothesis(ValueError):
    pass


def hypothesis_fingerprint(family: str, rule_description: str) -> str:
    norm = " ".join(rule_description.lower().split())
    return hashlib.sha256(f"{family}|{norm}".encode()).hexdigest()


class Registry:
    def __init__(self, sf: sessionmaker[Session], verifier: Any = None):
        self.sf = sf
        self.verifier = verifier          # security.owner_auth.OwnerVerifier; None -> no owner-signed operations

    # ---- strategies -------------------------------------------------------------------------
    def register_strategy(self, strategy_id: str, family: str, rule_description: str, source: str,
                          rationale: str, weaknesses: list[str]) -> StrategyRow:
        fp = hypothesis_fingerprint(family, rule_description)
        with self.sf.begin() as s:
            existing = s.scalar(select(StrategyRow).where(StrategyRow.hypothesis_fingerprint == fp))
            if existing is not None:
                if existing.id == strategy_id:
                    return existing
                if existing.state in (State.REJECTED.value, State.FAILED.value):
                    raise DuplicateHypothesis(f"hypothesis already {existing.state} as {existing.id}; "
                                              "new evidence required to re-test")
                raise DuplicateHypothesis(f"duplicate of {existing.id}")
            row = StrategyRow(id=strategy_id, family=family, hypothesis_fingerprint=fp, research_source=source,
                              economic_rationale=rationale, known_weaknesses=weaknesses)
            s.add(row)
            s.add(TransitionRow(strategy_id=strategy_id, from_state="", to_state=State.DISCOVERED.value,
                                actor=Actor.RESEARCH.value, reason="registered", evidence={"source": source}))
            return row

    def get(self, strategy_id: str) -> StrategyRow:
        with self.sf() as s:
            row = s.get(StrategyRow, strategy_id)
            if row is None:
                raise KeyError(strategy_id)
            return row

    def add_version(self, strategy_id: str, code_hash: str, config_hash: str, params: dict) -> int:
        with self.sf.begin() as s:
            row = s.scalar(select(StrategyVersionRow).where(StrategyVersionRow.strategy_id == strategy_id,
                                                            StrategyVersionRow.config_hash == config_hash))
            if row is None:
                row = StrategyVersionRow(strategy_id=strategy_id, code_hash=code_hash, config_hash=config_hash,
                                         params=_clean(params))
                s.add(row)
                s.flush()
            return row.id

    def transition(self, strategy_id: str, target: State, actor: Actor, reason: str,
                   evidence: dict | None = None, version_id: int | None = None,
                   owner_token: str | None = None) -> None:
        with self.sf.begin() as s:
            row = s.get(StrategyRow, strategy_id, with_for_update=True)
            if row is None:
                raise KeyError(strategy_id)
            current = State(row.state)
            check_transition(current, target, actor)
            reinstating = current is State.SUSPENDED and target is State.PAPER_TRADING
            if reinstating and actor is not Actor.OWNER:
                raise TransitionError("only the owner may reinstate a suspended strategy")
            if actor is Actor.OWNER and (target in OWNER_SIGNED_TARGETS or reinstating):
                # Actor.OWNER is a claim, not proof: require an owner-signed token for this exact transition.
                if self.verifier is None or owner_token is None:
                    raise TransitionError(f"owner transition to {target} requires a signed owner authorisation")
                self.verifier.verify(owner_token, "lifecycle.owner_transition",
                                     {"strategy_id": strategy_id, "version_id": version_id, "target": target.value},
                                     session=s)
            if reinstating:
                ver = s.get(StrategyVersionRow, version_id) if version_id is not None else None
                if version_id is not None and (ver is None or ver.strategy_id != strategy_id):
                    raise TransitionError("the signed registry version does not belong to this strategy")
                # same transaction: an earlier PASS is never usable once the strategy starts over
                from ..validation.prospective import close_for_restart
                close_for_restart(s, strategy_id)
            if target in (State.LIVE_CANDIDATE, State.LIVE_APPROVED, State.ACTIVE):
                _require_prospective_pass(s, strategy_id, version_id)
            if target in (State.LIVE_APPROVED, State.ACTIVE):
                auth = s.scalar(select(LiveAuthorizationRow).where(
                    LiveAuthorizationRow.strategy_id == strategy_id,
                    LiveAuthorizationRow.version_id == version_id))
                if auth is None:
                    raise TransitionError("live activation requires an owner authorization for this exact version")
            row.state = target.value
            s.add(TransitionRow(strategy_id=strategy_id, version_id=version_id, from_state=current.value,
                                to_state=target.value, actor=actor.value, reason=reason,
                                evidence=_clean(evidence or {})))

    def history(self, strategy_id: str) -> list[TransitionRow]:
        with self.sf() as s:
            return list(s.scalars(select(TransitionRow).where(TransitionRow.strategy_id == strategy_id)
                                  .order_by(TransitionRow.id)))

    # ---- experiments (hash chain) -----------------------------------------------------------
    def record_experiment(self, strategy_id: str, config_hash: str, dataset_id: str, split: str, kind: str,
                          payload: dict) -> str:
        """Append to the hash chain. Appends are serialised (thread lock + PostgreSQL advisory transaction lock) and
        `prev_hash` is unique, so concurrent writers can never fork the chain; a lost race is retried."""
        body = canonical(payload)
        for attempt in range(5):
            try:
                with _LEDGER_LOCK, self.sf.begin() as s:
                    if s.bind.dialect.name == "postgresql":
                        s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LEDGER_LOCK_ID})
                    last = s.scalar(select(ExperimentRow).order_by(ExperimentRow.seq.desc()).limit(1))
                    prev = last.record_hash if last else GENESIS
                    ts = utcnow().isoformat()
                    h = hashlib.sha256("|".join([prev, strategy_id, config_hash, dataset_id, split, kind, body, ts])
                                       .encode()).hexdigest()
                    s.add(ExperimentRow(strategy_id=strategy_id, config_hash=config_hash, dataset_id=dataset_id,
                                        split=split, kind=kind, payload=body, prev_hash=prev, record_hash=h, ts=ts))
                return h
            except IntegrityError:
                if attempt == 4:
                    raise
        raise RuntimeError("unreachable")

    def verify_ledger(self, session: Session | None = None) -> tuple[bool, int]:
        """Recompute the chain. Pass `session` to read inside the caller's transaction (no second connection)."""
        prev = GENESIS
        if session is not None:
            rows = list(session.scalars(select(ExperimentRow).order_by(ExperimentRow.seq)))
        else:
            with self.sf() as s:
                rows = list(s.scalars(select(ExperimentRow).order_by(ExperimentRow.seq)))
        for r in rows:
            h = hashlib.sha256("|".join([prev, r.strategy_id, r.config_hash, r.dataset_id, r.split, r.kind,
                                         r.payload, r.ts]).encode()).hexdigest()
            if r.prev_hash != prev or r.record_hash != h:
                return False, r.seq
            prev = h
        return True, len(rows)

    def count_trials(self, kind: str | None = None) -> int:
        with self.sf() as s:
            q = select(ExperimentRow)
            if kind:
                q = q.where(ExperimentRow.kind == kind)
            return len(list(s.scalars(q)))

    # ---- holdout ledger ---------------------------------------------------------------------
    def record_holdout_access(self, dataset_key: str, strategy_id: str, config_hash: str, actor: Actor,
                              purpose: str) -> int:
        with self.sf.begin() as s:
            s.add(HoldoutAccessRow(dataset_key=dataset_key, strategy_id=strategy_id, config_hash=config_hash,
                                   actor=actor.value, purpose=purpose))
        return self.holdout_access_count(dataset_key)

    def holdout_access_count(self, dataset_key: str) -> int:
        with self.sf() as s:
            return len(list(s.scalars(select(HoldoutAccessRow).where(HoldoutAccessRow.dataset_key == dataset_key))))

    def authorize_live(self, strategy_id: str, version_id: int, mandate: dict, owner_token: str) -> None:
        """Owner-only, proven by an Ed25519-signed token scoped to this strategy version and mandate hash."""
        if self.verifier is None:
            raise TransitionError("live authorisation requires an owner verifier (config/owner_keys.yaml)")
        mandate_hash = hashlib.sha256(canonical(mandate).encode()).hexdigest()
        with self.sf.begin() as s:
            auth = self.verifier.verify(owner_token, "live.authorize",
                                        {"strategy_id": strategy_id, "version_id": version_id,
                                         "mandate_hash": mandate_hash}, session=s)
            s.add(LiveAuthorizationRow(strategy_id=strategy_id, version_id=version_id, mandate=mandate,
                                       authorized_by=f"owner-key:{auth.key_id}"))
