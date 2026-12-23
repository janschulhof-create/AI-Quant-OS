"""Automatic strategy replacement (§26), paper roles only.

When a slot's paper champion is suspended (degradation, hard auditor limits, failed re-validation), the slot is
VACATED at once (`vacate_champion`), so it no longer blocks new candidates and the champion stops counting as the
slot's strategy of record. The steward (scheduled `strategy_replacement`, daily) then:

1. retires PAPER suspensions by the performance auditor that the owner has not reversed within
   `retire_suspended_after_days` (SUSPENDED is a review state, not a parking place; a retired strategy can never be
   reinstated). Risk-guardian / owner suspensions and suspensions out of live-path states are never retired here;
2. a vacated slot whose former strategy the owner reinstated to PAPER_TRADING gets it back as champion (never a
   second, uncontested paper strategy on the symbol). `reinstate` (owner-signed, `aiq reinstate`) claims the slot
   itself and refuses when it is taken; the paper engine then opens a new forward period from zero;
3. fills every vacated slot without an open contest with the best remaining candidate for that symbol: a
   VALIDATED strategy with an APPROVED_FOR_PAPER verdict and an unspent one-time holdout check, offered through the
   SAME path as a new candidate (`ResearchLoop.offer_for_paper`: deterministic promotion gate, one-time ledgered
   holdout confirmation, re-check before the transition, the empty slot claimed under its lock). At most
   `max_attempts_per_slot` candidates per slot and run. A slot with an open contest is filled by the contest itself
   (ABORTED -> the challenger still in paper holds the slot). No candidate -> the slot stays empty: NO TRADE is a
   valid outcome.

Nothing here can move a strategy to a live state, change capital, risk limits, validation thresholds or
permissions. Lifecycle targets used: RETIRED (actor performance_auditor) and, through the unchanged promotion
path, PAPER_TRADING (actor critic)."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from ..execution.locks import lock
from ..registry.db import HoldoutAccessRow, StrategyRow, StrategyVersionRow, TransitionRow
from ..registry.lifecycle import Actor, State

VACATED = "champion_vacated"
REPLACED = "replacement_promoted"


class ReinstatementRefused(PermissionError):
    pass


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def vacate_champion(sf, strategy_id: str, reason: str, evidence: dict | None = None) -> str | None:
    """Remove `strategy_id` as champion of its slot (if it is one); returns the slot. Idempotent."""
    from ..research.loop import ChampionEventRow, ChampionRow
    with sf() as s:
        row = s.scalar(select(ChampionRow).where(ChampionRow.strategy_id == strategy_id))
        slot = row.slot if row is not None else None
    if slot is None:
        return None
    with sf.begin() as s:
        lock(s, f"champion_challenger:{slot}")       # same lock as contest decisions on this slot
        row = s.get(ChampionRow, slot)
        if row is None or row.strategy_id != strategy_id:
            return None
        s.delete(row)
        s.add(ChampionEventRow(slot=slot, event=VACATED, strategy_id=strategy_id,
                               detail=json.loads(json.dumps({"reason": reason[:500], **(evidence or {})},
                                                            default=str))))
    return slot


class SlotSteward:
    def __init__(self, loop, config_dir, clock=lambda: datetime.now(UTC)):
        self.loop, self.reg, self.sf, self.config_dir, self.clock = loop, loop.reg, loop.sf, config_dir, clock

    def policy(self):
        from ..monitoring.degradation import load_config
        return load_config(self.config_dir).replacement

    # ---- 1. retire stale suspensions -----------------------------------------------------------------------
    def retire_stale(self, now: datetime, after_days: int) -> dict:
        """Retire only PAPER suspensions by the performance auditor (degradation / hard auditor limits / failed
        re-validation). Risk-guardian and owner suspensions, and any suspension out of a live-path state, are
        operational or owner matters and are never retired here."""
        with self.sf() as s:
            suspended = [r.id for r in s.scalars(select(StrategyRow).where(
                StrategyRow.state == State.SUSPENDED.value))]
        out: dict = {"retired": [], "errors": []}
        for sid in suspended:
            try:
                with self.sf() as s:
                    t = s.scalars(select(TransitionRow).where(TransitionRow.strategy_id == sid,
                                                              TransitionRow.to_state == State.SUSPENDED.value)
                                  .order_by(TransitionRow.id.desc())).first()
                if t is None or t.actor != Actor.AUDITOR.value or t.from_state != State.PAPER_TRADING.value:
                    continue
                since = _aware(t.ts)
                if now - since < timedelta(days=after_days):
                    continue
                self.reg.transition(sid, State.RETIRED, Actor.AUDITOR,
                                    f"paper suspension since {since.isoformat()} not reinstated within {after_days} "
                                    "days", {"suspended_since": since.isoformat(), "retire_after_days": after_days,
                                             "suspension_reason": t.reason[:500]})
                vacate_champion(self.sf, sid, "retired after suspension")
                out["retired"].append(sid)
            except Exception as exc:  # noqa: BLE001 - one strategy never blocks the others
                out["errors"].append({"strategy_id": sid, "error": f"{type(exc).__name__}: {exc}"[:300]})
        return out

    def release_orphaned_slots(self, now: datetime) -> list[str]:
        """Free slots claimed for a strategy that never started trading (crash between claiming the slot and the
        transition) or whose champion ended for good. A champion suspended AFTER it took the slot (risk guardian,
        owner) keeps it. A claim younger than an hour may still be in progress."""
        from ..research.loop import ChampionEventRow, ChampionRow
        with self.sf() as s:
            slots = [r.slot for r in s.scalars(select(ChampionRow).order_by(ChampionRow.slot))]
        out = []
        for slot in slots:
            with self.sf.begin() as s:
                lock(s, f"champion_challenger:{slot}")
                champ = s.get(ChampionRow, slot)
                if champ is None or now - _aware(champ.since) <= timedelta(hours=1):
                    continue
                st = s.get(StrategyRow, champ.strategy_id, with_for_update=True)   # no transition meanwhile
                ended = st is not None and st.state in (State.RETIRED.value, State.REJECTED.value)
                if not ended:
                    if st is None or st.state != State.SUSPENDED.value:
                        continue
                    suspended = s.scalars(select(TransitionRow).where(
                        TransitionRow.strategy_id == st.id, TransitionRow.to_state == State.SUSPENDED.value)
                        .order_by(TransitionRow.id.desc())).first()
                    if suspended is None or _aware(suspended.ts) >= _aware(champ.since):
                        continue
                s.add(ChampionEventRow(slot=slot, event=VACATED, strategy_id=champ.strategy_id,
                                       detail={"reason": "slot claimed by a strategy that is not trading"}))
                s.delete(champ)
                out.append(slot)
        return out

    # ---- owner reinstatement -------------------------------------------------------------------------------
    def enrolled_version(self, strategy_id: str) -> int | None:
        """Registry version of the frozen paper configuration (None: this configuration was never versioned)."""
        from ..execution.paper_engine import PaperEnrollmentRow
        with self.sf() as s:
            enr = s.get(PaperEnrollmentRow, strategy_id)
            return None if enr is None else s.scalar(select(StrategyVersionRow.id).where(
                StrategyVersionRow.strategy_id == strategy_id, StrategyVersionRow.config_hash == enr.config_hash))

    def reinstate(self, strategy_id: str, owner_token: str, verifier, reason: str,
                  version_id: int | None = None) -> dict:
        """Owner-signed SUSPENDED -> PAPER_TRADING. Claims the free slot first (like a promotion) and releases it if
        the transition is refused. The paper engine closes what is left of the old position, then starts a new
        forward period and a new prospective registration."""
        from ..execution.paper_engine import PaperEnrollmentRow
        from ..registry.db import Registry
        from ..research.loop import ChampionEventRow, ChampionRow
        with self.sf() as s:
            row, enr = s.get(StrategyRow, strategy_id), s.get(PaperEnrollmentRow, strategy_id)
            n_paper = len(list(s.scalars(select(StrategyRow.id).where(
                StrategyRow.state == State.PAPER_TRADING.value))))
        if row is None or row.state != State.SUSPENDED.value:
            raise ReinstatementRefused(f"{strategy_id} is not SUSPENDED")
        if enr is None:
            raise ReinstatementRefused(f"{strategy_id} has no paper enrolment to reinstate")
        expected = self.enrolled_version(strategy_id)
        if version_id != expected:
            raise ReinstatementRefused(f"the frozen paper configuration is registry version {expected}, "
                                       f"not {version_id}")
        limit = self.loop.promotion_gate.policy.max_paper_strategies
        if n_paper >= limit:
            raise ReinstatementRefused(f"{n_paper} strategies already in PAPER_TRADING (max {limit})")
        slot = enr.symbol
        if self.loop.champion_challenger.open_contest(slot) is not None:
            raise ReinstatementRefused(f"slot {slot} has an open contest")
        others = [x for x in self.paper_strategies(slot) if x != strategy_id]
        with self.sf.begin() as s:
            lock(s, f"champion_challenger:{slot}")
            champ = s.get(ChampionRow, slot)
            if others or (champ is not None and champ.strategy_id != strategy_id):
                raise ReinstatementRefused(f"slot {slot} is held by {champ.strategy_id if champ else others[0]}")
            claimed = champ is None
            if claimed:
                s.add(ChampionRow(slot=slot, strategy_id=strategy_id, oos_sharpe=self._oos(strategy_id),
                                  since=self.clock()))
        try:
            Registry(self.sf, verifier=verifier).transition(strategy_id, State.PAPER_TRADING, Actor.OWNER, reason,
                                                            version_id=version_id, owner_token=owner_token)
        except Exception:
            if claimed:
                with self.sf.begin() as s:
                    lock(s, f"champion_challenger:{slot}")
                    champ, st = s.get(ChampionRow, slot), s.get(StrategyRow, strategy_id)
                    if champ is not None and champ.strategy_id == strategy_id \
                            and st.state != State.PAPER_TRADING.value:      # a parallel valid call may have won
                        s.delete(champ)
            raise
        with self.sf.begin() as s:
            s.add(ChampionEventRow(slot=slot, event="champion_reinstated", strategy_id=strategy_id,
                                   detail={"reason": reason[:500]}))
        return {"strategy_id": strategy_id, "state": State.PAPER_TRADING.value, "slot": slot,
                "next": "the next paper step opens a new forward period; prospective validation restarts from zero"}

    # ---- 2. fill vacated slots -----------------------------------------------------------------------------
    def vacant_slots(self) -> list[str]:
        """Slots that lost their champion (vacated) and have none now. Slots that never had one are filled by the
        research cycle when a candidate is approved."""
        from ..research.loop import ChampionEventRow, ChampionRow
        with self.sf() as s:
            had = {e.slot for e in s.scalars(select(ChampionEventRow).where(
                ChampionEventRow.event.in_([VACATED, "champion_suspended"])))}
            held = {r.slot for r in s.scalars(select(ChampionRow))}
        return sorted(had - held)

    def candidates(self, slot: str) -> list[dict]:
        from ..research.spec import StrategySpec
        out = []
        for c in self.loop._candidates(verdict="APPROVED_FOR_PAPER"):
            try:
                if StrategySpec(**c["spec"]).symbol != slot:
                    continue
            except Exception:  # noqa: BLE001 - an unreadable spec is never offered
                continue
            m = c.get("metrics") or {}
            if not isinstance(m.get("oos_sharpe"), int | float) or not isinstance(m.get("params"), dict):
                continue
            with self.sf() as s:
                row = s.get(StrategyRow, c["strategy_id"])
                if row is None or row.state != State.VALIDATED.value:
                    continue
                # a candidate whose one-time holdout check is spent can never be promoted: never offer it
                if s.scalar(select(HoldoutAccessRow).where(HoldoutAccessRow.strategy_id == c["strategy_id"])):
                    continue
            out.append(c)
        # best validated evidence first; strategy id as deterministic tie-break
        return sorted(out, key=lambda c: (-float(c["metrics"]["oos_sharpe"]), c["strategy_id"]))

    def _oos(self, sid: str) -> float:
        vals = [float(c["metrics"]["oos_sharpe"]) for c in self.loop._candidates(strategy_id=sid)
                if isinstance((c.get("metrics") or {}).get("oos_sharpe"), int | float)]
        return min(vals) if vals else 0.0

    def paper_strategies(self, slot: str) -> list[str]:
        """PAPER_TRADING strategies on this symbol (a vacated slot has none unless one was reinstated)."""
        from ..research.spec import StrategySpec
        with self.sf() as s:
            paper = [r.id for r in s.scalars(select(StrategyRow).where(StrategyRow.state == State.PAPER_TRADING.value)
                                             .order_by(StrategyRow.id))]
        out = []
        for sid in paper:
            for c in self.loop._candidates(strategy_id=sid):
                try:
                    if StrategySpec(**c["spec"]).symbol == slot:
                        out.append(sid)
                        break
                except Exception:  # noqa: BLE001
                    continue
        return out

    def fill(self, slot: str, max_attempts: int) -> dict:
        from ..research.loop import ChampionEventRow, ChampionRow
        try:
            if self.loop.champion_challenger.open_contest(slot) is not None:
                return {"slot": slot, "result": "contest_open", "note": "the open contest decides the slot"}
        except Exception as exc:  # noqa: BLE001 - unreadable contest tables: do not offer anything
            return {"slot": slot, "result": "contest_unavailable", "error": f"{type(exc).__name__}: {exc}"[:300]}
        uncontested = self.paper_strategies(slot)
        if uncontested:   # e.g. reinstated by the owner after a suspension: it holds the slot, no second strategy
            sid = uncontested[0]
            with self.sf.begin() as s:
                lock(s, f"champion_challenger:{slot}")
                if s.get(ChampionRow, slot) is None:
                    s.add(ChampionRow(slot=slot, strategy_id=sid, oos_sharpe=self._oos(sid), since=self.clock()))
                    s.add(ChampionEventRow(slot=slot, event="champion_reinstated", strategy_id=sid, detail={}))
            return {"slot": slot, "result": "paper_strategy_reinstated", "champion": sid}
        tried = []
        for c in self.candidates(slot)[:max_attempts]:
            ev = self.loop.offer_for_paper(c)
            tried.append({"strategy_id": c["strategy_id"], "event": ev.get("event")})
            with self.sf() as s:
                row = s.get(ChampionRow, slot)
                now_champion = row.strategy_id if row is not None else None
            if now_champion == c["strategy_id"]:
                with self.sf.begin() as s:
                    s.add(ChampionEventRow(slot=slot, event=REPLACED, strategy_id=c["strategy_id"],
                                           detail={"tried": tried}))
                return {"slot": slot, "result": "replaced", "champion": c["strategy_id"], "tried": tried}
        return {"slot": slot, "result": "no_eligible_candidate" if not tried else "no_candidate_passed",
                "tried": tried, "system_output": "NO TRADE"}

    def run(self, now: datetime | None = None) -> dict:
        now = now or self.clock()
        pol = self.policy()
        ret = self.retire_stale(now, pol.retire_suspended_after_days)
        slots: list[dict] = []
        try:
            released = self.release_orphaned_slots(now)
        except Exception as exc:  # noqa: BLE001 - never blocks filling the vacated slots
            released = []
            slots.append({"slot": None, "result": "error", "error": f"{type(exc).__name__}: {exc}"[:300]})
        for slot in self.vacant_slots():
            try:
                slots.append(self.fill(slot, pol.max_attempts_per_slot))
            except Exception as exc:  # noqa: BLE001 - one slot never blocks the others
                slots.append({"slot": slot, "result": "error", "error": f"{type(exc).__name__}: {exc}"[:300]})
        return {"ts": now.isoformat(), "retired": ret["retired"], "retire_errors": ret["errors"],
                "released": released, "slots": slots}
