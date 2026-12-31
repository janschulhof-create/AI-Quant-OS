# Market holding account

A paper calculation that holds the market instead of trying to beat it: 60 % world equities, 40 % CZK cash. Owner decision of
2026-12-29 ("Ano, 60 % akcií"). It uses no real money, sends no orders, runs no LLM and is **not a validated strategy**.

## Rules (`config/holding.yaml`)
- **Fund:** State Street SPDR MSCI All Country World UCITS ETF (Acc), IE00B44Z5B48, 0.12 % a year. The proposal named Vanguard
  FTSE All-World; it was replaced because State Street publishes the daily price as a public file. Both hold large and mid-sized
  companies of developed and emerging markets.
- **Cash:** earns the CNB two-week repo rate minus 0.5 percentage points. This is an assumption, not an offer of a bank.
- **Rebalancing:** checked at the first price of a month. More than 5 percentage points away from the target, or once a year from
  December on more than 1, leads to a trade at the **next** price. The first purchase waits for the next price too.
- **Costs:** 0.5 % of every trade. The fund's own fee is inside its price. Taxes are not included.
- **Changing the share:** a new entry in `targets` by owner decision, at least 30 days before it takes effect. Editing an
  entry already in effect is refused.
- **A fall of the market is no reason to sell.** There is no stop; the share of equities is the only risk control.

## Separation from strategy validation
- Own table (`holding_valuations`, append-only, migration 0015), own configuration, own dashboard page and report section.
- Not in the strategy registry, no lifecycle state, no enrolment. Research, validation, execution and risk code may not import it
  and it may not import them (`test_separated_from_strategies_orders_and_risk`).
- Validation gates, `config/risk/limits.v1.yaml` and the frozen forward watch are unchanged. The limits are not loosened for this
  account, they do not apply to it: they demand a stop on every purchase and halt purchases after a 10 % loss, which would sell a
  long-term holding in a fall. The kill switch acts on orders, so it does not act on this calculation either.
- Sealed holdout: the price file reaches back over 2025 and 2026. Only its newest row is read. The first
  stored price is the newest one at the launch (up to 10 days old); no earlier price is stored.

## Data
| Input | Source | Check |
|---|---|---|
| Fund price (USD, daily) | `www.ssga.com`, price history workbook of the issuer | ISIN, currency, age up to 10 days, jump up to 25 % |
| USD/CZK | `www.cnb.cz`, daily fixing of the price day | at most 7 days older than the price, jump up to 25 % |
| Repo rate | `www.cnb.cz`, list of changes | plausible range |

If a check fails, no valuation is written, the task fails and the System Guardian reports it. The next price continues from the last
valuation, so a computer that was off loses only intermediate points and trades later. If the price or the exchange rate really
moved by more than 25 % since the last valuation, a person checks it and adds the price day to `checked_prices`.

## What to expect
Own simulation (`scripts/market_holding_history.py`, output in `docs/evidence/MARKET_HOLDING.md`) of a fixed share with the same
drift band, 1996 to 2024, month ends, in CZK, 0.2 % a year for the fund and 0.1 % per trade, before tax and inflation.
World equities are the developed markets of the Kenneth R. French library (without emerging markets), currency and repo rate from the CNB.

| Equities | Return a year | Worst fall (month ends) | Longest time below the peak | Worst 10 years, a year |
|---|---|---|---|---|
| 100 % | 7.5 % | -61 % | 167 months | -6.2 % |
| 80 % | 7.0 % | -49 % | 158 months | -4.1 % |
| **60 %** | **6.2 %** | **-36 %** | **154 months** | **-2.4 %** |
| 40 % | 5.3 % | -22 % | 76 months | -0.7 % |

In US dollars since 1990 the 60 % version was below its peak for at most 62 months. The difference is the koruna, which went from
about 41 to 15 per dollar between 2000 and 2008. Whether that can repeat is unknown. The paper account cannot prove a future return; a year of
running it checks only the calculation, the data and the rules.

## Use
- Dashboard: first on the start page, and its own page **Účet 60/40**. Daily, weekly and monthly report: own section, by the time a price was recorded. Notification once a month and after every trade.
- `uv run aiq holding status`, `uv run aiq holding step` (the orchestrator does the step once a day).
