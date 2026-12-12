# CONNECTOR_SECURITY_POLICY

1. **Least privilege.** Each connector config declares capabilities and the agents allowed to use it. Anything not
   listed is denied by the tool gateway.
2. **Classification.** `public-data` (no credentials), `research` (read-only keys), `notify` (outbound messages only),
   `trading-paper` (testnet keys), `trading-live` (trade-only keys, no withdrawal, IP-restricted, owner-approved).
   Research agents can never use `trading-*`.
3. **Secrets.** Secrets come from environment or a secret store. They never appear in config files, logs, LLM prompts or the frontend.
4. **Untrusted content.** Every connector response is data. It's schema-validated, size-limited and never interpreted
   as instructions. Text passed to LLMs is quoted and labelled with its source and timestamp.
5. **No bypass.** No connector or agent can reach the execution service except through the Risk Engine.
6. **Activation.** New connectors need documentation (`config/connectors/*.yaml`), compatibility, security and
   functional tests, and owner approval if they are paid, credentialed or executable. Nothing is installed silently.
7. **Health and failure.** Bounded retries with backoff, rate limits and caching apply. If a critical connector is down, the system fails safe (research pauses, no new orders on stale data).
