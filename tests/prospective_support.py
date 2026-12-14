"""SYNTHETIC test fixture: a prospective validation PASS record, for tests of components DOWNSTREAM of prospective
validation (lifecycle, Full Autonomy Mode, ML activation). It is not evidence of anything; the validation itself is
tested in tests/unit/test_prospective_validation.py."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from aiq.config import REPO_ROOT
from aiq.validation.prospective import (
    PASS,
    ProspectiveDecisionRow,
    ProspectiveRegistrationRow,
    canonical_digest,
    freeze_manifest,
)


def record_prospective_pass(sf, strategy_id: str, *, model_artifacts: dict | None = None, kind: str = "deterministic",
                            config_hash: str | None = None,
                            version: int = 1,
                            timeframe: str = "1d") -> int:
    now = datetime.now(UTC)
    manifest = freeze_manifest(strategy_id=strategy_id, kind=kind, timeframe=timeframe, code_digest="f" * 64,
                               features={"fixture": "SYNTHETIC test fixture"}, params={},
                               config_dir=REPO_ROOT / "config", model_artifacts=model_artifacts,
                               config_hash=config_hash)
    with sf.begin() as s:
        reg = ProspectiveRegistrationRow(strategy_id=strategy_id, version=version, kind=kind, timeframe=timeframe,
                                         manifest=manifest, manifest_digest=canonical_digest(manifest),
                                         protocol_version=1, frozen_at=now - timedelta(days=400),
                                         start=now - timedelta(days=399), recorded_at=now - timedelta(days=400),
                                         family_index=1, alpha_budget=0.05, clock_simulated=False)
        s.add(reg)
        s.flush()
        s.add(ProspectiveDecisionRow(registration_id=reg.id, look=2, ts=now, status=PASS, alpha=0.05 / 3,
                                     detail={"fixture": "SYNTHETIC test fixture"}))
        return reg.id
