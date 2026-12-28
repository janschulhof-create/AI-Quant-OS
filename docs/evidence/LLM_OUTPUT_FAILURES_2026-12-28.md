# Failed Claude calls, 2026-12-19 to 2026-12-28

Source: read-only check of `llm_usage` on the owner's laptop on 2026-12-28, compared with the code at `2d13a56`.
Cost of the 15 failures: about 0.31 USD.

## What failed
| Agent | Model | Failure | Calls |
|---|---|---|---|
| market_intelligence | Haiku 5.5 | cut off at the limit of 2,500 output tokens | 7 |
| strategy_developer | Sonnet 5.5 (2), Haiku 5.5 (2) | cut off at the limit of 6,000 output tokens | 4 |
| market_intelligence | Haiku 5.5 | `key_events.5.fact` over 400 characters | 1 |
| market_intelligence | Haiku 5.5 | 13 `key_events`, limit 12 | 1 |
| quant_research | Sonnet 5.5 | `reject_reason` over 800 characters | 1 |
| alpha_discovery | Sonnet 5.5 | second hypothesis filled with the placeholder "x" | 1 |

The fallback model recovered 11. The four strategy_developer failures were one task: 2 task attempts x 2 models,
within three minutes. It ended without a result.

Output tokens of successful calls:

| Agent, model | Calls | Median | P95 | Max |
|---|---|---|---|---|
| market_intelligence, Haiku 5.5 | 35 | 1,830 | 2,294 | 2,453 |
| market_intelligence, Sonnet 5.5 | 11 | 1,740 | 1,996 | 2,063 |
| strategy_developer, Sonnet 5.5 | 24 | 1,917 | 4,169 | 4,749 |
| strategy_developer, Opus 5.5 | 6 | 3,484 | 3,941 | 4,033 |

## Causes in the code
1. `max_tokens` limits thinking plus answer. The gateway sends no `thinking` setting, so these models think by default.
   For market_intelligence the largest success (2,453) is at the old limit (2,500).
2. After a cut-off, the fallback model and the next task attempt used the same limit and effort.
3. The API does not enforce `maxLength` / `maxItems`; the SDK only mentions them in the description. One sentence too
   many rejected a whole paid reply. The real run of 2026-12-12 had the same failure.
4. The stored error detail was cut in the middle, so two of the four alpha_discovery errors are lost.

## Changes
- Limits: market_intelligence 5,000, strategy_developer 12,000. quant_research goes from 5,000 to 8,000, because a
  successful Haiku reply on 2026-12-12 used 4,463. The timeout stays at
  180 s: 12,000 tokens take about 120 s at the slowest speed recorded on 2026-12-12 (Opus, about 100 tokens/s).
- After a cut-off, the fallback model is asked with one step less effort. This does not help market_intelligence, which
  already runs at `low`, and a repeated task attempt starts again at the normal effort.
- Descriptive text and lists keep the wanted length in the field description and get a generous enforced limit. Nothing
  is cut, so the claim check still sees the full text. Code, parameters and entry/exit/sizing rules stay strict.
- The stored detail lists the failed fields (up to 440 characters) without the model's text.
- The placeholder hypothesis is still rejected on purpose: it is not a usable answer.

## Budget
The caps of 2 USD/day and 30 USD/month, the per-agent daily token budgets and the reservation mechanism are unchanged.
The amount reserved per call follows `max_tokens`, so it rises while a call is open: for example strategy_developer on
Opus from 0.12 to 0.24 USD of output, on Sonnet from 0.06 to 0.12 USD. Billing is by tokens actually used. Close to a cap, a
call is therefore refused somewhat earlier than before. A timed-out call is charged at its worst case, so a series of
timeouts uses up the daily cap about twice as fast and pauses AI research earlier; the cap itself holds.

## Not verified
- No real API call was possible from the development container (HTTP 403), so the effect must be confirmed from `llm_usage`
  on the laptop after the update.
- The data do not show how long the cut-off replies would have been. For market_intelligence the tight limit explains
  the failures well. For strategy_developer the four failures belong to one task, so the higher limit may not be
  enough for a similar design.

## Independent review
A separate reviewer found no critical or high defect, 2 medium and 5 low. Both medium findings came from a first version
that shortened long text: a cut claim could pass the claim check, and omitted risk warnings were not visible. That
version was replaced by the generous limits above. The timeout increase was withdrawn, and the statements about effort,
timeouts and error details were corrected.
