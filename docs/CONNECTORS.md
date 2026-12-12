# CONNECTORS — Phase 0 discovery and integration plan (2026-12-12)

Core rule (§27.4): the deployed platform must run without Claude Code or claude.ai. Connectors available in an
interactive Claude session are **development aids only**. Runtime integrations are direct, independently configured
API clients registered in `config/connectors/`.

## 1. What was actually found
### claude.ai connectors on the owner's account (checked with the connector listing tool)
| Connector | State | Relevance |
|---|---|---|
| Supabase | connected | Possible managed PostgreSQL for the registry (Phase 5 deployment option). Not used: local Postgres suffices; hosted DB = data residency + cost decision for the owner. |
| Vercel | connected | Possible hosting for the Next.js dashboard (Phase 5). Requires auth in front of a financial dashboard. |
| Sentry | sign-in expired | Error tracking (Phase 5). Needs reconnect for dev use; runtime would use the Sentry SDK + DSN. |
| Zoho Mail | connected | Email reports (Phase 5) via SMTP at runtime, not via the connector. |
| Gmail | setup incomplete | Same as above. |
| Buffer, Garmin, Strava | connected | Not relevant. |

### Connector directory search
Keywords: crypto market data, exchange trading, financial news, arxiv research, telegram, postgres.
Found: Neon/Blaze SQL (databases), MT Newswires (financial news, commercial), Financial Datasets (equities),
Zapier/AnythingMCP (generic relays incl. Telegram). **No crypto exchange or crypto market-data connector was found.**
The search covers only part of the directory.

### Build-environment network (this development container)
Reachable: PyPI, GitHub raw content, `*.amazonaws.com` (Binance archive S3 origin), Docker Hub.
Blocked: `api.binance.com`, `api.kraken.com`, `data.binance.vision`, and GitHub API access to the reference repos.
This limits development only. The deployed system needs its own egress to exchange APIs.

### Tools in the development session
Shell with Python 3.13/uv, Node 22, Docker 29, PostgreSQL 16, web search/fetch, a cloud browser and the owner's linked
desktop. Claude Code skills available include claude-api (Anthropic SDK reference), dataviz and code-review.

## 2. Prioritised integration plan
| Pri | Integration | Type | Phase | Cost | Status / needs |
|---|---|---|---|---|---|
| P0 | Binance public archive | direct HTTPS | 1 | free | **Done**, checksummed |
| P1 | CCXT (pinned 4.5.x) public endpoints for recent bars | library | 4 | free | Needs runtime egress; no keys for public data |
| P1 | Anthropic API via Claude Agent SDK / `anthropic` SDK | direct API | 2 | **paid** | Needs owner approval + budget + API key |
| P1 | Telegram Bot API | direct HTTPS | 5 | free | Needs bot token + chat id from owner |
| P2 | Exchange paper/testnet trading (e.g. Binance Spot Testnet via CCXT sandbox) | library | 4 | free | Needs testnet keys + jurisdiction check |
| P2 | arXiv API, Semantic Scholar API | direct API | 3 | free (rate-limited) | Research agent sources; content is untrusted |
| P2 | Sentry SDK | SDK | 5 | free tier | DSN from owner |
| P3 | GitHub (repo for this project) | git | now | free | **Owner action: create a private repo and attach it** |
| P3 | Supabase / Vercel | managed hosting | 5 | free tier → paid | Owner decision |
| P3 | News/sentiment feeds | API | 3+ | often paid | Licence + timestamp guarantees needed |
| — | Live exchange trading keys | — | 7 | — | Not before explicit owner authorization |

## 3. Custom MCP servers (§27.5)
Planned for Phase 2/3 as thin wrappers over the deterministic services: `registry` (read + submit hypothesis),
`research` (run backtests on dev split only), `market_data` (read), `risk` (read-only explain). They are exposed only to
runtime agents through the tool gateway, and never expose execution or limit changes.
