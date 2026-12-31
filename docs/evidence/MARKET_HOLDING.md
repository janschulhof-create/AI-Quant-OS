# Market holding account: evidence

## History (`scripts/market_holding_history.py`, 2026-12-29)
Simulation on past data, before tax and inflation. Not a forecast and not a strategy test.

| Equities | Return a year | Worst fall | in | Longest time below the peak | Worst 10 years, a year | Worst 12 months |
|---|---|---|---|---|---|---|
| 100% | 7.5% | -60.7% | 2009-03 | 167 months | -6.2% | -41.5% |
| 80% | 7.0% | -48.5% | 2009-03 | 158 months | -4.1% | -33.8% |
| 60% | 6.2% | -35.7% | 2003-03 | 154 months | -2.4% | -25.6% |
| 40% | 5.3% | -22.4% | 2003-03 | 76 months | -0.7% | -16.7% |

USD/CZK at month ends: highest 40.93 (2000-10), lowest 15.16 (2008-06).
SHA-256: equities `e9e4d446fc235052b69b8e13ba88ab2d04a9dcad08abd508e2826bdc2db60f72`, exchange rates (joined) `e7f3b6f92bfc98e9efbd425244e0f0eacd7563958b05f9766b0742ad5b3e6712`, repo rate `d84e9acd01b413d592a288bed39a29a8af9fe57a40b4d98e52c7cbd7f73f70fc`

## First real valuation (development container, 2026-12-29)
`run_scheduled` against the public sources with an empty SQLite database: price day 2026-12-24, 312.9102 USD, 22.915 CZK per USD,
1,000,000 CZK in cash, first purchase due at the next price. A second run returned `NO_NEW_PRICE`. No trade was calculated yet.

## Independent review (2026-12-29)
Adversarial review of `3b9ac95`: no critical or high finding, 4 medium and 9 low. All fixed with tests or corrected in the document:
report returns by recording time, bounded unpacking of the price file, a way to accept a checked price after a long gap, a
missing import on SQLite, the yearly correction after a missed December, no silent edit of the share, no forked history, no lost
notification, a total time limit for downloads. The full test runs after the fixes are in `docs/TEST_REPORT.md`.

## Merge and laptop (2026-12-29 to 2026-12-31)
PR #44: tested head `b7326eb` (all required checks green), owner approved in writing on 2026-12-29 19:09 UTC, squash-merged as `49a5198`.
Owner's laptop updated `7c1ef71` -> `49a5198` after a backup (content list and SHA-256 checked, no trial restore), migration 0014 -> 0015,
all services healthy, kill switch unchanged (HALT_NEW_ORDERS), live trading disabled.

Read from the laptop's database on 2026-12-31: started on price day 2026-12-24 in cash; first calculated purchase 598,492 CZK (83.3155 units)
at the price of 2026-12-29 (312.066 USD, 23.019 CZK per USD), cost 2,992 CZK, cash 398,995 CZK, value 997,487 CZK. The three daily runs had no error.

## Start page and sign-in (2026-12-31)
The owner did not find the account: a link to `/holding/` led to the start page after sign-in, and the start page did not mention it.
Browser check of the built dashboard with synthetic prices: `/holding/` and `/holding` return there after sign-in, an expired session returns
to its page, and `next` values pointing elsewhere (`//evil.example/`, `https://evil.example/`, `javascript:`) open the start page.
The start page now opens with the account itself (`docs/evidence/DASHBOARD_REDESIGN.md`).
