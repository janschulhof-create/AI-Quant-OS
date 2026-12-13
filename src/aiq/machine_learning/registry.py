"""Model versioning, promotion gate and rollback.

Layout: <root>/<model_key>/<version>/{model.joblib, manifest.json} plus <root>/<model_key>/events.jsonl, an
append-only, hash-chained log of register / activate / rollback / suspend events. The ACTIVE version is derived
from the log (no mutable pointer file), so it cannot be changed without leaving a verifiable trace.

* version id = sha256 of the serialised model + canonical TRAINING manifest (content-addressed; reproducible
  training gives the same id; evaluations are stored next to it and never change the id),
* `load` verifies the artifact hash before deserialising (only artifacts this registry wrote are ever loaded),
* `activate` refuses a version whose LATEST evaluation does not record a passed promotion decision (§9: "promoted only if it
  demonstrates meaningful incremental value against simpler baselines after costs"),
* `rollback` re-activates the previously active version, or deactivates when there is none (fail closed: no
  model -> no ML signal)."""
from __future__ import annotations

import hashlib
import io
import json
from datetime import UTC, datetime
from pathlib import Path

import joblib

GENESIS = "0" * 64


class PromotionRefused(PermissionError):
    pass


class IntegrityError(RuntimeError):
    pass


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


class ModelRegistry:
    def __init__(self, root: Path):
        self.root = Path(root)

    # ---- storage -----------------------------------------------------------------------------
    def register(self, model_key: str, model, manifest: dict, evaluation: dict | None = None) -> str:
        """Store the model (once) and, if given, append an evaluation. The version id covers the artifact and the
        TRAINING manifest only, so re-evaluating the same model (e.g. with a stricter multiple-testing context) keeps
        its id; every evaluation is kept, the latest one governs promotion."""
        buf = io.BytesIO()
        joblib.dump(model, buf)
        blob = buf.getvalue()
        art_hash = hashlib.sha256(blob).hexdigest()
        version = hashlib.sha256((art_hash + _canonical(manifest)).encode()).hexdigest()[:16]
        d = self.root / model_key / version
        if not (d / "manifest.json").exists():
            d.mkdir(parents=True, exist_ok=True)
            (d / "model.joblib").write_bytes(blob)
            body = {**manifest, "model_key": model_key, "artifact_sha256": art_hash, "version": version}
            (d / "manifest.json").write_text(json.dumps(body, indent=2, default=str))
            self._append(model_key, "register", version, "system", "trained and registered")
        if evaluation is not None:
            self.record_evaluation(model_key, version, evaluation)
        return version

    def record_evaluation(self, model_key: str, version: str, evaluation: dict) -> None:
        d = self.root / model_key / version / "evaluations"
        d.mkdir(parents=True, exist_ok=True)
        body = json.dumps(evaluation, indent=2, default=str)
        n = len(list(d.glob("*.json")))
        (d / f"{n:04d}.json").write_text(body)
        self._append(model_key, "evaluate", version, "system",
                     "evaluation " + hashlib.sha256(body.encode()).hexdigest()[:16])

    def latest_evaluation(self, model_key: str, version: str) -> dict | None:
        files = sorted((self.root / model_key / version / "evaluations").glob("*.json"))
        return json.loads(files[-1].read_text()) if files else None

    def manifest(self, model_key: str, version: str) -> dict:
        return json.loads((self.root / model_key / version / "manifest.json").read_text())

    def load(self, model_key: str, version: str):
        man = self.manifest(model_key, version)
        blob = (self.root / model_key / version / "model.joblib").read_bytes()
        if hashlib.sha256(blob).hexdigest() != man["artifact_sha256"]:
            raise IntegrityError(f"{model_key}/{version}: artifact hash mismatch, refusing to load")
        return joblib.load(io.BytesIO(blob))

    def versions(self, model_key: str) -> list[str]:
        return [e["version"] for e in self.events(model_key) if e["event"] == "register"]

    def keys(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir() if (p / "events.jsonl").exists()) if self.root.exists() else []

    # ---- lifecycle ---------------------------------------------------------------------------
    def active(self, model_key: str) -> str | None:
        return self._active_stack(model_key)[-1] if self._active_stack(model_key) else None

    def activate(self, model_key: str, version: str, actor: str, reason: str) -> None:
        promo = (self.latest_evaluation(model_key, version) or {}).get("promotion") or {}
        if not promo.get("eligible"):
            raise PromotionRefused(f"{model_key}/{version} has no passed promotion decision in its latest "
                                   f"evaluation: {promo.get('reasons', 'not evaluated')}")
        self._append(model_key, "activate", version, actor, reason)

    def rollback(self, model_key: str, actor: str, reason: str) -> str | None:
        stack = self._active_stack(model_key)
        if not stack:
            raise ValueError(f"{model_key}: nothing active to roll back")
        target = stack[-2] if len(stack) > 1 else None
        self._append(model_key, "rollback", target or "", actor, reason)
        return target

    def suspend(self, model_key: str, actor: str, reason: str) -> None:
        self._append(model_key, "suspend", "", actor, reason)

    def _active_stack(self, model_key: str) -> list[str]:
        stack: list[str] = []
        for e in self.events(model_key):
            if e["event"] == "activate":
                stack.append(e["version"])
            elif e["event"] == "rollback":
                if stack:
                    stack.pop()
            elif e["event"] == "suspend":
                stack.clear()
        return stack

    # ---- hash-chained event log --------------------------------------------------------------
    def events(self, model_key: str) -> list[dict]:
        p = self.root / model_key / "events.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []

    def _append(self, model_key: str, event: str, version: str, actor: str, reason: str) -> None:
        ev = self.events(model_key)
        prev = ev[-1]["hash"] if ev else GENESIS
        rec = {"seq": len(ev), "ts": datetime.now(UTC).isoformat(), "event": event, "version": version,
               "actor": actor, "reason": reason, "prev": prev}
        rec["hash"] = hashlib.sha256((prev + _canonical(rec)).encode()).hexdigest()
        p = self.root / model_key / "events.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")

    def verify(self, model_key: str) -> tuple[bool, int]:
        prev = GENESIS
        ev = self.events(model_key)
        for e in ev:
            body = {k: v for k, v in e.items() if k != "hash"}
            if e["prev"] != prev or hashlib.sha256((prev + _canonical(body)).encode()).hexdigest() != e["hash"]:
                return False, e["seq"]
            prev = e["hash"]
        return True, len(ev)
