"""Wiring for the paper trading stack. Fails closed: only the simulated venue and the paper environment exist."""
from __future__ import annotations

from pathlib import Path

import yaml

from ..backtesting.costs import CostModel
from ..config import Environment, Settings, load_yaml
from ..market_data.live_feed import ArchiveBarFeed, BarFeed
from ..portfolio.tracker import PortfolioTracker
from ..registry.db import Registry
from ..risk.engine import RiskEngine, RiskLimits
from ..risk.persistence import PersistentKillSwitch
from .models import load_markets
from .paper_engine import PaperTradingEngine
from .paper_venue import FaultPlan, PaperVenue
from .service import ExecutionService


def load_paper_config(config_dir: Path) -> dict:
    cfg = load_yaml(config_dir / "paper.yaml")
    if cfg.get("venue") != "simulated":
        raise PermissionError("paper.yaml: only venue 'simulated' is supported; real venues need owner approval")
    return cfg


def load_risk_limits(config_dir: Path, version: int = 1) -> RiskLimits:
    return RiskLimits(**load_yaml(config_dir / "risk" / f"limits.v{version}.yaml"))


def venue_session_factory(sf):
    """The simulated venue stands for a separate system: it gets its OWN connection pool, so calls the execution
    service makes to the venue while holding its account lock never compete for the service's pool (R10). An
    in-memory SQLite database can't be shared across engines and keeps the same factory (tests only)."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    bind = sf.kw["bind"]
    url = bind.url
    if url.get_backend_name() == "sqlite" and (url.database in (None, "", ":memory:")):
        return sf
    return sessionmaker(create_engine(url.render_as_string(hide_password=False), future=True), expire_on_commit=False)


def build_feed(settings: Settings) -> BarFeed:
    """Provider failover + integrity gate from config/markets/data_feeds.yaml (archive-only if the file is absent)."""
    from ..market_data.integrity import IntegrityPolicy
    from ..market_data.rest_feed import BinancePublicRestFeed, CoinbaseReference, FailoverFeed
    p = settings.config_dir / "markets" / "data_feeds.yaml"
    cfg = yaml.safe_load(p.read_text()) if p.exists() else {}
    timeout = float(cfg.get("request_timeout_seconds", 10))
    known = {"binance_public_rest": lambda: BinancePublicRestFeed(timeout=timeout),
             "binance_public_archive_daily": lambda: ArchiveBarFeed(settings.data_dir)}
    names = cfg.get("providers") or ["binance_public_archive_daily"]
    unknown = [n for n in names if n not in known]
    if unknown:
        raise ValueError(f"unknown market-data providers {unknown}")
    ref = CoinbaseReference(timeout=timeout) if cfg.get("reference") == "coinbase_public" else None
    return FailoverFeed([known[n]() for n in names], IntegrityPolicy.from_config(cfg.get("integrity")), ref,
                        cooldown_seconds=float(cfg.get("cooldown_seconds", 300)))


def build_paper(settings: Settings, sf, registry: Registry, *, feed: BarFeed | None = None,
                faults: FaultPlan | None = None, sleeper=None, venue_clock=None, limiter=None) -> dict:
    if settings.environment is Environment.LIVE or settings.live_trading_enabled:
        raise PermissionError("paper trading stack refuses to run in the live environment")
    cfg = load_paper_config(settings.config_dir)
    rules, rl = load_markets(settings.config_dir / cfg["markets"])
    fm = cfg["fill_model"]
    venue = PaperVenue(venue_session_factory(sf), rules, account=cfg["account"], fee_bps=fm["fee_bps"],
                       half_spread_bps=fm["half_spread_bps"],
                       slippage_bps=fm["slippage_bps"], max_participation=fm["max_participation"],
                       buy_lock_buffer=fm["buy_lock_buffer"],
                       orders_per_second=rl.get("orders_per_second", 10),
                       clock=venue_clock, faults=faults)
    venue.fund(cfg["quote_asset"], float(cfg["initial_cash"]))
    tracker = PortfolioTracker(sf, cfg["account"], float(cfg["initial_cash"]))
    from ..security.owner_auth import OwnerVerifier
    kill = PersistentKillSwitch(sf, scope=f"paper:{cfg['account']}", verifier=OwnerVerifier(settings.config_dir, sf))
    risk = RiskEngine(load_risk_limits(settings.config_dir), kill_switch=kill, live_enabled=False)
    ex = cfg["execution"]
    kw = {"sleeper": sleeper} if sleeper else {}
    svc = ExecutionService(sf, venue, risk, tracker, account=cfg["account"], environment="paper",
                           max_submit_retries=ex["max_submit_retries"], backoff_seconds=ex["backoff_seconds"],
                           client_orders_per_second=ex["client_orders_per_second"],
                           max_consecutive_venue_failures=ex["max_consecutive_venue_failures"],
                           pending_recovery_seconds=float(ex.get("pending_recovery_seconds", 120)),
                           qty_tolerance=ex["reconcile_qty_tolerance"], cash_tolerance=ex["reconcile_cash_tolerance"],
                           limiter=limiter, **kw)
    engine = PaperTradingEngine(sf, registry, svc, feed or build_feed(settings), cfg,
                                config_dir=settings.config_dir)
    from ..monitoring.paper_auditor import PaperAuditor
    auditor = PaperAuditor(engine, cfg, CostModel(fee_bps=fm["fee_bps"], half_spread_bps=fm["half_spread_bps"],
                                                  slippage_bps=fm["slippage_bps"]))
    return {"cfg": cfg, "venue": venue, "tracker": tracker, "kill": kill, "risk": risk, "service": svc,
            "engine": engine, "auditor": auditor}
