"""Market holding account: calculation, data checks and its separation from strategies. SYNTHETIC prices, no network."""
from __future__ import annotations

import ast
import io
import shutil
import tracemalloc
import zipfile
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
import yaml

from aiq.config import REPO_ROOT, Settings
from aiq.market_data import fund_prices as fp
from aiq.portfolio.holding import HoldingAccount, HoldingRow, interest, load_holding_config, run_scheduled, trade_to_target
from aiq.registry.db import make_session_factory

ISIN = "IE00B44Z5B48"


class Source:
    def __init__(self, day="2026-12-29", price=300.0, fx=23.0, rate=4.0):
        self.set(day, price, fx)
        self.rate = rate

    def set(self, day, price=300.0, fx=23.0):
        self.q = fp.Quote(date.fromisoformat(day), price, fx, date.fromisoformat(day))

    def latest(self):
        return self.q

    def repo_rates(self):
        return [(date(2026, 1, 1), self.rate)]


def at(day):
    return datetime.combine(date.fromisoformat(day), datetime.min.time(), UTC) + timedelta(hours=20)


@pytest.fixture
def env(tmp_path):
    cfg = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", cfg)
    sf = make_session_factory(f"sqlite:///{tmp_path / 'h.sqlite3'}")
    src = Source()
    acc = HoldingAccount(sf, cfg, src)

    def go(day, price=300.0, fx=23.0):
        src.set(day, price, fx)
        return acc.step(at(day))
    return {"cfg": cfg, "sf": sf, "src": src, "acc": acc, "go": go, "db": f"sqlite:///{tmp_path / 'h.sqlite3'}"}


def edit(cfg, **kw):
    p = cfg / "holding.yaml"
    p.write_text(yaml.safe_dump({**yaml.safe_load(p.read_text()), **kw}))


def test_first_purchase_waits_for_the_next_price(env):
    r = env["go"]("2026-12-29", price=300)
    assert (r["action"], r["cash_czk"], r["equity_czk"], r["pending"]) == ("START", 1_000_000, 0, "initial")
    r = env["go"]("2026-12-30", price=310)
    assert r["action"] == "TRADE" and r["pending"] is None
    assert r["equity_share"] == pytest.approx(0.60, abs=1e-9)                 # exact after the cost was paid
    trade = r["trades"][0]
    assert r["value_czk"] == pytest.approx(1_000_000 + r["interest_czk"] - trade["cost_czk"])
    assert trade["cost_czk"] == pytest.approx(0.005 * trade["trade_czk"])
    with env["sf"]() as s:
        row = s.query(HoldingRow).order_by(HoldingRow.id.desc()).first()
        assert row.units == pytest.approx(trade["trade_czk"] / (310 * 23))     # the price known at the decision is not used


def test_days_for_the_dashboard_add_up_and_stay_out_of_the_task_record(env):
    env["go"]("2026-12-29")
    env["go"]("2026-12-30", price=310)
    st = env["acc"].status()
    assert [d["price_day"] for d in st["days"]] == ["2026-12-29", "2026-12-30"] and st["drift_band"] == 0.05
    for d in st["days"]:
        assert d["equity_czk"] + d["cash_czk"] == pytest.approx(d["value_czk"])
    assert st["days"][-1]["value_czk"] == st["value_czk"] and st["days"][-1]["trade_czk"] == st["trades"][0]["trade_czk"]
    settings = Settings(database_url=env["db"], config_dir=env["cfg"])
    assert "days" not in run_scheduled(settings, env["sf"], env["src"], at("2026-12-31"))


def test_same_price_day_changes_nothing(env):
    env["go"]("2026-12-29")
    env["src"].set("2026-12-29", price=999)
    assert env["acc"].step(at("2026-12-30"))["action"] == "NO_NEW_PRICE"
    assert len(env["acc"].status()["history"]) == 1


def test_value_follows_price_and_exchange_rate(env):
    env["go"]("2026-12-29")
    a = env["go"]("2026-12-30")
    b = env["go"]("2026-12-31", price=330, fx=23 * 0.95)
    assert b["equity_czk"] == pytest.approx(a["equity_czk"] * 1.1 * 0.95)
    assert b["cash_czk"] == pytest.approx(a["cash_czk"] * (1 + 0.035 / 365))


def test_a_falling_market_is_never_a_reason_to_sell(env):
    env["go"]("2026-12-29")
    env["go"]("2026-12-30")
    r = env["go"]("2026-12-31", price=240)
    assert r["pending"] is None                                                # no check inside a month
    r = env["go"]("2027-01-04", price=200)
    assert r["pending"] == "drift" and r["drawdown"] < -0.15
    r = env["go"]("2027-01-05", price=200)
    assert r["trades"][0]["trade_czk"] > 0 and r["equity_share"] == pytest.approx(0.60)


def test_small_drift_is_corrected_only_in_december(env):
    env["go"]("2026-12-29")
    env["go"]("2026-12-30")
    assert env["go"]("2027-01-04", price=330)["pending"] is None               # 62.3 %: inside the band
    assert env["go"]("2027-11-30", price=330)["pending"] is None
    assert env["go"]("2027-12-01", price=330)["pending"] == "yearly"
    r = env["go"]("2027-12-02", price=330)
    assert r["trades"][0]["trade_czk"] < 0 and r["equity_share"] == pytest.approx(0.60)


def test_a_new_share_needs_notice_and_then_rebalances(env):
    first = {"decided": date(2026, 12, 29), "effective": date(2026, 12, 29), "equity_share": 0.6}
    edit(env["cfg"], targets=[first, {"decided": date(2027, 1, 5), "effective": date(2027, 1, 20), "equity_share": 0.4}])
    with pytest.raises(ValueError, match="30 days"):
        load_holding_config(env["cfg"])
    edit(env["cfg"], targets=[first, {"decided": date(2027, 1, 5), "effective": date(2027, 2, 4), "equity_share": 0.4}])
    acc, src = HoldingAccount(env["sf"], env["cfg"], env["src"]), env["src"]
    for day in ("2026-12-29", "2026-12-30", "2027-02-03"):
        src.set(day)
        assert acc.step(at(day))["equity_target"] == 0.6
    src.set("2027-02-04")
    assert acc.step(at("2027-02-04"))["pending"] == "new_target"
    src.set("2027-02-05")
    assert acc.step(at("2027-02-05"))["equity_share"] == pytest.approx(0.4)


@pytest.mark.parametrize("share", [1.5, -0.1])
def test_no_leverage_and_no_short_position(env, share):
    edit(env["cfg"], targets=[{"decided": date(2026, 12, 29), "effective": date(2026, 12, 29), "equity_share": share}])
    with pytest.raises(ValueError, match="leverage"):
        load_holding_config(env["cfg"])


def test_implausible_or_old_data_stops_the_valuation(env):
    env["go"]("2026-12-29")
    for kw in ({"price": 3.0}, {"fx": 2.3}):
        with pytest.raises(fp.FundDataError, match="check by a person"):
            env["go"]("2026-12-30", **kw)
    env["src"].set("2026-12-30")
    for today in ("2027-01-15", "2026-12-29"):                                 # too old; from the future
        with pytest.raises(fp.FundDataError, match="newest fund price"):
            env["acc"].step(at(today))
    assert len(env["acc"].status()["history"]) == 1


def test_interest_uses_the_rate_of_each_day_and_never_goes_below_zero():
    rates = [(date(2026, 1, 1), 4.0), (date(2026, 1, 11), 0.25)]
    assert interest(36_500, date(2026, 1, 1), date(2026, 1, 21), rates, 0.5) == pytest.approx(10 * 3.5)
    with pytest.raises(fp.FundDataError):
        interest(1, date(2025, 1, 1), date(2026, 1, 1), rates, 0.5)


@pytest.mark.parametrize(("equity", "value"), [(0, 100), (80, 100), (60, 100)])
def test_trade_reaches_the_share_after_costs(equity, value):
    t = trade_to_target(equity, value, 0.6, 0.005)
    assert (equity + t) / (value - 0.005 * abs(t)) == pytest.approx(0.6)


def test_rows_are_append_only(env):
    env["go"]("2026-12-29")
    with pytest.raises(PermissionError), env["sf"].begin() as s:
        s.query(HoldingRow).first().value_czk = 5


def test_scheduled_run_notifies_on_trades_and_monthly_only(env):
    from aiq.notifications import NotificationRow
    st = Settings(database_url=env["db"], config_dir=env["cfg"])
    for day in ("2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05"):
        env["src"].set(day)
        run_scheduled(st, env["sf"], env["src"], at(day))
    with env["sf"]() as s:
        rows = s.query(NotificationRow).all()
    assert [r.dedupe_key for r in rows] == ["holding:2026-12-30", "holding:2027-01-04"]
    assert "not a validated strategy" in rows[0].body


def test_consecutive_reports_join_up_although_prices_arrive_late(env):
    """Each report is built once, right after its period, when the last price of the period is not known yet."""
    from aiq.monitoring.reports import ReportBuilder, parse_period, render_markdown
    b, reps, price, day = ReportBuilder(env["sf"].kw["bind"]), {}, 300.0, date(2026, 12, 29)
    while day < date(2027, 3, 2):
        if day.day == 1:
            m = (day - timedelta(days=1)).strftime("%Y-%m")
            reps[m] = b.build(parse_period("monthly", m, at(str(day))))["holding"]
        price *= 1.003
        env["src"].set(str(day - timedelta(days=1)), price)                    # known a day later
        env["acc"].step(at(str(day)))
        day += timedelta(days=1)
    assert "return" not in reps["2026-12"]
    joined = reps["2026-12"]["value_czk"] * (1 + reps["2027-01"]["return"]) * (1 + reps["2027-02"]["return"])
    assert joined == pytest.approx(reps["2027-02"]["value_czk"]) and reps["2027-02"]["return"] > 0.03
    text = render_markdown(b.build(parse_period("monthly", "2027-01", at("2027-02-01"))))
    assert "not a validated strategy" in text


def test_yearly_correction_is_not_lost_when_the_computer_was_off_in_december(env):
    for day, price in (("2026-12-29", 300), ("2026-12-30", 300), ("2027-11-29", 330)):
        assert env["go"](day, price=price)["pending"] in ("initial", None)
    assert env["go"]("2028-01-04", price=330)["pending"] == "yearly"
    env["go"]("2028-01-05", price=330)
    assert env["go"]("2028-02-01", price=350)["pending"] is None                # corrected once


def test_an_entry_already_in_effect_cannot_be_edited(env):
    env["go"]("2026-12-29")
    edit(env["cfg"], targets=[{"decided": date(2026, 12, 29), "effective": date(2026, 12, 29), "equity_share": 0.1}])
    env["src"].set("2026-12-30")
    with pytest.raises(ValueError, match="new entry"):
        HoldingAccount(env["sf"], env["cfg"], env["src"]).step(at("2026-12-30"))


def test_a_checked_price_is_accepted_for_that_day_only(env):
    env["go"]("2026-12-29")
    env["go"]("2026-12-30")
    edit(env["cfg"], checked_prices=[date(2027, 12, 30)])
    acc, src = HoldingAccount(env["sf"], env["cfg"], env["src"]), env["src"]
    src.set("2027-12-29", price=400)
    with pytest.raises(fp.FundDataError, match="checked_prices"):
        acc.step(at("2027-12-29"))
    src.set("2027-12-30", price=400)
    assert acc.step(at("2027-12-30"))["price"] == 400


def test_two_processes_cannot_fork_the_history(env):
    env["go"]("2026-12-29")
    slow = HoldingAccount(env["sf"], env["cfg"], Source("2026-12-30"))

    class Racing(Source):
        def repo_rates(self):                                                  # the other process finishes in between
            env["go"]("2026-12-31")
            return super().repo_rates()
    slow.source = Racing("2026-12-30")
    assert slow.step(at("2026-12-31"))["action"] == "NO_NEW_PRICE"
    assert len(env["acc"].status()["trades"]) == 1


def test_a_failed_notification_is_queued_by_the_next_run(env, monkeypatch):
    from aiq.notifications import NotificationRow, Notifier
    st = Settings(database_url=env["db"], config_dir=env["cfg"])
    run_scheduled(st, env["sf"], env["src"], at("2026-12-29"))
    env["src"].set("2026-12-30")
    with monkeypatch.context() as m, pytest.raises(OSError):
        m.setattr(Notifier, "enqueue", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
        run_scheduled(st, env["sf"], env["src"], at("2026-12-30"))
    for _ in range(2):
        assert run_scheduled(st, env["sf"], env["src"], at("2026-12-30"))["action"] == "NO_NEW_PRICE"
    with env["sf"]() as s:
        assert s.query(NotificationRow).count() == 1


def _imports(path):
    """Full names of everything a module of the package imports, also inside functions."""
    parts = path.relative_to(REPO_ROOT / "src").with_suffix("").parts
    for n in ast.walk(ast.parse(path.read_text())):
        if isinstance(n, ast.Import):
            yield from (a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            base = ".".join([*(parts[:-n.level] if n.level else ()), *([n.module] if n.module else [])])
            yield from (f"{base}.{a.name}" for a in n.names)


def test_separated_from_strategies_orders_and_risk():
    """Neither side may read the other: the account must not become a way around validation."""
    src = REPO_ROOT / "src" / "aiq"
    areas = ("research", "strategies", "validation", "backtesting", "execution", "risk", "machine_learning", "agents",
             "optimization")
    own = [src / "portfolio" / "holding.py", src / "market_data" / "fund_prices.py"]
    assert "aiq.registry.db.Base" in list(_imports(own[0]))                    # the helper resolves relative imports
    for name in (i for f in own for i in _imports(f)):
        assert name.split(".")[1:2] not in [[a] for a in areas] and "lifecycle" not in name, name
    for d in areas:
        for f in (src / d).rglob("*.py"):
            if f == src / "agents" / "runtime.py":                             # wires all scheduled tasks
                continue
            assert not [i for i in _imports(f) if i.startswith(("aiq.portfolio.holding", "aiq.market_data.fund_prices"))], f
            assert "holding_valuations" not in f.read_text(), f


# ---- data files ----------------------------------------------------------------------------------
def workbook(rows, isin=ISIN, currency="USD", evil=""):
    strings, cells = [], []

    def ref(t):
        strings.append(t)
        return len(strings) - 1
    for i, (a, b) in enumerate([("ISIN:", isin), ("NAV Currency:", currency), ("Date", "NAV"), *rows], 1):
        cells.append(f'<row r="{i}"><c r="A{i}" t="s"><v>{ref(a)}</v></c>' + (
            f'<c r="B{i}" t="s"><v>{ref(b)}</v></c>' if isinstance(b, str) else f'<c r="B{i}" t="n"><v>{b}</v></c>')
            + "</row>")
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("xl/sharedStrings.xml", f"{evil}<sst {ns}>" + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {ns}><sheetData>{''.join(cells)}</sheetData></worksheet>")
    return out.getvalue()


def test_only_the_newest_price_is_read():
    blob = workbook([("23-Dec-2026", 310.7), ("24-Dec-2026", 312.9), ("02-Jan-2025", "never read")])
    assert fp.parse_nav(blob, ISIN, "USD") == (date(2026, 12, 24), 312.9)


@pytest.mark.parametrize("blob", [
    b"<html>login</html>", workbook([("24-Dec-2026", 1.0)], isin="IE00B3RBWM25"),
    workbook([("24-Dec-2026", 1.0)], currency="EUR"),
    workbook([]), workbook([("24-Dec-2026", -1.0)]), workbook([("24-Dec-2026", "NaN")]),
    workbook([("24-Dec-2026", 1.0)], evil='<!DOCTYPE x [<!ENTITY a "b">]>')])
def test_wrong_price_files_are_refused(blob):
    with pytest.raises(fp.FundDataError):
        fp.parse_nav(blob, ISIN, "USD")


def test_workbook_size_is_bounded_whatever_the_file_claims():
    big = io.BytesIO()
    with zipfile.ZipFile(big, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/sharedStrings.xml", b" " * 200_000_000)
    honest = big.getvalue()
    lying = honest.replace((200_000_000).to_bytes(4, "little"), (1000).to_bytes(4, "little"))
    assert lying != honest
    odd = io.BytesIO()
    with zipfile.ZipFile(odd, "w", zipfile.ZIP_LZMA) as z:
        z.writestr("xl/sharedStrings.xml", b" ")
    tracemalloc.start()
    for blob in (honest, lying, odd.getvalue()):
        with pytest.raises(fp.FundDataError):
            fp.parse_nav(blob, ISIN, "USD")
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 60_000_000


def test_a_slow_download_is_given_up(monkeypatch):
    monkeypatch.setattr(fp, "MAX_SECONDS", -1)
    src = fp.PublicFundPrices({"isin": ISIN, "currency": "USD", "nav_file": "spyy-gy"},
                              httpx.MockTransport(lambda r: httpx.Response(200, content=b"x")))
    with pytest.raises(fp.FundDataError, match="too long"):
        src.latest()


FX = "24 Dec 2026 #247\nCountry|Currency|Amount|Code|Rate\nUSA|dollar|1|USD|22.963\nJapan|yen|100|JPY|14.1\n"


def test_exchange_and_repo_rate_files():
    assert fp.parse_fx(FX, "USD") == (date(2026, 12, 24), 22.963)
    assert fp.parse_fx(FX, "JPY")[1] == pytest.approx(0.141)
    assert fp.parse_repo("\ufeffPLATNA_OD|X\n20261106|4,00\n20260619|3,75\n") == [
        (date(2026, 6, 19), 3.75), (date(2026, 11, 6), 4.0)]
    for bad in ("", "x\ny", FX.replace("22.963", "0"), FX.replace("USD", "ABC")):
        with pytest.raises(fp.FundDataError):
            fp.parse_fx(bad, "USD")
    with pytest.raises(fp.FundDataError):
        fp.parse_repo("PLATNA_OD|X\n20261106|400\n")


def test_downloads_are_bounded_and_never_follow_redirects():
    fund = {"isin": ISIN, "currency": "USD", "nav_file": "spyy-gy"}
    seen = []

    def ok(req):
        seen.append(str(req.url))
        return httpx.Response(200, content=workbook([("24-Dec-2026", 312.9)]) if "ssga" in req.url.host else FX.encode())
    q = fp.PublicFundPrices(fund, httpx.MockTransport(ok)).latest()
    assert (q.day, q.price, q.fx) == (date(2026, 12, 24), 312.9, 22.963) and seen[1].endswith("date=24.12.2026")
    for resp in (httpx.Response(302, headers={"location": "http://169.254.169.254/"}), httpx.Response(500),
                 httpx.Response(200, content=b"x" * (fp.MAX_BYTES + 1))):
        with pytest.raises(fp.FundDataError):
            fp.PublicFundPrices(fund, httpx.MockTransport(lambda r, resp=resp: resp)).latest()
    with pytest.raises(ValueError):
        fp.PublicFundPrices({**fund, "nav_file": "../x"})
