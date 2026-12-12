from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..registry.db import Registry
from ..registry.lifecycle import Actor


class HoldoutLocked(PermissionError):
    pass


@dataclass(frozen=True)
class Window:
    start: pd.Timestamp
    end: pd.Timestamp | None


def _ts(x) -> pd.Timestamp | None:
    return None if x is None else pd.Timestamp(x, tz="UTC")


class ResearchSplits:
    def __init__(self, cfg: dict):
        self.windows = {k: Window(_ts(v["start"]), _ts(v.get("end"))) for k, v in cfg["splits"].items()}
        names = list(self.windows)
        for a, b in zip(names, names[1:], strict=False):
            if self.windows[a].end is None or self.windows[a].end >= self.windows[b].start:
                raise ValueError("splits must be chronological and non-overlapping")

    def history_until(self, df: pd.DataFrame, split: str, *, registry: Registry | None = None,
                      strategy_id: str = "", config_hash: str = "", actor: Actor | None = None,
                      purpose: str = "", dataset_key: str = "") -> tuple[pd.DataFrame, Window]:
        """Return data truncated at the split end (nothing later is ever visible) plus the evaluation window.

        The holdout can only be opened with a ledger entry; every access is recorded and counted."""
        w = self.windows[split]
        if split == "holdout":
            if registry is None or actor is None or not purpose:
                raise HoldoutLocked("holdout access requires registry, actor and purpose (ledgered)")
            if actor not in (Actor.CRITIC, Actor.OWNER):
                raise HoldoutLocked(f"actor {actor} may not access the holdout")
            registry.record_holdout_access(dataset_key, strategy_id, config_hash, actor, purpose)
        hist = df if w.end is None else df[df.index <= w.end]
        return hist, w
