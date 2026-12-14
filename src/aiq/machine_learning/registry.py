"""ML model registry: authenticated artifacts, transactional state, evidence-bound activation, revalidated rollback.

Integration review of PR #9 (docs/evidence/INTEGRATED_SYSTEM_ACCEPTANCE.md, findings M1-M6):
* AUTHORITATIVE state lives in the database (PostgreSQL in deployment): `ml_models` (artifact digest, manifest,
  dataset and feature version), `ml_evaluations` (evaluation body + digest, protocol version, ledger references)
  and `ml_events` (per-model hash chain). All three are append-only (ORM guard + PostgreSQL trigger). The artifact
  store (`<root>/<model_key>/<version>/model.joblib`) is NOT trusted: an artifact is only deserialised after its
  bytes hash to the digest recorded in `ml_models`, which is written by the registry, not stored next to the file.
* joblib / pickle artifacts are executable content. They are loaded only (a) from the controlled store under
  `root` (no symlinks, no path escape, files 0600 / dirs 0700), (b) after authentication against the database
  digest. Safe formats were evaluated (docs/ML_BASELINES.md, "Artifact serialisation"): skops / ONNX would add
  untrusted-by-default dependencies and do not cover every model family, so joblib + authentication is kept.
* `activate` fails closed unless ALL evidence verifies in one locked transaction: event chain (recomputed), artifact
  digest (re-hashed now), manifest digest, dataset id, feature version, ML protocol version, CURRENT validation
  thresholds (the promotion decision is RECOMPUTED from stored inputs with today's `config/validation.yaml` - an
  editable `eligible` flag is never trusted), evaluation digest and age, experiment-ledger records (verified
  chain, referenced records present), and the deployment policy (production scope needs a signed owner token).
* Writes take a per-model named lock inside the transaction; artifact files are written atomically (temp + fsync +
  rename). `rollback` re-validates every candidate with the same checks; with no eligible target the model is
  SUSPENDED (no active model -> no ML signal -> NO TRADE). A previously rejected, stale or corrupted version is
  never re-activated automatically."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import joblib
from sqlalchemy import JSON, DateTime, Integer, String, Text, UniqueConstraint, event, select
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..config import load_yaml
from ..execution.locks import NamedLockRow, lock
from ..registry.db import Base, ExperimentRow, Registry, install_append_only, utcnow

GENESIS = "0" * 64
PROTOCOL_VERSION = "ml-eval-v2"      # evaluation protocol (nested walk-forward selection, ledgered single look)
SCOPES = ("research", "production")


class PromotionRefused(PermissionError):
    pass


class IntegrityError(RuntimeError):
    pass


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _sha(b: bytes | str) -> str:
    return hashlib.sha256(b.encode() if isinstance(b, str) else b).hexdigest()


def _iso(dt: datetime) -> str:
    dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return dt.isoformat(timespec="microseconds")


class MLModelRow(Base):
    __tablename__ = "ml_models"
    __table_args__ = (UniqueConstraint("model_key", "version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_key: Mapped[str] = mapped_column(String(128), index=True)
    version: Mapped[str] = mapped_column(String(32))
    artifact_sha256: Mapped[str] = mapped_column(String(64))
    manifest: Mapped[dict] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    dataset_id: Mapped[str] = mapped_column(String(64), default="")
    feature_version: Mapped[str] = mapped_column(String(16), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MLEvaluationRow(Base):
    __tablename__ = "ml_evaluations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_key: Mapped[str] = mapped_column(String(128), index=True)
    version: Mapped[str] = mapped_column(String(32))
    body: Mapped[str] = mapped_column(Text)                  # canonical JSON
    body_sha256: Mapped[str] = mapped_column(String(64))
    protocol_version: Mapped[str] = mapped_column(String(32))
    dataset_id: Mapped[str] = mapped_column(String(64), default="")
    ledger_seqs: Mapped[list] = mapped_column(JSON, default=list)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MLEventRow(Base):
    __tablename__ = "ml_events"
    __table_args__ = (UniqueConstraint("model_key", "prev_hash"),)     # one successor per record: no forks
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    model_key: Mapped[str] = mapped_column(String(128), index=True)
    event: Mapped[str] = mapped_column(String(16))           # register | evaluate | activate | rollback | suspend
    version: Mapped[str] = mapped_column(String(32), default="")
    actor: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    prev_hash: Mapped[str] = mapped_column(String(64))
    record_hash: Mapped[str] = mapped_column(String(64), unique=True)


for _cls in (MLModelRow, MLEvaluationRow, MLEventRow):
    @event.listens_for(_cls, "before_update")
    @event.listens_for(_cls, "before_delete")
    def _append_only(*_):
        raise PermissionError("ML registry records are append-only")


def _event_hash(prev: str, model_key: str, ev: str, version: str, actor: str, reason: str, evidence: dict,
                ts: datetime) -> str:
    return _sha(prev + _canonical({"model_key": model_key, "event": ev, "version": version, "actor": actor,
                                   "reason": reason, "evidence": evidence, "ts": _iso(ts)}))


def promotion_inputs_ok(inputs: dict) -> bool:
    need = ("lookahead_passed", "sharpe", "profit_factor", "net_return", "net_return_2x_costs", "dsr", "bh_sharpe",
            "sma_sharpe", "exposure_matched_sharpe", "simpler")
    return isinstance(inputs, dict) and all(k in inputs for k in need)


def decide_promotion(inputs: dict, gates: dict, ml_cfg: dict) -> dict:
    """Pure function of stored evaluation inputs and the CURRENT thresholds (recomputed at every activation)."""
    hard = gates["hard"]
    margin = ml_cfg["promotion"]["min_sharpe_margin_vs_simpler"]
    v = inputs

    def ge(a, b):
        return a is not None and b is not None and a == a and b == b and a >= b      # NaN/None never pass
    checks = {
        "lookahead_free": bool(v["lookahead_passed"]),
        "min_oos_sharpe": ge(v["sharpe"], hard["min_oos_sharpe"]),
        "min_oos_profit_factor": ge(v["profit_factor"], hard["min_oos_profit_factor"]),
        "min_oos_net_return": ge(v["net_return"], hard["min_oos_net_return"]),
        "min_net_return_at_2x_costs": ge(v["net_return_2x_costs"], hard["min_net_return_at_2x_costs"]),
        "min_deflated_sharpe": ge(v["dsr"], hard["min_deflated_sharpe"]),
        "beats_buy_and_hold": ge(v["sharpe"], (v["bh_sharpe"] or 0) + margin),
        "beats_sma_200": ge(v["sharpe"], (v["sma_sharpe"] or 0) + margin),
        "beats_exposure_matched": ge(v["sharpe"], (v["exposure_matched_sharpe"] or 0) + margin),
    }
    for s, sr in (v.get("simpler") or {}).items():
        checks[f"beats_{s}"] = ge(v["sharpe"], (sr or 0) + margin)
    failed = [k for k, ok in checks.items() if not ok]
    return {"eligible": not failed, "checks": checks, "reasons": failed, "deflated_sharpe": v["dsr"],
            "note": "eligible means: may be adopted into the research registry; never a trading permission"}


class ModelRegistry:
    def __init__(self, root: Path, sf: sessionmaker[Session], config_dir: Path, verifier=None,
                 max_evaluation_age_days: float | None = None):
        self.root = Path(root)
        self.sf, self.config_dir, self.verifier = sf, Path(config_dir), verifier
        ml = load_yaml(self.config_dir / "ml.yaml")
        self.max_age = timedelta(days=float(max_evaluation_age_days if max_evaluation_age_days is not None
                                            else (ml.get("activation") or {}).get("max_evaluation_age_days", 30)))
        bind = sf.kw["bind"]
        Base.metadata.create_all(bind, tables=[MLModelRow.__table__, MLEvaluationRow.__table__, MLEventRow.__table__,
                                               NamedLockRow.__table__, ExperimentRow.__table__])
        install_append_only(bind, ["ml_models", "ml_evaluations", "ml_events"])

    # ---- controlled artifact store ------------------------------------------------------------------
    def _dir(self, model_key: str, version: str) -> Path:
        if not model_key or any(c in model_key for c in "/\\") or model_key.startswith(".") or \
                not version.isalnum():
            raise IntegrityError(f"illegal model key / version {model_key!r}/{version!r}")
        root = self.root.resolve()
        d = (self.root / model_key / version)
        if d.exists() and (d.is_symlink() or root not in d.resolve().parents):
            raise IntegrityError(f"{model_key}/{version}: artifact path escapes the controlled store")
        return d

    def _write_atomic(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
            dfd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def _read_artifact(self, model_key: str, version: str) -> bytes:
        p = self._dir(model_key, version) / "model.joblib"
        if p.is_symlink() or not p.is_file():
            raise IntegrityError(f"{model_key}/{version}: artifact missing or not a regular file")
        return p.read_bytes()

    # ---- event chain --------------------------------------------------------------------------------
    def _append(self, s: Session, model_key: str, ev: str, version: str, actor: str, reason: str,
                evidence: dict | None = None) -> MLEventRow:
        last = s.scalar(select(MLEventRow).where(MLEventRow.model_key == model_key)
                        .order_by(MLEventRow.seq.desc()).limit(1))
        prev = last.record_hash if last else GENESIS
        ts = utcnow()
        evidence = json.loads(_canonical(evidence or {}))
        row = MLEventRow(model_key=model_key, event=ev, version=version, actor=actor, reason=reason,
                         evidence=evidence, ts=ts, prev_hash=prev,
                         record_hash=_event_hash(prev, model_key, ev, version, actor, reason, evidence, ts))
        s.add(row)
        s.flush()
        return row

    def _events(self, s: Session, model_key: str) -> list[MLEventRow]:
        return list(s.scalars(select(MLEventRow).where(MLEventRow.model_key == model_key).order_by(MLEventRow.seq)))

    def events(self, model_key: str) -> list[dict]:
        with self.sf() as s:
            return [{"seq": e.seq, "ts": _iso(e.ts), "event": e.event, "version": e.version, "actor": e.actor,
                     "reason": e.reason, "evidence": e.evidence, "hash": e.record_hash}
                    for e in self._events(s, model_key)]

    @staticmethod
    def _verify_rows(rows: list[MLEventRow]) -> tuple[bool, int]:
        prev = GENESIS
        for e in rows:
            h = _event_hash(prev, e.model_key, e.event, e.version, e.actor, e.reason, e.evidence, e.ts)
            if e.prev_hash != prev or e.record_hash != h:
                return False, e.seq
            prev = e.record_hash
        return True, len(rows)

    def verify(self, model_key: str) -> tuple[bool, int]:
        """Recompute every event hash from its content and the previous hash."""
        with self.sf() as s:
            return self._verify_rows(self._events(s, model_key))

    # ---- storage ------------------------------------------------------------------------------------
    def register(self, model_key: str, model, manifest: dict, actor: str = "system") -> str:
        """Store the model (once). The version id covers the artifact and the TRAINING manifest only."""
        buf = io.BytesIO()
        joblib.dump(model, buf)
        blob = buf.getvalue()
        art = _sha(blob)
        man = json.loads(_canonical(manifest))
        version = _sha(art + _canonical(man))[:16]
        d = self._dir(model_key, version)
        with self.sf.begin() as s:
            lock(s, f"ml:{model_key}")
            row = s.scalar(select(MLModelRow).where(MLModelRow.model_key == model_key, MLModelRow.version == version))
            if row is not None:
                if row.artifact_sha256 != art:
                    raise IntegrityError(f"{model_key}/{version}: digest conflict")
                if not (d / "model.joblib").exists() or _sha(self._read_artifact(model_key, version)) != art:
                    self._write_atomic(d / "model.joblib", blob)      # repair a missing/corrupt copy from memory
                return version
            self._write_atomic(d / "model.joblib", blob)
            body = {**man, "model_key": model_key, "artifact_sha256": art, "version": version}
            self._write_atomic(d / "manifest.json", json.dumps(body, indent=2, default=str).encode())  # informative
            s.add(MLModelRow(model_key=model_key, version=version, artifact_sha256=art, manifest=man,
                             manifest_sha256=_sha(_canonical(man)), dataset_id=str(man.get("dataset_id", "")),
                             feature_version=str(man.get("feature_version", ""))))
            self._append(s, model_key, "register", version, actor, "trained and registered",
                         {"artifact_sha256": art})
        return version

    def record_evaluation(self, model_key: str, version: str, evaluation: dict, ledger_seqs: list[int] | None = None,
                          protocol_version: str = PROTOCOL_VERSION, actor: str = "system") -> int:
        body = _canonical(evaluation)
        with self.sf.begin() as s:
            lock(s, f"ml:{model_key}")
            m = s.scalar(select(MLModelRow).where(MLModelRow.model_key == model_key, MLModelRow.version == version))
            if m is None:
                raise IntegrityError(f"{model_key}/{version} is not registered")
            row = MLEvaluationRow(model_key=model_key, version=version, body=body, body_sha256=_sha(body),
                                  protocol_version=protocol_version,
                                  dataset_id=str(evaluation.get("dataset_id", m.dataset_id)),
                                  ledger_seqs=list(ledger_seqs or []))
            s.add(row)
            s.flush()
            self._append(s, model_key, "evaluate", version, actor, "evaluation recorded",
                         {"evaluation_id": row.id, "body_sha256": row.body_sha256})
            return row.id

    def latest_evaluation(self, model_key: str, version: str) -> dict | None:
        with self.sf() as s:
            r = s.scalar(select(MLEvaluationRow).where(MLEvaluationRow.model_key == model_key,
                                                       MLEvaluationRow.version == version)
                         .order_by(MLEvaluationRow.id.desc()).limit(1))
            return json.loads(r.body) if r else None

    def manifest(self, model_key: str, version: str) -> dict:
        with self.sf() as s:
            m = s.scalar(select(MLModelRow).where(MLModelRow.model_key == model_key, MLModelRow.version == version))
            if m is None:
                raise IntegrityError(f"{model_key}/{version} is not registered")
            return {**m.manifest, "model_key": model_key, "version": version, "artifact_sha256": m.artifact_sha256}

    def load(self, model_key: str, version: str):
        """Deserialise ONLY an artifact whose bytes match the digest in the trusted database record."""
        with self.sf() as s:
            m = s.scalar(select(MLModelRow).where(MLModelRow.model_key == model_key, MLModelRow.version == version))
        if m is None:
            raise IntegrityError(f"{model_key}/{version} is not registered in the trusted registry")
        blob = self._read_artifact(model_key, version)
        if _sha(blob) != m.artifact_sha256:
            raise IntegrityError(f"{model_key}/{version}: artifact hash mismatch, refusing to load")
        return joblib.load(io.BytesIO(blob))

    def versions(self, model_key: str) -> list[str]:
        with self.sf() as s:
            return list(s.scalars(select(MLModelRow.version).where(MLModelRow.model_key == model_key)
                                  .order_by(MLModelRow.id)))

    def keys(self) -> list[str]:
        with self.sf() as s:
            return sorted(set(s.scalars(select(MLModelRow.model_key))))

    # ---- evidence checks ------------------------------------------------------------------------------
    def _activation_evidence(self, s: Session, model_key: str, version: str, scope: str) -> dict:
        """Raise PromotionRefused / IntegrityError unless every piece of evidence verifies. Returns the binding."""
        from .features import FEATURE_VERSION
        ok, _ = self._verify_rows(self._events(s, model_key))
        if not ok:
            raise IntegrityError(f"{model_key}: event chain verification failed")
        m = s.scalar(select(MLModelRow).where(MLModelRow.model_key == model_key, MLModelRow.version == version))
        if m is None:
            raise PromotionRefused(f"{model_key}/{version} is not registered")
        if _sha(_canonical(m.manifest)) != m.manifest_sha256:
            raise IntegrityError(f"{model_key}/{version}: manifest digest mismatch")
        if _sha(self._read_artifact(model_key, version)) != m.artifact_sha256:
            raise IntegrityError(f"{model_key}/{version}: artifact digest mismatch")
        ml = load_yaml(self.config_dir / "ml.yaml")
        gates = load_yaml(self.config_dir / "validation.yaml")
        if str(m.feature_version) != str(FEATURE_VERSION):
            raise PromotionRefused(f"feature version {m.feature_version} != current {FEATURE_VERSION}")
        if str(m.manifest.get("ml_config_version")) != str(ml["version"]):
            raise PromotionRefused("trained under another ML protocol configuration version")
        ev = s.scalar(select(MLEvaluationRow).where(MLEvaluationRow.model_key == model_key,
                                                    MLEvaluationRow.version == version)
                      .order_by(MLEvaluationRow.id.desc()).limit(1))
        if ev is None:
            raise PromotionRefused(f"{model_key}/{version} has no evaluation")
        if _sha(ev.body) != ev.body_sha256:
            raise IntegrityError("evaluation digest mismatch")
        if ev.protocol_version != PROTOCOL_VERSION:
            raise PromotionRefused(f"evaluation protocol {ev.protocol_version} != {PROTOCOL_VERSION}")
        ts = ev.ts.replace(tzinfo=UTC) if ev.ts.tzinfo is None else ev.ts
        if datetime.now(UTC) - ts > self.max_age:
            raise PromotionRefused("latest evaluation is stale")
        if not m.dataset_id or ev.dataset_id != m.dataset_id:
            raise PromotionRefused("evaluation dataset differs from the training dataset")
        body = json.loads(ev.body)
        inputs = body.get("promotion_inputs")
        if not promotion_inputs_ok(inputs):
            raise PromotionRefused("evaluation lacks the inputs needed to recompute the promotion decision")
        decision = decide_promotion(inputs, gates, ml)
        if not decision["eligible"]:
            raise PromotionRefused(f"{model_key}/{version} fails the CURRENT promotion gates: {decision['reasons']}")
        if not ev.ledger_seqs:
            raise PromotionRefused("evaluation is not backed by experiment-ledger records")
        led_ok, _ = Registry(self.sf).verify_ledger(session=s)
        if not led_ok:
            raise IntegrityError("experiment ledger verification failed")
        rows = list(s.scalars(select(ExperimentRow).where(ExperimentRow.seq.in_(ev.ledger_seqs))))
        if len(rows) != len(set(ev.ledger_seqs)) or any(r.config_hash != version or r.dataset_id != m.dataset_id
                                                       for r in rows):
            raise PromotionRefused("referenced experiment-ledger records missing or bound to another model/dataset")
        if not any(r.kind == "ml_promotion_decision" for r in rows):
            raise PromotionRefused("no ledgered promotion decision for this version")
        return {"artifact_sha256": m.artifact_sha256, "manifest_sha256": m.manifest_sha256,
                "dataset_id": m.dataset_id, "feature_version": m.feature_version,
                "ml_config_version": ml["version"], "protocol_version": PROTOCOL_VERSION,
                "gates_version": gates.get("version"), "thresholds_sha256": _sha(_canonical(gates["hard"])),
                "evaluation_id": ev.id, "evaluation_sha256": ev.body_sha256, "ledger_seqs": sorted(ev.ledger_seqs),
                "scope": scope}

    # ---- lifecycle -------------------------------------------------------------------------------------
    def _active_stack(self, rows: list[MLEventRow]) -> list[str]:
        stack: list[str] = []
        for e in rows:
            if e.event == "activate":
                stack = [v for v in stack if v != e.version] + [e.version]
            elif e.event == "rollback":
                stack = list((e.evidence or {}).get("stack_after", []))     # chain-verified, explicit
            elif e.event == "suspend":
                stack.clear()
        return stack

    def active(self, model_key: str) -> str | None:
        """Active version, or None (also when the chain does not verify: fail closed -> no ML signal)."""
        with self.sf() as s:
            rows = self._events(s, model_key)
        if not self._verify_rows(rows)[0]:
            return None
        st = self._active_stack(rows)
        return st[-1] if st else None

    def activate(self, model_key: str, version: str, actor: str, reason: str, scope: str = "research",
                 owner_token: str | None = None) -> dict:
        if scope not in SCOPES:
            raise PromotionRefused(f"unknown scope {scope!r}")
        with self.sf.begin() as s:
            lock(s, f"ml:{model_key}")
            ev = self._activation_evidence(s, model_key, version, scope)
            if scope == "production":
                from ..validation.prospective import production_check
                ok, why = production_check(s, f"ml:{model_key}", artifact_sha256=ev["artifact_sha256"])
                if not ok:
                    raise PromotionRefused(f"production activation requires a prospective validation PASS of this "
                                           f"exact model artifact: {why}")
                if self.verifier is None or owner_token is None:
                    raise PromotionRefused("production activation requires a signed owner authorisation")
                self.verifier.verify(owner_token, "ml.activate_production",
                                     {"model_key": model_key, "version": version,
                                      "artifact_sha256": ev["artifact_sha256"]}, session=s)
            self._append(s, model_key, "activate", version, actor, reason, ev)
            return ev

    def rollback(self, model_key: str, actor: str, reason: str) -> str | None:
        """Return to the most recent previously active version that STILL passes every activation check; skip and
        record the others. No eligible target -> suspend (no active model -> NO TRADE)."""
        with self.sf.begin() as s:
            lock(s, f"ml:{model_key}")
            rows = self._events(s, model_key)
            if not self._verify_rows(rows)[0]:
                self._append(s, model_key, "suspend", "", actor, f"{reason}; event chain broken")
                return None
            stack = self._active_stack(rows)
            if not stack:
                raise ValueError(f"{model_key}: nothing active to roll back")
            current, candidates = stack[-1], list(reversed(stack[:-1]))
            skipped: dict[str, str] = {}
            for v in candidates:
                if v == current or v in skipped:
                    continue
                try:
                    ev = self._activation_evidence(s, model_key, v, "research")
                except (PromotionRefused, IntegrityError, OSError) as exc:
                    skipped[v] = str(exc)
                    continue
                after = stack[:stack.index(v)] + [v]
                self._append(s, model_key, "rollback", v, actor, reason,
                             {**ev, "from": current, "skip_reasons": skipped,
                              "stack_after": [x for x in after if x not in skipped]})
                return v
            self._append(s, model_key, "suspend", "", actor,
                         f"{reason}; no eligible rollback target -> NO TRADE",
                         {"from": current, "skip_reasons": skipped})
            return None

    def suspend(self, model_key: str, actor: str, reason: str) -> None:
        with self.sf.begin() as s:
            lock(s, f"ml:{model_key}")
            self._append(s, model_key, "suspend", "", actor, reason)


def open_registry(settings, verifier=None) -> ModelRegistry:
    from ..registry.db import make_session_factory
    from ..security.owner_auth import OwnerVerifier
    sf = make_session_factory(settings.database_url)
    return ModelRegistry(settings.data_dir / "models", sf, settings.config_dir,
                         verifier or OwnerVerifier(settings.config_dir, sf))


__all__ = ["ModelRegistry", "PromotionRefused", "IntegrityError", "decide_promotion", "open_registry",
           "PROTOCOL_VERSION", "SAIntegrityError"]
