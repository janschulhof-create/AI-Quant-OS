"""Strategy lifecycle state machine. Transitions are explicit, actor-checked and always logged."""
from __future__ import annotations

from enum import StrEnum


class State(StrEnum):
    DISCOVERED = "DISCOVERED"
    SPECIFIED = "SPECIFIED"
    IMPLEMENTED = "IMPLEMENTED"
    BACKTESTED = "BACKTESTED"
    VALIDATED = "VALIDATED"
    PAPER_TRADING = "PAPER_TRADING"
    LIVE_CANDIDATE = "LIVE_CANDIDATE"
    LIVE_APPROVED = "LIVE_APPROVED"
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    RETIRED = "RETIRED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


class Actor(StrEnum):
    RESEARCH = "research"          # research agents / pipelines
    CRITIC = "critic"              # independent deterministic validation
    PAPER = "paper_trading"        # paper trading service
    AUDITOR = "performance_auditor"
    RISK = "risk_guardian"
    OWNER = "owner"                # human owner; the ONLY actor that can approve live


S = State
ALLOWED: dict[State, set[State]] = {
    S.DISCOVERED: {S.SPECIFIED, S.REJECTED, S.FAILED},
    S.SPECIFIED: {S.IMPLEMENTED, S.REJECTED, S.FAILED},
    S.IMPLEMENTED: {S.BACKTESTED, S.REJECTED, S.FAILED},
    S.BACKTESTED: {S.VALIDATED, S.REJECTED, S.FAILED},
    S.VALIDATED: {S.PAPER_TRADING, S.REJECTED, S.RETIRED},
    S.PAPER_TRADING: {S.LIVE_CANDIDATE, S.SUSPENDED, S.REJECTED, S.RETIRED},
    S.LIVE_CANDIDATE: {S.LIVE_APPROVED, S.PAPER_TRADING, S.REJECTED, S.RETIRED},
    S.LIVE_APPROVED: {S.ACTIVE, S.SUSPENDED, S.RETIRED},
    S.ACTIVE: {S.SUSPENDED, S.RETIRED},
    S.SUSPENDED: {S.PAPER_TRADING, S.RETIRED},
    S.RETIRED: set(),
    S.REJECTED: set(),
    S.FAILED: set(),
}

# Which actors may move a strategy INTO a given state.
ACTOR_PERMISSIONS: dict[State, set[Actor]] = {
    S.SPECIFIED: {Actor.RESEARCH}, S.IMPLEMENTED: {Actor.RESEARCH}, S.BACKTESTED: {Actor.RESEARCH},
    S.VALIDATED: {Actor.CRITIC},
    S.PAPER_TRADING: {Actor.CRITIC, Actor.OWNER},
    S.LIVE_CANDIDATE: {Actor.AUDITOR, Actor.OWNER},
    S.LIVE_APPROVED: {Actor.OWNER},
    S.ACTIVE: {Actor.OWNER},
    S.SUSPENDED: {Actor.AUDITOR, Actor.RISK, Actor.OWNER},
    S.RETIRED: {Actor.AUDITOR, Actor.OWNER},
    S.REJECTED: {Actor.CRITIC, Actor.RESEARCH, Actor.OWNER, Actor.AUDITOR},
    S.FAILED: {Actor.RESEARCH, Actor.CRITIC},
}


class TransitionError(PermissionError):
    pass


def check_transition(current: State, target: State, actor: Actor) -> None:
    if target not in ALLOWED[current]:
        raise TransitionError(f"illegal transition {current} -> {target}")
    if actor not in ACTOR_PERMISSIONS.get(target, set()):
        raise TransitionError(f"actor {actor} may not move a strategy to {target}")
