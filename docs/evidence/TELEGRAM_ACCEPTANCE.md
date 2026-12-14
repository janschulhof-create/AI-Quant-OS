# Evidence: notification-only Telegram integration (§6.14, §17, §27.2)

Owner instructions 2026-12-14: "Telegram must initially be a notification-only integration"; never request bot
credentials in chat; use a test adapter until the owner provides a token.

**Status:** implemented and tested with a TEST ADAPTER (`RecordingAdapter`) and a mocked Telegram API
(`httpx.MockTransport`). **No real message has been sent**: there is no bot token yet, and `api.telegram.org` is
not reachable from the development container (proxy refusal). Real delivery is a configuration step on the
server (below); the code path is the one exercised by the mocked tests.

## What it does

- `src/aiq/notifications.py`, `config/notifications.yaml`, migration `0009_notifications`, scheduled task
  `notify_dispatch` (every 5 minutes), CLI `aiq notify status | collect | dispatch | test [--dry-run]`.
- Sources (trusted, append-only records only): execution events with severity warning/incident (kill switch,
  unknown submissions/fills, reconciliation problems), AI agent availability changes (budget, outage, auth
  pauses), lifecycle transitions (paper, suspension, retirement, live-path states), prospective validation
  verdicts, permanently failed tasks, and written periodic reports ("report ready").
- Messages come from fixed templates with whitelisted fields; free text from external content (papers, news,
  Market Intelligence, LLM output) is never forwarded. Links, control, bidi and zero-width characters are removed;
  known secret values and secret-shaped strings are redacted; plain text, no parse mode, link previews off;
  length-capped; every message is labelled `paper/simulated` and "replies are not read".

## Security properties (tested)

| Property | Test (`tests/unit/test_notifications.py`) |
|---|---|
| Outbound only: no `getUpdates`, webhook or command path; the adapter's only public method is `send` | `test_the_telegram_adapter_is_outbound_only` |
| Request format: `sendMessage`, plain text, no link previews | `test_telegram_request_is_plain_text_without_link_previews` |
| Token never in errors, repr, task errors or logs (httpx request logging lowered to WARNING; token pattern also matches `/bot<token>/` URLs) | `test_the_token_never_appears_in_errors`, `test_unexpected_adapter_errors_never_leak_the_url`, `test_secret_patterns_cover_telegram_tokens_also_inside_urls`, `test_task_errors_are_redacted_before_they_are_stored` |
| Credentials only from environment / `<NAME>_FILE` / `.env`; nothing is sent without them | `test_credentials_come_only_from_the_environment_or_files`, `test_without_credentials_nothing_is_sent_and_items_expire` |
| Only whitelisted fields; links and spoofing characters removed | `test_first_run_does_not_replay_history_then_new_trusted_records_are_notified`, `test_bidi_and_zero_width_characters_are_removed`, `test_rendered_messages_are_redacted_capped_and_labelled` |
| Durable, idempotent, append-only; no history flood on first run | `test_dispatch_sends_once_and_records_every_delivery`, `test_outbox_and_deliveries_are_append_only`, first-run test |
| Concurrent dispatchers never send the same attempt twice (unique CLAIMED row) | `test_concurrent_dispatchers_never_send_the_same_attempt_twice` |
| Bounded retries, expiry, provider 429 stops the run without counting as a failure | `test_failed_deliveries_are_retried_a_bounded_number_of_times`, `test_provider_rate_limit_stops_the_run` |
| Hourly cap never holds back critical items; one "held back" notice | `test_own_rate_limit_holds_back_and_reports_once` |
| Prospective verdicts and suspensions notified; PASS labelled "not live authorisation" | `test_prospective_verdicts_and_suspensions_are_notified` |
| Disabled configuration sends nothing | `test_disabled_configuration_sends_nothing` |

## Independent review

`risk-security-auditor` review of the first version: 2 High, 5 Medium, 4 Low findings, all fixed:
execution `incident` severity was not notified (High); the token regex did not match tokens inside URLs, which
httpx logs at INFO (High); cursor and outbox now in one transaction; rescans of a margin below the cursor (ids can
commit out of order), bounded by the lookback; unique per-attempt claims; critical-first ordering and cap
exemption, 429 not counted as failure; all adapter exceptions converted without the URL and task errors
redacted; links and bidi/zero-width characters removed; first-run start at the lookback window with
insert-if-absent cursors; no table creation outside migrations; HTTP clients closed; missing config keys use
defaults.

## Enabling real delivery (owner action, credentials never in chat)

1. In Telegram, create a bot with @BotFather (free) and send it one message from your account; look up your
   numeric chat id once on your own machine (for example with the Bot API `getUpdates` method of your bot, or a
   chat-id helper bot). The platform itself never reads updates.
2. On the server, add the variables `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` to the gitignored `.env` (or a
   Docker secret via `TELEGRAM_BOT_TOKEN_FILE`). Never paste them into chat, tickets or the repository.
3. `aiq notify status` shows `credential_present: true`; `aiq notify test` sends one test message.

## Safety invariants (unchanged)

No inbound control path; no paid service; validation thresholds, risk limits, API caps (2/30 USD), Full Autonomy
(disabled), `live_venue_available: false` and live capital 0 unchanged.

## Merge record
- PR #19 tested head `c7d1325` (required checks green), squash-merged with the owner's approval on 2026-12-14 as
  `2cb4132`; main CI green afterwards.
