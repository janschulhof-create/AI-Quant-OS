# Data survey, 2026-12-29

Owner's request: get as much data as possible for the next study. Checked here means: downloaded or listed from the development
container. Prices of paid sources were read on public pages and not verified by a purchase. Nothing was bought.

| Source | What it adds | Cost | State |
|---|---|---|---|
| pysystemtrade repository (Rob Carver) | 252 futures contracts, daily, earliest 1969, all end in March 2024; contract pairs (carry), spreads | free, GPL-3 | checked, **used for study v2-005** |
| Kenneth French library | US portfolios since 1926, regions since 1990 | free | used in v2-003 and v2-004 |
| Binance archive: spot | about 460 USDT pairs incl. delisted, since 2017 | free | used in v2-001 and v2-002 |
| Binance archive: futures | about 1,000 funding series since 2020, premium index, mark price, 49 coin-margined contracts | free | checked, partly used in v2-002 |
| Norgate futures | about 100 markets since about 1980, maintained daily | 270 USD a year | page read; better upkeep, not more history |
| Norgate US stocks, Sharadar | single US stocks incl. delisted | about 300 to 700 USD a year (old prices) | not verified; the only way to single stocks |
| AQR, FRED, BIS, CFTC, ECB, World Bank and others | factor returns, rates, positions | free | blocked by the container's network policy; not needed for v2-005 |

## Why futures
They are the widest and longest free data found: commodities, bonds, currencies and stock indices, about 50 years, with short
positions, and they end before the sealed holdout. The origin is a trader's own collection from brokers and vendors, so the files are
used privately and never committed.

## Why not crypto carry (long spot, short perpetual)
The data are free and good, but the result is known in advance. [A 2025 paper](https://arxiv.org/abs/2510.14435) reports a Sharpe ratio
of 6.45 for 2020 to May 2025, 4.06 from 2024 on, and a negative one in 2025. A study that ends in December 2024 would probably pass while
the profit is already reported as gone. That would be a misleading PASS, so this study is not proposed.

## Currencies: is a separate study worth it? (added 2026-12-29, after v2-006)
Nothing was computed on returns; only dates, coverage and the odds below.

- **Data are enough and free.** Daily rates of the Federal Reserve through `github.com/datasets/exchange-rates`: 9 currencies since 1971, 21 in
  all; yearly consumer prices since 1960 (`datasets/cpi`). Both files run past 2024, so a reader must drop the rows of the holdout unread. Interest
  differentials would come from the futures already used in v2-005.
- **Already tested:** trend and carry on currency futures, inside v2-005. Currencies alone: Sharpe 0.50, but -0.20 since 2010 (reported only).
- **Not tested:** value, i.e. buying currencies that are cheap by purchasing power and selling expensive ones.
- **Published size:** a Sharpe of about 0.5, and 0.8 to 0.9 for a version adjusted for economic fundamentals
  ([Menkhoff and others](https://openaccess.city.ac.uk/id/eprint/14851/13/FXVALUE_Rev3_cepr.pdf)); 0.36 on
  [Quantpedia](https://quantpedia.com/strategies/currency-value-factor-ppp-strategy). Read from search extracts, not from the full papers.
- **Odds of the fixed Sharpe gate of 1.0 alone,** if the published size were true and lasting, 45 years, normal approximation: about 0.1 % for 0.5
  and 12 % for 0.8. The other gates, costs and the seventh error budget (p at most 0.0006) lower this further.

**Recommendation:** do not run it. The likely answer is known, and each further study tightens the bar for later ideas. The owner
decided on 2026-12-29 to prepare the study anyway (v2-007).
