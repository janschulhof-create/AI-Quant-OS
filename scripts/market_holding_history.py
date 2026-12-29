"""History behind docs/MARKET_HOLDING.md: world equities plus CZK cash at a fixed share, 1996-2024, in CZK, month ends.

    uv run python scripts/market_holding_history.py DIR

DIR holds the public input files, which are not committed:
  Developed_3_Factors_CSV.zip   https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/
  c1995.txt ... c2024.txt       CNB yearly exchange rates, .../central-bank-exchange-rate-fixing/year.txt?year=YYYY
  repo.txt                      aiq.market_data.fund_prices.REPO_URL
A description of the market, not a strategy test: nothing is selected or tuned. Rows from 2025 on (sealed holdout) are skipped
by their date, before any number in them is read.
"""
from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

import pandas as pd

LAST = "202412"
MONTHS = pd.period_range("1996-01", "2024-12", freq="M")
FUND_FEE, TRADE_COST, BAND, HAIRCUT = 0.002, 0.001, 0.05, 0.5


def equities(path: Path) -> pd.Series:
    """Monthly return in USD of the developed markets, T-bill rate added back."""
    with zipfile.ZipFile(path) as z:
        lines = z.read(z.namelist()[0]).decode("latin1").splitlines()
    head = next(i for i, x in enumerate(lines) if x.strip().startswith(","))
    cols = [c.strip() for c in lines[head].split(",")]
    out = {}
    for line in lines[head + 1:]:
        c = line.split(",")
        k = c[0].strip()
        if not (k.isdigit() and len(k) == 6):
            break
        if k <= LAST:
            out[pd.Period(f"{k[:4]}-{k[4:]}", "M")] = (float(c[cols.index("Mkt-RF")]) + float(c[cols.index("RF")])) / 100
    return pd.Series(out)


def usdczk(folder: Path) -> pd.Series:
    """Last rate of each month. A yearly file repeats its header when the list of currencies changes."""
    out, col = {}, 0
    for year in range(1995, 2025):
        for line in (folder / f"c{year}.txt").read_text(encoding="utf-8").splitlines():
            c = line.strip().split("|")
            if c[0] == "Date":
                col = c.index("1 USD")
            elif len(c) > 5:
                d, m, y = c[0].split(".")
                out[pd.Period(f"{y}-{m}", "M")] = float(c[col])
    return pd.Series(out)


def cash(path: Path) -> pd.Series:
    rates = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        c = line.strip().split("|")
        if c[0].isdigit() and c[0][:6] <= LAST:
            rates[pd.Timestamp(c[0])] = float(c[1].replace(",", "."))
    s = pd.Series(rates).sort_index()
    return pd.Series([max(s[:m.start_time].iloc[-1] - HAIRCUT, 0) / 1200 for m in MONTHS], MONTHS)


def simulate(share: float, eq: pd.Series, safe: pd.Series) -> pd.Series:
    e, c, value = share, 1 - share, [1.0]
    for m in MONTHS:
        e, c = e * (1 + eq[m] - FUND_FEE / 12), c * (1 + safe[m])
        drift = abs(e / (e + c) - share)
        if drift > BAND or (m.month == 12 and drift > 0.01):
            total = e + c - abs(e - share * (e + c)) * TRADE_COST
            e, c = share * total, (1 - share) * total
        value.append(e + c)
    return pd.Series(value, MONTHS.insert(0, MONTHS[0] - 1))


def main(folder: Path) -> None:
    fx = usdczk(folder)
    eq = ((1 + equities(folder / "Developed_3_Factors_CSV.zip")) * (fx / fx.shift(1)) - 1).reindex(MONTHS)
    if eq.isna().any():
        raise SystemExit("a month is missing")
    safe = cash(folder / "repo.txt")
    print("| Equities | Return a year | Worst fall | in | Longest time below the peak | Worst 10 years, a year | "
          "Worst 12 months |")
    print("|---|---|---|---|---|---|---|")
    for share in (1.0, 0.8, 0.6, 0.4):
        v = simulate(share, eq, safe)
        fall = v / v.cummax() - 1
        under = (fall < -1e-12).astype(int)
        longest = int(under.groupby((under == 0).cumsum()).sum().max())
        print(f"| {share:.0%} | {v.iloc[-1] ** (12 / len(MONTHS)) - 1:.1%} | {fall.min():.1%} | {fall.idxmin()} | "
              f"{longest} months | {(v / v.shift(120)).min() ** 0.1 - 1:.1%} | {(v / v.shift(12)).min() - 1:.1%} |")
    print(f"\nUSD/CZK at month ends: highest {fx[MONTHS].max():.2f} ({fx[MONTHS].idxmax()}), lowest {fx[MONTHS].min():.2f} "
          f"({fx[MONTHS].idxmin()}).")
    digest = hashlib.sha256(b"".join((folder / n).read_bytes() for n in [f"c{y}.txt" for y in range(1995, 2025)])).hexdigest()
    print(f"SHA-256: equities `{hashlib.sha256((folder / 'Developed_3_Factors_CSV.zip').read_bytes()).hexdigest()}`, "
          f"exchange rates (joined) `{digest}`, repo rate `{hashlib.sha256((folder / 'repo.txt').read_bytes()).hexdigest()}`")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
