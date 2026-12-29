"""Import every module that declares ORM tables, so `Base.metadata` describes the COMPLETE schema.

Used by the Alembic environment (autogenerate / drift checks) and by `aiq db` commands."""
from __future__ import annotations

import importlib

MODEL_MODULES = (
    "aiq.registry.db", "aiq.orchestration.task_store", "aiq.orchestration.orchestrator", "aiq.agents.llm",
    "aiq.agents.tool_gateway", "aiq.research.loop", "aiq.research.memory", "aiq.research.sources",
    "aiq.research.ai_engine", "aiq.execution.locks", "aiq.execution.service", "aiq.execution.paper_venue",
    "aiq.execution.paper_engine", "aiq.portfolio.tracker", "aiq.risk.persistence", "aiq.risk.autonomy",
    "aiq.security.owner_auth", "aiq.validation.evidence", "aiq.machine_learning.registry",
    "aiq.research.adoption", "aiq.api.auth", "aiq.intelligence.models", "aiq.research.provenance",
    "aiq.validation.prospective", "aiq.notifications", "aiq.portfolio.champion_challenger",
    "aiq.monitoring.degradation", "aiq.monitoring.guardian", "aiq.dr", "aiq.portfolio.holding",
)


def load_all_models():
    for m in MODEL_MODULES:
        try:
            importlib.import_module(m)
        except ModuleNotFoundError as exc:      # optional module not present in this version
            if not exc.name or not m.startswith(exc.name):
                raise
    from .registry.db import Base
    return Base.metadata
