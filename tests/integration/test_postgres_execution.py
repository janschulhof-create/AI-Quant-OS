"""PostgreSQL concurrency and crash-recovery tests for the paper execution stack (audit finding P1-6).

Every worker uses its OWN SQLAlchemy engine (separate connections, like separate processes). Each test uses a
fresh account id so tests are independent on a shared database. SYNTHETIC prices (software tests only).
Run with AIQ_TEST_DATABASE_URL=postgresql+psycopg://... (skipped otherwise)."""
from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from aiq.config import load_yaml
from aiq.execution.models import Bar, OrderRequest, OrderType, client_order_id, load_markets
from aiq.execution.paper_engine import ensure_paper_schema
from aiq.execution.paper_venue import FaultPlan, PaperVenue, VenueFillRow, VenueOrderRow
from aiq.execution.service import ExecOrderRow, ExecutionService
from aiq.portfolio.tracker import ExecFillRow, PortfolioTracker
from aiq.registry.db import make_session_factory
from aiq.risk.engine import MarketState, Mode, OrderIntent, RiskEngine, RiskLimits
from aiq.risk.persistence import PersistentKillSwitch
from tests.conftest import REPO

pytestmark = pytest.mark.postgres
T0 = datetime(2026, 1, 1, 10, tzinfo=UTC)
PX = {"BTCUSDT": 100.0}
RULES, _ = load_markets(REPO / "config" / "markets" / "binance_spot.yaml")
LIMITS = RiskLimits(**load_yaml(REPO / "config" / "risk" / "limits.v1.yaml"))


class Worker:
    """One independent process-like worker: own engine/connection pool, own service objects, same account."""

    def __init__(self, url: str, account: str, faults: FaultPlan | None = None):
        self.sf = make_session_factory(url)
        ensure_paper_schema(self.sf)   # fails closed on a pre-hardening schema
        self.venue = PaperVenue(self.sf, RULES, account=account, faults=faults or FaultPlan(),
                                orders_per_second=1e6)
        self.tracker = PortfolioTracker(self.sf, account, 100_000.0)
        self.kill = PersistentKillSwitch(self.sf, scope=f"paper:{account}")
        self.risk = RiskEngine(LIMITS, kill_switch=self.kill, live_enabled=False)
        self.svc = ExecutionService(self.sf, self.venue, self.risk, self.tracker, account=account,
                                    sleeper=lambda s: None, client_orders_per_second=1e6)

    def buy(self, key: str, qty: float, stop: float = 99.9, sid: str = "s1", now=T0):
        it = OrderIntent(client_order_id="assigned-by-service", strategy_id=sid, strategy_version=1,
                         environment="paper", symbol="BTCUSDT", side="buy", quantity=qty, timeframe="1h")
        return self.svc.submit(it, PX, MarketState(last_bar_close_time={"BTCUSDT": now - timedelta(minutes=5)}),
                               now, decision_key=key, attached_stop_price=stop)


def bar(i, o=100.0, low=99.95, qv=1e9):
    ts = T0 + timedelta(hours=i)
    return Bar(symbol="BTCUSDT", timeframe="1h", ts=ts, close_time=ts + timedelta(hours=1), open=o, high=o + 1,
               low=low, close=o, quote_volume=qv)


@pytest.fixture
def acct(pg_url):
    account = f"pg-{uuid.uuid4().hex[:10]}"
    w = Worker(pg_url, account)       # creates the schema once before threads start
    w.venue.fund("USDT", 100_000.0)
    w.venue.mark_price("BTCUSDT", T0, 100.0)
    return pg_url, account, w


def run_threads(fns):
    errors: list[BaseException] = []
    barrier = threading.Barrier(len(fns))

    def wrap(f):
        def go():
            try:
                barrier.wait()
                f()
            except BaseException as exc:   # noqa: BLE001 - collected and re-raised in the main thread
                errors.append(exc)
        return go
    ts = [threading.Thread(target=wrap(f)) for f in fns]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    if errors:
        raise errors[0]


def test_pg_simultaneous_submissions_cannot_double_spend_headroom(acct):
    url, account, w0 = acct
    workers = [Worker(url, account) for _ in range(6)]
    results = []
    # each buy alone is 40% of equity; two together breach the 50% position limit
    run_threads([lambda w=w, i=i: results.append(w.buy(f"race-{i}", 400.0, sid=f"s{i}"))
                 for i, w in enumerate(workers)])
    approved = [r for r in results if r.status == "NEW"]
    assert len(approved) == 1, [(r.status, r.reason) for r in results]
    assert all("position" in r.reason for r in results if r.status == "RISK_REJECTED")
    assert len(w0.venue.open_orders()) == 1


def test_pg_same_decision_from_many_workers_yields_one_order(acct):
    url, account, w0 = acct
    workers = [Worker(url, account) for _ in range(6)]
    results = []
    run_threads([lambda w=w: results.append(w.buy("same-decision", 1.0, stop=97.0)) for w in workers])
    assert len({r.client_order_id for r in results}) == 1
    with w0.sf() as s:
        n = len(list(s.scalars(select(ExecOrderRow).where(ExecOrderRow.account == account))))
    assert n == 1 and len(w0.venue.open_orders()) == 1


def test_pg_unique_client_order_ids_are_database_constraints(acct):
    url, account, w0 = acct
    w0.venue.place_order(OrderRequest(client_order_id="aiq-dupe-1", symbol="BTCUSDT", side="buy",
                                      type=OrderType.MARKET, quantity=1.0), T0)
    with pytest.raises(IntegrityError), w0.sf.begin() as s:
        s.add(VenueOrderRow(account=account, client_order_id="aiq-dupe-1", symbol="BTCUSDT", side="buy",
                            type="MARKET", quantity=1.0, status="NEW", filled_qty=0.0, cum_quote=0.0,
                            locked_asset="USDT", locked_amount=0.0, created_at=T0, updated_at=T0))
    w0.buy("uq-dec", 1.0, stop=97.0)
    with pytest.raises(IntegrityError), w0.sf.begin() as s:
        s.add(ExecOrderRow(client_order_id="aiq-another-id", account=account, environment="paper",
                           decision_key="uq-dec", generation=0, strategy_id="s1", strategy_version=1,
                           purpose="rebalance", symbol="BTCUSDT", side="buy", type="MARKET", requested_qty=1,
                           quantity=1, status="PENDING_SUBMIT", decision_ts=T0, created_at=T0, updated_at=T0))


def test_pg_simultaneous_market_event_processing_fills_once(acct):
    url, account, w0 = acct
    w0.buy("ev-1", 2.0, stop=97.0)
    workers = [Worker(url, account) for _ in range(6)]
    run_threads([lambda w=w: w.venue.process_bar(bar(0)) for w in workers])
    with w0.sf() as s:
        fills = list(s.scalars(select(VenueFillRow).where(VenueFillRow.account == account)))
    assert len(fills) == 1 and fills[0].qty == pytest.approx(2.0)
    assert w0.venue.balances()["BTC"] == (pytest.approx(0.0), pytest.approx(2.0))   # locked by the attached stop


def test_pg_concurrent_sync_copies_each_fill_once(acct):
    url, account, w0 = acct
    for i in range(5):
        w0.buy(f"f-{i}", 0.5, stop=97.0, sid=f"s{i}")
    w0.venue.process_bar(bar(0))
    workers = [Worker(url, account) for _ in range(6)]
    run_threads([lambda w=w: w.svc.sync(T0 + timedelta(hours=1)) for w in workers])
    with w0.sf() as s:
        fills = list(s.scalars(select(ExecFillRow).where(ExecFillRow.account == account)))
        children = list(s.scalars(select(ExecOrderRow).where(ExecOrderRow.account == account,
                                                             ExecOrderRow.purpose == "protective_stop")))
    assert len(fills) == 5 and len({f.fill_id for f in fills}) == 5
    assert len(children) == 5


def test_pg_concurrent_reconciliation_while_matching_has_no_false_incident(acct):
    url, account, w0 = acct
    for i in range(4):
        w0.buy(f"rc-{i}", 0.5, stop=97.0, sid=f"s{i}")
    matcher = Worker(url, account)
    recon = [Worker(url, account) for _ in range(4)]
    out = []

    def match():
        for i in range(12):
            matcher.venue.process_bar(bar(i, qv=2e4))   # small volume: partial fills across many bars
    run_threads([match] + [lambda w=w: [out.append(w.svc.reconcile(T0 + timedelta(hours=13))) for _ in range(5)]
                           for w in recon])
    assert out and all(r["ok"] for r in out), [r["diffs"] for r in out if not r["ok"]]
    assert w0.kill.refresh() is Mode.NORMAL


def test_pg_rollback_leaves_no_partial_state_and_releases_the_lock(acct, monkeypatch):
    url, account, w0 = acct

    def boom(*a, **k):
        raise RuntimeError("simulated failure inside the locked transaction")
    monkeypatch.setattr(w0.svc, "exposure_view", boom)
    with pytest.raises(RuntimeError):
        w0.buy("rb-1", 1.0, stop=97.0)
    monkeypatch.undo()
    with w0.sf() as s:
        assert s.scalar(select(ExecOrderRow).where(ExecOrderRow.account == account)) is None
    other = Worker(url, account)      # the lock row is free again for another connection
    assert other.buy("rb-1", 1.0, stop=97.0).status == "NEW"


def test_pg_restart_recovery_never_retransmits(acct):
    url, account, w0 = acct
    key = "crash-1"
    coid = client_order_id(account, key, 0)
    with w0.sf.begin() as s:   # recorded and approved, process died before the venue call
        s.add(ExecOrderRow(client_order_id=coid, account=account, environment="paper", decision_key=key,
                           generation=0, strategy_id="s1", strategy_version=1, purpose="rebalance", symbol="BTCUSDT",
                           side="buy", type="MARKET", requested_qty=1, quantity=1, attached_stop_price=97.0,
                           status="PENDING_SUBMIT", decision_ts=T0 - timedelta(hours=1),
                           created_at=T0 - timedelta(hours=1), updated_at=T0 - timedelta(hours=1)))
    restarted = Worker(url, account)
    restarted.svc.sync(T0)
    assert restarted.svc.order(coid).status == "NOT_SENT" and restarted.venue.open_orders() == []
    assert restarted.buy(key, 1.0, stop=97.0).generation == 1   # only a fresh decision can try again


def test_pg_durable_kill_switch_is_enforced_across_connections(acct):
    url, account, w0 = acct
    other = Worker(url, account)
    assert other.kill.mode is Mode.NORMAL
    w0.kill.engage(Mode.HALT_NEW_ORDERS, "owner", "test")            # another process engages it
    r = other.buy("ks-1", 1.0, stop=97.0)                             # stale in-memory NORMAL must not matter
    assert r.status == "RISK_REJECTED" and "kill switch" in r.reason
    assert other.venue.open_orders() == []


def test_pg_frozen_enrollment_trigger(pg_url):
    from aiq.execution.paper_engine import PaperEnrollmentRow
    sf = make_session_factory(pg_url)
    ensure_paper_schema(sf)
    sid = f"pg-frozen-{uuid.uuid4().hex[:8]}"
    with sf.begin() as s:
        s.add(PaperEnrollmentRow(strategy_id=sid, account="pg-frozen", config_hash="h", spec={"a": 1},
                                 params={"e_n": 50}, symbol="BTCUSDT", timeframe="1h", enrolled_at=T0,
                                 forward_start=T0))
    eng = create_engine(pg_url)
    with pytest.raises(DBAPIError, match="frozen"), eng.begin() as con:
        con.execute(text("UPDATE paper_enrollments SET params = '{\"e_n\": 20}' WHERE strategy_id = :s"),
                    {"s": sid})
    with eng.begin() as con:   # bookkeeping columns stay writable
        con.execute(text("UPDATE paper_enrollments SET status_reason = 'ok' WHERE strategy_id = :s"), {"s": sid})
