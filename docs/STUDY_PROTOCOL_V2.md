# Study protocol v2: preregistered portfolio hypotheses

Owner decision of 2026-12-27 (decision card): fewer hypotheses, more coins, and a pause of the mass search on BTC and ETH.
Configuration: `config/study_v2.yaml`. Code: `src/aiq/market_data/panel.py`, `src/aiq/backtesting/portfolio.py`,
`src/aiq/research/portfolio_study.py`. Tests: `tests/unit/test_study_v2.py`.

## 1. Why
By 2026-12-26, 265 strategies had been judged on the same two years (2023-2024) and all were rejected. After 2,747
development trials and 265 validation looks, the deflated-Sharpe gate needs an annual Sharpe of about 3.8; the best
strategy had 2.51 and holding BTC had 2.01. Every further look raises the bar. The evidence is in
`docs/evidence/VALIDATION_FAILURE_ANALYSIS_2026-12-26.md`.

## 2. What changes and what does not
| | v1 loop | v2 study |
|---|---|---|
| Hypotheses | open-ended search with parameter grids | at most 10 per study, one fixed configuration each |
| Assets | BTC and ETH, one per strategy | the 30 most traded other USDT pairs, held as a portfolio |
| Evidence period | 2023-2024, reused | 2019-07 to 2024-12 on pairs this platform never evaluated |
| Judged | after each candidate | once per study, all hypotheses together |
| Thresholds in `config/validation.yaml` | v1 | the same file and values |
| Holdout 2025-01-01 -> | sealed | sealed; those archives are not even downloaded for the new pairs |
| Trading | unchanged | none: a PASS changes no lifecycle state |

`historical_search.paused` in `config/research_loop.yaml` stops new deterministic cycles and AI research runs. Work
already in flight finishes. The manual commands that spend looks on the same validation period (`aiq research`, `aiq ml study`)
refuse to run too, and literature scans stop because only a cycle starts them. Data refresh, paper trading, reports, Market Intelligence and monitoring are not affected.

## 3. Data
- All USDT spot pairs the Binance archive ever published, delisted ones included (no survivorship bias).
- Left out by name, never by performance: pegged coins (including wrapped BTC/ETH and gold), leveraged tokens, and BTC
  and ETH, whose history v1 has used up. BTC is a benchmark only.
- A pair ends when it stops trading for more than 2 days, or when the open differs from the previous close by more than
  1.5 times (token swap). A returning ticker is a new instrument, so the two LUNA coins are never joined.
- A holding whose pair stops trading is sold at the last close minus 10 % and costs. The rules cannot see it coming.
- The universe is rebuilt every week from what was known then: at least 90 days old, median daily volume of at least
  1 million USDT over 30 days, 30 largest. With fewer than 10 names the study holds cash.
- A pair with broken prices or quote volume would be left out and listed in the registration. Base volume is not used, so
  its known errors (BTT, five days in 2019) do not matter.

## 4. Hypotheses
Six, listed in the configuration with their source. Parameters are round values fixed in advance. No strategy return
on these data was computed before registration. BTC/ETH/cash rotation, mentioned in the first proposal, is not
included: it would again be judged on used data.

## 5. Decision rule
A hypothesis passes only if all hard gates hold:
1. every applicable threshold of `config/validation.yaml` (Sharpe, profit factor, net return, net return at 2x costs,
   deflated Sharpe, parameter stability with every parameter moved by 25 % up and down, the weakest one deciding, profit concentration, look-ahead check);
2. a Sharpe above zero in both halves of the period (replaces walk-forward: nothing is fitted);
3. **new:** a positive return left after removing the BTC and universe returns (Newey-West t-test), significant after a
   Holm correction over the study. Merely holding a rising market does not pass.

The soft gates compare with BTC, the universe and a volatility-matched universe. A soft failure means NEEDS_REVIEW.

**Trial counting.** The deflated Sharpe counts every hypothesis ever registered under v2, and study number *j* may spend
only `0.05 * 6 / (pi^2 j^2)` of the error budget, so starting new studies does not reset anything. The v1 trials used other
assets and are not part of the gate, so this gate is easier than the one v1 faces today: about 1.25 instead of 3.85 in annual
Sharpe. Their number is printed with every result. The variance used for deflation never falls below the sampling variance of a no-edge strategy.

**Measurement change.** v1 counts only closed trades, so a strategy that resizes but never fully exits gets a profit factor
of 0. v2 marks open holdings to market and divides each profit by the portfolio value at entry. v1 is unchanged.

## 6. Procedure
1. `aiq study data` downloads, verifies and stores the panel.
2. `aiq study register` writes the digest of configuration, thresholds, code and data to the experiment ledger.
3. `aiq study run` refuses anything that differs from the registration, and refuses a second evaluation.
   The digest is committed to git before the run.
4. A correction after registration needs a new `study_id`. The earlier hypotheses stay in the count.
5. Study numbers are consecutive: a later study can be registered only after every earlier one.

## 7. Limits
- The coins move with BTC, so the new data are not fully independent of what v1 saw.
- The sources and the language models used here know parts of this period. Liu, Tsyvinski and Wu, for example, studied
  crypto returns that overlap its start. A PASS is therefore no proof; prospective validation stays mandatory.
- Costs of 25 bps per side are an assumption. Real spreads of small coins in 2019-2020 may have been wider.
- A true overnight price fall beyond 1.5 times would be treated as a token swap and cost only the 10 % haircut. The
  independent review looked at all 16 splits: 15 follow a trading halt, and the one without a halt (SCR, 11 days old) was
  never eligible.
- "Once per study" is enforced per ledger. A run on another database would leave no trace in this one, which is why only the
  registered ledger counts as evidence.
- Power is limited: a modest real edge can fail. On synthetic panels with a planted edge, momentum passed all
  hard gates in 1 of 6 cases at an average Sharpe of 0.9, 3 of 6 at 1.3 and 4 of 6 at 1.7. In 36 panels without an edge
  (24 of them before the review fixes) nothing passed.
- The paper engine trades BTC and ETH only. Paper trading a passed portfolio needs a multi-asset extension and new
  risk limits, which are an owner decision.

## 8. Independent review (2026-12-27)
A separate read-only reviewer attacked the first version (`c03dc70`) on synthetic panels, before any registration. No
critical finding and no look-ahead in the signals.

The same reviewer checked the fixes (`cb5ea76`): all closed, no new critical, high or medium finding.

| Severity | Finding | Status |
|---|---|---|
| High | A trade threshold of 1 % of the portfolio blocked small positions, so the volatility rules did not follow their targets | Fixed: relative tolerance, entries always trade; tested |
| High | BTT was dropped because of broken base volume, which the study does not use | Fixed and tested; left-out pairs are part of the registration |
| Medium | A panel built with other data rules could be registered | Fixed, tested |
| Medium | The data command did not check the holdout limit | Fixed: hard limit in the code, tested |
| Medium | Order size depended on the fill day's volume | Fixed: previous day's volume, tested |
| Medium | A real overnight fall could be capped at the haircut | Accepted: no such case for an eligible coin in the 16 splits (section 7) |
| Medium | Two processes could register or run at once; the trial count depended on run order | Fixed: the first record counts, all registrations count; tested |
| Medium | "Once" holds per database only | Documented (section 7) |
| Medium | Manual v1 commands ignored the pause | Fixed, tested |
| Low | Zero Sharpe passed a half; library versions missing from the digest; few parameters varied; a missing pegged coin; a misleading extra figure | Fixed |
| Low (second pass) | Harmless parameters could outvote a fragile one in the stability gate | Fixed, tested |
| Low | The variance floor ignores earlier studies; no minimum order size; open holdings are valued without exit costs | Accepted |

## 9. Study v2-002: order flow and funding on a wider universe
Owner decision of 2026-12-28 after v2-001 ended with NO TRADE: a new kind of data, and more coins. Configuration:
`config/study_v2_002.yaml`. Commands: `aiq study data|register|run|status --study v2-002`. Procedure, gates, costs and holdout rules
are those above. **Evaluated once on 2026-12-28: 0 of 3 passed, NO TRADE** (`docs/evidence/STUDY_V2_002.md`).

| | v2-001 | v2-002 |
|---|---|---|
| Information | price and volume | net aggressive buying (spot klines), funding rates of the perpetuals |
| Universe | 30 most traded coins | 100 most traded coins, same volume floor |
| Period | 2019-07 to 2024-12 | 2020-07 to 2024-12 (funding archives start in 2020) |
| Hypotheses | 6 | 3 |
| Error budget | 0.0304 | 0.0076 |
| Hypotheses in the deflated Sharpe | 6 | 9 |

**Data rules.** Funding rates come from the same archive with the same checksum and holdout checks. A rate counts on the UTC day it
settles, so it is known at that day's close, and only if the contract traded that day: after closing a contract the archive goes on
publishing a constant placeholder rate (11,591 such days dropped, 262,584 kept). Holes of up to 5 days in the bar archive are bridged
with the last known volume. Contracts quoted per 1,000 or 1,000,000 coins map to their coin. Coins without a
perpetual cannot be held by `low_funding`; with fewer than 10 coins that have a rate, both funding rules hold cash. The perpetual is
only a source of information: nothing but spot is held. Panel built on 2026-12-28: 480 instruments, 343 with funding, dataset
`8abbf13e941fa2c32eac4ca005fa2c7c27b0190ec7c66f5d7990eb5385ddc78b`. Only coverage, value ranges and the number of names or cash weeks were looked at;
no strategy return was computed. The manifest lists every contract with its coin, dropped days and missing months.

**Place in the error budget.** The configuration names the registration digest of v2-001. Registering or running v2-002 is refused on
a ledger that does not hold it, because an empty ledger would give the easier gates of a first study.

**What it takes to pass.** With 4.5 years, 9 counted hypotheses and the smaller error budget, the deflated Sharpe needs an annual Sharpe
of about 1.5, more than anything v2-001 reached. On SYNTHETIC panels (60 coins):

| Planted edge | Mean Sharpe of the two selection rules | Passed all hard gates |
|---|---|---|
| none (16 panels) | 0.56 | 0 of 48 |
| weak (8 panels) | 1.4 | 5 of 16 |
| medium (8 panels) | 2.3 | 11 of 16 |
| strong (8 panels) | 2.7 | 9 of 16 |

Reproduce with `scripts/study_v2_002_calibration.py`. That even strong edges often fail has a known cause: the deflation uses the spread of the Sharpe ratios inside the study, and a study with one strong and one
weak rule has a wide spread. This rule was fixed in v2-001 and is kept, because relaxing it would make passing easier. A
rejection of v2-002 is therefore weak evidence against a modest edge.

**Further limits.** The same coins and years were used by v2-001. The cited order-flow paper uses flows from several fiat
currencies, not Binance taker volume. The carry paper is about crashes of the market; applying it to the choice of coins is our
extension. The author of these rules knows the broad history of 2020-2024, including the high funding of early 2021.
The archive has no funding for some contracts that did trade: ICP (2021-05 to 2022-06), TLM (2021-07 to 2022-06), BNX (2022-04 to
2023-01) and single months of JUP and QTUM. These coins count as having no perpetual in that time; the gap is not random, because all
three were later relisted or redenominated. The universe now reaches coins with a median daily volume of 3 to 12 million USDT, where the
unchanged 25 bps per side are more optimistic than in v2-001. The code digest now also covers the archive reader and has changed, so
reproducing the registration digest of v2-001 needs commit `56ac3fe`; its dataset id and results do not change.

### Independent review of v2-002 (2026-12-28, before any registration)
No look-ahead and no holdout leak found; no change to a hypothesis, parameter or gate was needed.

| Severity | Finding | Status |
|---|---|---|
| High | Closed contracts kept a placeholder funding rate that the panel took as real | Fixed: only days with trades count; tested |
| High | On a ledger without v2-001 the study would run with the easier gates of a first study | Fixed: refused; tested |
| Medium | An automatic formatter had changed two hash-named evidence files | Restored; evidence is excluded from the linter |
| Medium | Funding missing for some traded contracts | Documented above and listed in the manifest |
| Medium | Tests did not notice a shift by one day while the panel is built | Fixed: every day has its own value in the test |
| Low | Reason for the start date, calibration script, two renamed contracts, manifest and code digest | Fixed |
| Low | Cost assumption for smaller coins | Documented above |

The same reviewer checked the fixes (`fe45a71`): all closed, no open critical, high or medium finding; registration is acceptable.

## 10. Study v2-003: US stocks as industry portfolios
Owner's request of 2026-12-28 to widen the research to stocks. Configuration: `config/study_v2_003.yaml`. Commands: `aiq study
data|register|run|status --study v2-003`. **Evaluated once on 2026-12-28: 0 of 2 passed, NO TRADE (`docs/evidence/STUDY_V2_003.md`).**

**Why industries and not single stocks.** No free source of single-stock prices that includes delisted companies was found, and without
them results look better than they were. The Kenneth R. French data library publishes daily value-weighted returns of 49 industries that
contain every listed US stock, delisted ones included. The archived December-2024 edition ends on 2024-12-31, so nothing of the sealed
holdout is in the file. The files are copyrighted and are not committed; the configuration pins their SHA-256.

| | v2-003 |
|---|---|
| Data | 49 industries, 1969-07 to 2024-12, 13,998 trading days, no gaps; dataset `c86f50394c044d4977452f82514210fe02b1a471aecea145bec8d6c161da028b` |
| Evaluated | 1971-01 to 2024-12, halves split at 1998-01 |
| Returns | in excess of T-bills, dividends included; idle cash earns the T-bill rate |
| Trading | decided at the close of the first trading day of a month, filled at the NEXT close (the library has no opening prices) |
| Costs | 10 bps per side; the 2x stress is a gate, 3x, 5x and 10x (100 bps per side) are reported |
| Benchmarks | value-weighted US market, equal-weighted industries |
| Hypotheses | 2: industry momentum, and trend with 10 % target volatility, both with a 12-month lookback |
| Error budget | study 3: 0.0034; 11 hypotheses counted in the deflated Sharpe |

**This is a replication on published data.** Both effects are known from papers on the same or similar data: momentum in industries since
1999, and a long-only trend strategy on 48 of these industries with a reported Sharpe of 1.39 for 1926 to 2024 (discussed in
arXiv:2412.14361). The trial count cannot account for the search behind published results. A PASS is not out-of-sample evidence;
prospective validation stays mandatory.

**Stricter measurement than in the first two studies** (switched on in the configuration). The Sharpe gate can only become harder;
in 56 synthetic comparisons no hypothesis lost a failed gate, although single statistics can move slightly either way:
- The alpha regression also contains the market and universe returns of the last 5 days. Portfolios of thinly traded stocks react
  partly a day late; with same-day factors only, the missing beta looks like alpha.
- The Sharpe gates use the lower of the daily and the monthly Sharpe, because late reactions make daily returns look too smooth.
- New hard gate: a positive alpha in the second half (1998 on), after the momentum paper was published. Alpha is reported per half.

Low volatility was prepared as a third hypothesis and dropped before registration. An industry can stay among the calmest for decades, so
a few holdings carry most of the profit and the gate on the share of the five largest trades would probably reject the rule whatever its
merit. Changing how that share is measured would make passing easier, which needs an owner decision. With two rules instead of three the other bars fall slightly (the smallest p-value needs t of about
2.93 instead of 3.05); the fixed Sharpe gate of 1.0 still decides. No result existed when the rule was dropped.

Code changes needed for this: trading-day annualisation, monthly decisions, a named benchmark, the measures above and the reader of the
library. For v2-001 and v2-002 all of them keep their old values; their results on synthetic panels are byte-identical. The code digest has
changed again, so reproducing the registration digest of v2-002 needs commit `d15acfc`.

**What it takes to pass.** With 54 years the deflated Sharpe needs only about 0.45. The fixed gate of 1.0 (`config/validation.yaml`) is
now the hard one, and it is unchanged. It is demanding for unleveraged long-only stocks. SYNTHETIC panels with different betas and
volatilities per industry (`scripts/study_v2_003_calibration.py`), gated Sharpe and passes:

| Panels | Industry momentum | Trend |
|---|---|---|
| no edge (8) | 0.24, 0 of 8 | 0.32, 0 of 8 |
| no edge, up to 30 % of returns a day late (8) | 0.27, 0 of 8 | 0.34, 0 of 8 |
| weak edge (4) | 0.48, 0 of 4 | 0.41, 0 of 4 |
| medium edge (4) | 0.78, 0 of 4 | 0.63, 0 of 4 |
| strong edge (4) | 1.26, 4 of 4 | 0.99, 3 of 4 |
| slow trends of the whole market (4) | 0.26, 0 of 4 | 0.40, 0 of 4 |

A real but medium edge would therefore be rejected, almost always by the Sharpe gate alone.

**Limits.**
- All returns, drawdowns and the net return are in excess of T-bills; they are not what an investor's account would show.
- 10 bps per side is realistic for sector funds today and too low before about 2000. Fixed commissions lasted until 1975.
- The portfolios are research constructs. Sector funds exist only since about 1999 and do not match them exactly. The industry scheme was
  designed with hindsight. Trading inside the portfolios and taxes on dividends are not costed. Some industries held few stocks around 1970.
- The library is rebuilt with revised data, so the history is not exactly what was known at the time.
- The platform has no stock broker, market data feed or stock risk limits. Trading a passed study would need all three, which are owner
  decisions.

### Independent review of v2-003 (2026-12-28, before any registration)
No look-ahead, holdout leak, parsing or accounting error found; an independent simulator matched the backtester. A second pass on the
fixes found no critical or high problem; it asked for tests that the new gates decide, and those were added. The second-half gate asks
only for a positive alpha, which a rule without an edge meets about half the time, so read the reported t-value too.

| Severity | Finding | Status |
|---|---|---|
| High | The trade-concentration gate would reject low volatility even with a real edge | Hypothesis dropped; gate unchanged |
| High | Late reactions of thinly traded stocks create false alpha and too high a daily Sharpe | Fixed: lagged factors, monthly Sharpe; tested |
| Medium | Wrong claim that the cost stress covers the early decades | Corrected; 5x and 10x reported |
| Medium | Both-halves gate says little for long-only stocks; decay after publication not visible | Fixed: alpha per half, second half is a gate |
| Medium | Dependence on published results not stated in the configuration | Fixed |
| Medium | Tests missed wrong annualisation and digest coverage | Fixed: every number is recomputed in the test |
| Medium | Calibration table incomplete, panels too simple | Fixed |
| Low | Citations, labels and limits | Fixed |

## 11. Study v2-004: the momentum rule on markets outside the US
Owner's choice of 2026-12-28 after v2-003. Configuration: `config/study_v2_004.yaml`. Commands: `aiq study data|register|run|status
--study v2-004`. **Evaluated once on 2026-12-28: 0 of 1 passed, NO TRADE (`docs/evidence/STUDY_V2_004.md`).**

**Question.** In v2-003 industry momentum had a significant return beyond the market but failed the Sharpe gate. Does the same rule, with
nothing tuned, earn a return beyond the market where this project has not looked yet? The answer is the alpha test. **Passing all gates is
not expected:** a long-only stock portfolio rarely reaches a Sharpe of 1.0, and that gate is unchanged.

| | v2-004 |
|---|---|
| Data | 45 portfolios: Europe, Japan and Asia-Pacific without Japan, each split by company size and book-to-market; US dollars; 1990-07 to 2024-12, 9,002 weekdays, no gaps; dataset `bcc4f0424f62f57a0c970f63de38c8a25f47a9db66104d1314770de845d83403` |
| Evaluated | 1992-01 to 2024-12, halves split at 2008-07 |
| Trading | decided at the close of the first weekday of a month, filled at the NEXT listed close (see holidays below) |
| Costs | 20 bps per side, twice the US study; the net return at 2x is a gate; net return at 3x and 5x and alpha at 2x and 3x are reported |
| Benchmarks | value-weighted developed markets without the US (they contain Canada, the portfolios do not), equal-weighted portfolios |
| Hypothesis | 1: hold the 20 % of portfolios with the best 12-month return |
| Error budget | study 4: 0.0019; 12 hypotheses counted in the deflated Sharpe |
| Measurement | as strict as v2-003: lagged factors, lower of daily and monthly Sharpe, positive alpha in the second half |
| Reported only | the same rule ranked inside each region with equal money per region, so that it cannot move between regions |

**Choices made before any return was computed**
- One hypothesis, so the whole error budget goes to the question asked.
- Industries outside the US are not in the library. Size and book-to-market portfolios are formed once a year, so little trading is hidden
  inside them. The library's ready-made momentum portfolios were not used: their internal trading is large and not visible.
- The two smallest of the five size groups are left out. They are expensive to trade and are priced late.
- 12 months are 261 bars instead of 252 because this library lists every weekday.

**Sealed holdout.** For regions outside the US only the current edition exists (202610), and it runs to October 2026. The reader drops every
row after 2024-12-31 by its date, before any number in it is read; a second check refuses a panel that reaches 2025. A test plants
unreadable text in the sealed rows to prove it. The files are pinned by SHA-256, are copyrighted and are not committed. The library replaces
them every few weeks, so a later rebuild needs the stored copies.

**Power.** SYNTHETIC panels (`scripts/study_v2_004_calibration.py`), 16 per row:

| Panels | Sharpe | Alpha per year | Mean t | Alpha found | All gates passed |
|---|---|---|---|---|---|
| no edge | 0.23 | -1.3 % (costs) | -0.77 | 0 | 0 |
| no edge, 30 % of returns a day late | 0.28 | -1.1 % | -0.66 | 0 | 0 |
| edge 0.02 | 0.37 | 1.5 % | 0.97 | 0 | 0 |
| edge 0.03 | 0.51 | 4.0 % | 2.67 | 7 | 0 |
| edge 0.05 | 0.84 | 10.1 % | 7.31 | 16 | 5 |
| edge 0.08 | 1.39 | 19.8 % | 16.03 | 16 | 15 |

An edge of the size seen in the US (3.6 % a year) would be found in fewer than half of these cases. Scaled from the t-values of v2-003 to 33
years, the chance is about 35 % for the whole-period effect and only about 13 % for the weaker effect since 1998. A missing alpha is
therefore weak evidence against the effect.

**How the result will be read** (fixed now)
- All gates pass: candidate for prospective validation, nothing more.
- Both alpha gates and the 2x-cost gate pass, another gate fails: "momentum across regional size and value portfolios is supported". Output
  stays NO TRADE. The source may be timing of regions and currencies instead of momentum among the portfolios. If the rule inside regions
  has a positive alpha with t above 1.65, momentum among the portfolios is likely; otherwise timing of regions and currencies cannot be
  excluded. Costs alone push that t to about -3 when there is no edge. This report never changes the verdict. The rule may then be one building block of a later, separately registered combination.
- Anything else: not confirmed. The rule is not tested again on other history.

**Limits.**
- Momentum outside the US has been published since 1998, so this is a replication, not out-of-sample evidence. It is not independent of v2-003
  either: the years overlap and stock markets move together.
- Holidays: the library lists every weekday. The fill day was a holiday in Tokyo in 44 of 396 months (20 in January, 15 in May, 9 in
  November), once in Europe and never in Asia-Pacific; in 25 of the 44 the decision day was one too. The simulated trade then gets the last
  local price and earns the reopening move. The effect should be small; its direction is unknown.
- 20 bps is optimistic for the 1990s, for Asia and for markets with a tax on share purchases. At a turnover of about 6 a year, each extra
  20 bps costs about 1.2 % a year. Trading inside the portfolios and other taxes are not costed.
- The edition was built in 2026 from Bloomberg with revised data. How completely it covers companies delisted in the 1990s is not known.
- The T-bill rate in these files is rounded to 0.01 % a day, up to about one percentage point in a single year; over the whole period it
  matches the US file. It largely cancels in the alpha.
- Regions trade at different hours, and returns in dollars include currency moves.
- One day has a suspicious jump (Asia-Pacific ME4 BM3, 1997-10-29, +39 % and -24 % the next day); it is kept as published.

The code digest changed again: reproducing the registration digest of v2-003 needs commit `fc85002`.

### Independent review of v2-004 (2026-12-28, before any registration)
No critical or high finding: no sealed value reaches the panel, no look-ahead, no false alpha in 72 no-edge panels with stale prices or
permanent regional differences. A second pass on the fixes approved
the study for registration.

| Severity | Finding | Status |
|---|---|---|
| Medium | The reading rules claimed more than the test can show; moving between regions alone can pass | Reworded, all cases covered, report inside regions added |
| Medium | A fill at the next close is not possible on Tokyo holidays | Counted and disclosed |
| Medium | Cost level not justified, alpha never stressed | Disclosed; alpha at 2x and 3x costs reported |
| Medium | Tests missed five deliberate errors in the reader and the costs | Fixed: holdout limit built into the reader, tests extended |
| Low | No fixed reading for the report inside regions (second pass) | Fixed above |
| Low | Power, T-bill rounding, data vintage, benchmark scope, old digest | Disclosed |

## 12. Forward watch: two frozen rules on data that do not exist yet
Owner's choice of 2026-12-28 after v2-004. No money, no orders, no paper account. **Frozen by the commit that adds this section to `main`.**

**What is frozen.** The code, configuration, gates and `uv.lock` of commit `c3071cb`, together with this section:

| | Coins | US stocks |
|---|---|---|
| Rule | `order_flow` as in `config/study_v2_002.yaml` | `xs_momentum` as in `config/study_v2_003.yaml` |
| Why this one | Sharpe 1.02 in v2-002, not significant | the only significant alpha so far (v2-003); not confirmed outside the US (v2-004) |
| First data used | 2027-01-01 | 2027-01-01 |
| Measured from | 2027-05-01 (a safe margin after the 90 days of required history) | 2028-02-01 (after the 12-month lookback) |
| Decisions use data to | 2032-04-30 and 2037-04-30 | 2033-01-31 and 2038-01-31 |

**How it is measured.** Only the watched rule is evaluated, daily and after the costs of its study.

| | `order_flow` | `xs_momentum` |
|---|---|---|
| Returns | net of 25 bps per side, no cash rate deducted | net of 10 bps per side, in excess of T-bills |
| Factors of the alpha regression | BTC and equal-weighted universe, same day | US market and equal-weighted industries, same day and 5 lags |
| Standard error, days per year | Newey-West with 10 lags, 365 | Newey-West with 10 lags, 252 |
| p-value | one-sided normal, no Holm step | the same |

`split_half` moves to the middle of the measured data. 12 hypotheses count for the deflated Sharpe. Both are reported and are not part of the
decision below.

**The sealed holdout.** Nothing before 2027 is read, not even to start the signals. The project's holdout has no end date, so data from 2027
on belong to it too. Every report therefore needs the owner's approval and a ledger entry as holdout access.

**Allowed code changes.** Anything else ends the watch of that rule.
- Date limits and the holdout guard for the dates above. Both readers have only an upper limit today; a lower one must be added, so that rows and
  archives before 2027-01-01 are skipped by date, unread.
- Address, hashes and file format of the sources.
- Leaving out funding rates for `order_flow`: the rule does not use them.
- Newer library versions, if the tests of `c3071cb` still pass with them.

The list of excluded pegged coins stays as it is, even if new ones appear.

**Nothing has to run until the first report.** The Binance archive and the French library keep collecting the data. A service would add cost
and risk without adding evidence.

**Error budget.** 2.5 % per rule, 1.25 % per decision, one-sided. This is separate from the budget of the historical studies, and the watch
is never extended or restarted for the same rule.

**Decision**, on all data from the start of the measurement to the dates above:
- *Supported:* alpha after the market (same regression as in the rule's study) with p at most 0.0125, and a positive net return at twice the
  costs. The rule must then pass every gate of `config/validation.yaml` on the same watch data, and after that the mandatory
  prospective validation of `config/prospective.yaml`. No threshold is relaxed for it.
- *Dropped:* the t-value of alpha is below -1 in any yearly report. This can only end a watch early, never pass it.
  Without any edge it happens in about 38 % of watches, with the old edges in 5 to 15 %, so a drop is not a disproof.
- *Otherwise:* the watch continues, and after 10 years it ends as not supported.

**Yearly report** on data to 31 December, once the source has published it: coins from 2028, US stocks from 2029. It shows return, alpha, t-value, costs and drawdown. It decides nothing
except the drop rule.

**What to expect.** Even if the old alpha is real and stays the same, the chance to support it is limited (information ratio taken from
the study's t-value, which is optimistic because the rules were picked for their results):

| Rule | After 5 years | By 10 years | Years for an 80 % chance at a plain 5 % test |
|---|---|---|---|
| `order_flow` | 24 % | 50 % | 13 |
| `xs_momentum`, effect of 1971 to 2024 | 10 % | 23 % | 32 |
| `xs_momentum`, weaker effect since 1998 | 6 % | 13 % | 64 |

The watch is cheap protection against fooling ourselves, not a way to a tradable strategy soon.

**Missing data.** Days are counted on the benchmark series. If more than 5 % are missing, a yearly report decides nothing. If a source is late, a
decision waits for it but keeps its date limit. If the data never become usable, that decision and its 1.25 % are lost.

**Risks.** The sources may stop or revise history; the edition available at the report is used and its hash recorded. The variant of `xs_momentum`
with a 315-day lookback, used only for the stability gate, holds cash until about May 2028.

**Review** (2026-12-28, before freezing): no critical or high finding; 4 medium ones (lower date limit, definition of the rule, regression settings,
date limits of the data) and 4 low ones, all settled above.

## 13. Study v2-005: trend and carry on futures markets

**Question.** Does a published rule of a different kind, long and short across commodities, bonds, currencies, metals, energy and stock
indices, pass the unchanged gates? Owner's request of 2026-12-29. Configuration: `config/study_v2_005.yaml`. One hypothesis.

**Data.** 105 futures markets of the public pysystemtrade repository, one pinned commit, checked by one digest over all files
(`docs/DATA_SURVEY_2026-12-29.md`). Prices run from 1975 to March 2024, so nothing of the sealed holdout exists in them; the reader
refuses it anyway. 20 markets have a year of history in 1980, 32 in 1990, 45 in 2000, 72 in 2010 and 104 in 2024 (without the rouble).
- *Return:* change of the back-adjusted price divided by the price of the held contract the day before. Rolls earn nothing. It is an excess
  return, because a future needs no purchase price.
- *Carry:* price difference between two contracts of the same time stamp, per year and per price.
- *Left out before any return was computed:* 147 files, each with its reason in `docs/evidence/study_v2/v2-005_markets.md`: duplicates, baskets,
  sector and volatility indices, coins, short-term interest rates, two files with wrong prices, less than 783 days of prices, a median cost
  above 30 bps at today's spread (without the higher factors for early years).
- *The rouble* ends on 2022-02-28, including that day's fall: afterwards trading was restricted and the prices are not reliable.

**Rule `trend_carry`.** Decided at the close of the first weekday of a month, filled at the next close with a price.
1. Trend: the mean sign of the returns over 22, 65 and 261 days.
2. Carry: the sign of the mean carry of the last 261 days.
3. Signal: half of each, between -1 and 1.
4. Size: equal risk per group of markets, equal risk per market inside it (65-day volatility), then the whole portfolio scaled to 10 %
   volatility a year from the last 261 days, with contract values of at most 6 times equity in total and once equity per market.
5. Guards against prices that are quiet but not safe: a market is left out while its price stood still on more than half of the last 65
   days, and its volatility counts as at least half of that of the last three years. Without them the always-long
   portfolio would have held up to 80 % of its positions in a dead contract (ethanol, 2022) and up to 42 % in a pegged currency (Brazil, 1997).
   The Brazilian real still sits at the limit of once equity for most of 1997. The guards were set from position sizes only, never from
   returns. They are constants in the code, frozen by its digest, and not varied by the parameter-stability gate.

The parts are the usual ones of the cited papers. They were combined into one rule beforehand, so there is no choice between them later.

**Costs.** Half of today's bid-ask spread plus commission of each market, in price points, on every trade and twice on every roll. Until
1992 six times that, until 2002 twice, never below 1 bp. The factors follow the order of magnitude of the cost table in Hurst, Ooi and
Pedersen; they were set from memory and not checked against the paper. The median is about 28 bps in 1980, 10 in 2000 and 2 in 2010.

**Gates.** All of `config/validation.yaml`, unchanged, with the stricter measurement of v2-003 (lower of the daily and the monthly Sharpe).
- *Alpha* is measured against the US stock market and against the same portfolio held always long (before costs), today and 5 days back.
  Error budget of the fifth study: p at most 0.00122. The deflated Sharpe counts all 13 hypotheses.
- *Second half* starts in 2010, after the sample of the main trend papers, not in the middle. Its alpha must be positive.

**What to expect** (`scripts/study_v2_005_calibration.py`, SYNTHETIC, 8 runs per row, with one frozen and one pegged market):

| Planted edge | Mean Sharpe | Alpha found | All gates |
|---|---|---|---|
| none | -0.19 | 0 of 8 | 0 of 8 |
| weak | 0.18 | 0 of 8 | 0 of 8 |
| medium | 0.39 | 2 of 8 | 0 of 8 |
| strong | 0.63 | 8 of 8 | 0 of 8 |
| very strong | 1.10 | 8 of 8 | 7 of 8 |

The statistics can see an edge from a Sharpe of about 0.5. The binding gate is the fixed Sharpe of 1.0. A
[2026 preprint](https://arxiv.org/abs/2607.01550) reports, before costs, a Sharpe of 0.70 for a 50-day trend in 1995 to 2009 and 0.40 after.
Failing on that gate alone is therefore a likely outcome.

**Limits.**
- *Replication, not out-of-sample.* Both effects were published on largely the same markets and years.
- *Hindsight in the markets.* The collection holds what one trader follows today. Markets that
  died earlier are missing; ethanol and the rouble are the only ones that stopped during the sample. For a long-short rule the direction of this bias is unknown.
- *Prices.* One price per day at different hours per market; back-adjusted by the collector. On 3.4 % of days a market has no price: it is not
  traded then and its return arrives later. This makes volatility look a little too low.
- *Single prices.* A few look wrong or are dated a day late (FTSECHINAH 2021-07-21, IRS 2015-12-02; silver, franc and US30 in some years).
  They are kept: removing prices by eye would be a choice made with hindsight.
- *Few markets early.* In 1980 there is one bond market and no energy or stock index; one market then carries the risk of its whole group.
- *Pegs.* The guards shrink a pegged currency's position but do not remove it.
- *Costs* of the past are estimates, spreads widen in a crisis, and whole contracts, margin calls and currency moves of foreign profits
  are not modelled. Holding 105 markets in whole contracts needs a large account, much more than coins do.
- *No way to trade it.* The platform has no futures broker, data feed, paper engine or risk limits for shorts and leverage. A PASS would be
  a research candidate and lead to owner decisions, not to orders.

**Review** (2026-12-29, before registration). First pass: 1 high finding (frozen and pegged prices, now guarded), 4 medium (pegs, unexplained
market list, gaps in the tests, wrong statement about dead markets) and 6 low ones, fixed or disclosed above.
Second pass: approved for registration, 4 low points on wording and one test, settled.

## 14. Study v2-006: value, profitability and investment, long minus short

**Question.** Do stock portfolios chosen with the help of company accounts pass the unchanged gates after realistic costs? Owner's choice of
2026-12-29 after v2-005. Configuration: `config/study_v2_006.yaml`. One hypothesis.

**Data.** Daily factor returns of the Kenneth R. French library: the US from July 1963 (archived December-2024 edition), Europe, Japan and Asia
without Japan from July 1990 (edition 202610; rows after 2024-12-31 are dropped by their date before a number is read). Three factors per
region, each long one group of stocks and short the opposite one:
- *Value (HML):* cheap against expensive by book value.
- *Profitability (RMW):* robust against weak operating profit.
- *Investment (CMA):* cautious against aggressive growth of assets.

Value also uses the stock price. The size factor is left out because it uses no accounts, and momentum because v2-003 and v2-004 tested it.

**Rule `accounting_factors`.** Hold all of them, always. No forecast and no timing, so there is nothing to tune.
1. Equal risk per region with a year of history, equal risk per factor inside it (65-day volatility, guards of section 13).
2. Whole portfolio scaled to 10 % volatility from the last 261 days, with at most 3 times equity long and 3 times short, and at most once equity
   per factor and region. These limits bind in most months of nearly every decade, so the real volatility is usually 4 to 8 %, not 10 %.
3. Decided at the close of the first weekday of a month, filled at the next close.

**Costs** (assumptions, set from memory of the literature, not checked against a paper; no return was looked at).
- Trading one side: 25 bps in the US, 35 in Europe and Japan, 50 in Asia. Four times that until April 1975, twice until March 2001. A change of a
  position trades both sides.
- Yearly rebuilding: at the end of June the library chooses the stocks anew. Half of the value and profitability portfolios and all of the
  investment portfolio are assumed to be replaced, paid on the first weekday of July.
- Borrowing the stocks sold short: 0.5 % a year. The cost stress multiplies this fee as well.

**What counts as a trade.** Every factor is held for decades, so by the definition of the earlier studies the whole study would have 12 trades, and the
gate "the five best trades earn at most 60 % of all gains" would reject any result, good or bad. Here a trade is one factor in one region from
one July to the next, when its stocks are chosen anew: 489 trades. The threshold stays the same. **This makes the gate easier
to pass, so by section 10 it needs the owner's decision;** the study is registered only after an explicit yes, recorded in
`docs/evidence/STUDY_V2_006.md`. On synthetic data the share stays below 20 % even without any premium, so here the gate tests
little. The minimum number of trades is met by the calendar. The profit factor of a profitable rule becomes stricter, because losing years
count. The definition was chosen on synthetic data before any real return was computed.

**Gates.** All of `config/validation.yaml`, unchanged, measured as in v2-003.
- *Alpha* is measured against the US stock market and against the average of the US and the other developed markets (the US alone before July 1990),
  today and 5 days back. Sixth study: p at most 0.00084. The deflated Sharpe counts all 14 hypotheses.
  The rule holds almost no stock market, so its alpha is close to the premium of the factors itself. It is easier to find than in v2-005, where
  the benchmark held the same markets.
- *Second half* starts in 2010 as in v2-005. Its alpha must be positive. This is not a period after publication for profitability and
  investment, which became standard with the paper of 2015.
- *Parameter stability* says almost nothing here: the rule has only three settings, all about size, and their variants are nearly the same portfolio.

**What to expect** (`scripts/study_v2_006_calibration.py`, SYNTHETIC, 8 runs per row; the premium is the Sharpe of each single factor before
costs):

| Premium | Mean Sharpe | Alpha found | All gates |
|---|---|---|---|
| none | -0.68 | 0 of 8 | 0 of 8 |
| 0.3 | -0.07 | 0 of 8 | 0 of 8 |
| 0.5 | 0.32 | 8 of 8 | 0 of 8 |
| 0.7 | 0.72 | 8 of 8 | 0 of 8 |
| 0.9 | 1.11 | 8 of 8 | 8 of 8 |

Every single factor would need a Sharpe of about 0.9 before costs, in every region and over the whole time. Published values are mostly well below
that, so failing the Sharpe gate is the likely outcome.

**Limits.**
- *Replication.* These factors were defined on much of these data and are among the best known in finance. Value is widely reported to have been
  weak after 2007. The rule was written with that knowledge, which is why it neither drops nor times value.
- *Revised data.* The library recalculates history with every edition, and accounts are used with a delay of at least six months, but not in
  the form first published.
- *Not the traded thing.* The portfolios hold thousands of stocks, small ones included, long and short. The costs are one number per region.
  Short selling was not possible everywhere all the time.
- *No way to trade it.* The platform has no stock broker, no short selling and no limits for it. A PASS would lead to owner decisions, not to orders.

**Review** (2026-12-29, before registration). First pass: 1 high finding (the definition of a trade needs the owner's decision), 3 medium (borrowing
fee outside the cost stress, stability gate nearly empty, gaps in the tests) and 6 low ones, fixed or disclosed above.
Second pass: approved for registration once the owner's yes to the definition of a trade is recorded; 4 low points, settled.

## 15. Study v2-007: currencies that are cheap by purchasing power

**Question.** Does buying undervalued and selling overvalued currencies pass the unchanged gates? Owner's choice of 2026-12-29 after v2-006. The
recommendation was not to run it, because the odds are very small (`docs/DATA_SURVEY_2026-12-29.md`). Configuration:
`config/study_v2_007.yaml`. One hypothesis.

**Data.**
- *Returns, rolls and costs:* 13 currency futures against the dollar from the files of v2-005 (same commit, same rules as section 13).
  They include the difference of interest rates. CAD and CHF start in 1972, GBP in 1975, JPY in 1977, AUD in 1987, the others between 1995 and 2015.
- *Left out before any return was computed:* CLP, CZK, IRS, PLN and the rouble (no rate of the Federal Reserve in the source), CNH and SGD (quoted the
  other way round, short), and the crosses EURCHF, GBPEUR and YENEUR.
- *Exchange rates:* monthly averages of the Federal Reserve since 1971. Before 1999 the euro is the German mark at the fixed conversion rate.
- *Consumer prices:* yearly index of the World Bank since 1960; German prices for the euro.
- *Holdout:* the last two files run past 2024. Later rows are dropped by their date before a number is read. The futures end in March 2024.
- *Check of the join:* monthly futures prices and exchange rates move together (correlation 0.97 to 1.00 per currency, no shift by a month).

**Rule `currency_value`.** Decided at the close of the first weekday of a month, filled at the next close with a price.
1. Real exchange rate: price of the currency in dollars, corrected for consumer prices in both countries. A month counts once it is over, prices of
   a year from April of the next year.
2. Value: the mean real rate of the year around the day five years ago against the latest one. The more it fell, the cheaper the currency.
3. Signal: rank among the currencies with a year of prices and a value, from -1 (dearest) to 1 (cheapest). At least four are needed.
4. Size: equal risk per currency times its signal, with the guards and the scaling to 10 % volatility of section 13, at most 4 times equity
   in total and once equity per currency.

The five-year window is the published one. Long and short risk cancel by rank, not exactly in dollars: the net position is typically 15 % of the
gross one. From position sizes only: the gross position is about twice equity until 2000 and close to the limit of 4 since 2010, the limit per currency
binds in 30 % of the months, and the expected volatility is 7.6 % or more in 95 % of them.

**Costs.** As in section 13, never below 1 bp: median 4.5 bps in the 1980s, 1.6 in the 1990s and about 1 since.

**What counts as a trade.** Unchanged since v2-001: a period with the same direction in one market, about 260 of them. No new definition is needed.

**Gates.** All of `config/validation.yaml`, unchanged, measured as in v2-005.
- *Alpha* is measured against the US stock market and against the same currencies held always long (before costs), today and 5 days back. Seventh
  study: p at most 0.00062. The deflated Sharpe counts all 15 hypotheses.
- *Second half* starts in 2010, as in v2-005 and v2-006. Its alpha must be positive.

**What to expect** (`scripts/study_v2_007_calibration.py`, SYNTHETIC, 8 runs per row; the premium is the yearly Sharpe of the cheapest
currency before costs, with the opposite sign for the dearest one):

| Premium | Mean Sharpe | Alpha found | All gates |
|---|---|---|---|
| none | -0.02 | 0 of 8 | 0 of 8 |
| 0.15 | 0.25 | 1 of 8 | 0 of 8 |
| 0.3 | 0.55 | 5 of 8 | 0 of 8 |
| 0.45 | 0.82 | 8 of 8 | 0 of 8 |
| 0.6 | 1.08 | 8 of 8 | 6 of 8 |

Published Sharpe ratios of currency value are about 0.4 to 0.5, and 0.8 to 0.9 for a version corrected for economic fundamentals, which is not tested here (both
read from search extracts, not from the papers).
Failing the Sharpe gate is the likely outcome.

**Limits.**
- *Replication.* The effect was published on largely the same currencies and years.
- *Seen before.* v2-005 already showed that trend and carry on currencies lost money after 2010 (reported only). The rule was fixed without using this.
- *Few currencies early.* Until 1988 there are four, until mid-1998 five (the middle one is not held). The ranks then mean little, and one currency can carry the result.
- *Hindsight in the markets.* The list is what one trader follows today; the legacy currencies of the euro are missing.
- *Revised prices.* Consumer prices are today's version, not the first published one. For yearly price levels the revisions are small against
  exchange rates. Germany stands for the whole euro area.
- *Brazil* got new money in July 1994. Its real rate is used only from April 1996, when the known price level (1995) is the first one wholly after the
  reform, so its first position comes in autumn 2001. Mexico's high inflation of 1995 reaches the price level up to 15 months late.
- *Not only value.* The alpha does not control for carry or trend in currencies, so a PASS could partly come from these.
- *Costs* use the spreads of 2024 and are mostly at the floor of 1 bp; for emerging markets in a crisis that is optimistic. The gate at twice the
  costs stays.
- *No way to trade it.* The platform has no futures broker, no short selling and no limits for it. A PASS would lead to owner decisions, not to orders.

**Review** (2026-12-29, before registration). First pass: no critical or high finding, 4 medium (Brazil's currency reform inside the price level, a
dataset id that depended on the processor, gaps in the tests, a style error) and 4 low ones, fixed or disclosed above.
Second pass: approved for registration once the owner has approved the evaluation; 3 low points, settled.
