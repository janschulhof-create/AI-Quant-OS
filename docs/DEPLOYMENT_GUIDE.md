# Deployment guide: AI Quant OS on a clean Linux VPS (paper trading and research only)

Status: 2026-12-14. Scripted path: `infrastructure/vps/bootstrap.sh` (host preparation, §2–3, as root, once) and
`infrastructure/vps/deploy.sh <tested commit>` (install or update, §4–6 and §9, as `aiq`). The manual steps below
are what the scripts do.
- This package is **prepared and tested on an isolated staging environment** (the GitHub Actions `docker` job, see "Staging verification").
- It has **not been deployed to the owner's server**. Deployment requires the owner's authorisation.
- Real-money trading is impossible in this configuration: there is no live venue, `AIQ_LIVE_TRADING_ENABLED=false`, Full Autonomy Mode is `disabled`, and the mandate is 0 USD.

## 1. Server

| Item | Recommendation |
|---|---|
| OS | **Ubuntu Server 24.04 LTS** (x86_64), fully patched. Debian 12 also works with the same steps. |
| CPU / RAM | 4 vCPU / 8 GB RAM minimum. Use 8 vCPU / 16 GB for faster research cycles. The orchestrator is limited to 3 CPU / 6 GB by default. |
| Disk | 80 GB SSD: data about 5 GB, PostgreSQL about 5–20 GB per year, plus reports, images and backups. |
| Network | Outbound HTTPS to `s3-ap-northeast-1.amazonaws.com` (historical archives), `data-api.binance.vision` (public klines), `api.exchange.coinbase.com` (reference prices), `api.anthropic.com` (AI research), and `api.openalex.org`, `api.crossref.org`, `export.arxiv.org`, `api.github.com` (literature), optionally `api.telegram.org` (notifications). Inbound: SSH only. |
| Location | A jurisdiction where Binance public market data is reachable. `data-api.binance.vision` serves public data only; no account is needed. |

## 2. Software prerequisites

```bash
sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get install -y ca-certificates curl git ufw unattended-upgrades postgresql-client
# Docker Engine + Compose plugin from Docker's official repository (docs.docker.com/engine/install/ubuntu/)
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt-get update && sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
docker --version && docker compose version     # Docker >= 27, Compose >= 2.29 (needs `--wait`)
```

Create an unprivileged service user:

```bash
sudo adduser --disabled-password aiq
sudo usermod -aG docker aiq
```

Membership in the `docker` group equals root on the host, so only operators get shell access as `aiq`.

## 3. Firewall and SSH

```bash
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow OpenSSH && sudo ufw enable
```

- SSH: allow key authentication only (`PasswordAuthentication no`, `PermitRootLogin no` in `/etc/ssh/sshd_config`).
- PostgreSQL (5432) and the dashboard (8765) are published on `127.0.0.1` only (`docker-compose.yml`), so they are never exposed.
- Docker-published ports bypass ufw. That is why the compose file binds to 127.0.0.1. Never change it to `0.0.0.0`.

## 4. Install (reproducible)

```bash
sudo -iu aiq
git clone https://github.com/janschulhof-create/AI-Quant-OS.git app && cd app
git checkout <tested release commit>          # the exact commit listed in docs/evidence/FINAL_INTEGRATION_ACCEPTANCE.md
mkdir -p data reports backups secrets && chmod 700 backups secrets
sudo chown -R 10001:10001 data reports        # container user uid 10001
```

### Environment (`.env`, never committed)

```bash
umask 077
cat > .env <<EOF
AIQ_POSTGRES_PASSWORD=$(openssl rand -base64 32 | tr -d '/+=')
AIQ_DASHBOARD_TOKEN=$(openssl rand -hex 32)
AIQ_LLM_ENABLED=true
AIQ_IMAGE_TAG=$(git rev-parse --short HEAD)
EOF
```

**Anthropic key: as a Docker secret file, never in `.env` or the shell history.**
1. Paste the key into the file with an editor: `nano secrets/anthropic_api_key`, then `chmod 600 secrets/anthropic_api_key`.
2. In `docker-compose.yml`, enable `ANTHROPIC_API_KEY_FILE` and `secrets: [anthropic_api_key]` for the orchestrator.

Budget caps (2 USD/day, 30 USD/month) are enforced by the platform (`config/agents/llm.yaml`). Also disable automatic credit purchase in the Anthropic console.

Exchange credentials are **not** used. Leave `EXCHANGE_API_KEY` / `EXCHANGE_API_SECRET` unset. Public market data needs none.

### Owner public key

`config/owner_keys.yaml` contains only public keys and is mounted read-only. The private key never comes to the server (`docs/OWNER_KEY_SECURITY_GUIDE.md`).

## 5. Build, database, migrations, data

```bash
docker compose build                                           # image aiq:<tag>
docker compose up -d postgres && docker compose up migrate     # additive Alembic migrations, then exits 0
docker compose run --rm migrate /app/.venv/bin/aiq db current  # must print the head revision
docker compose run --rm orchestrator /app/.venv/bin/aiq data-build      # historical Binance archives, SHA-256 verified
docker compose run --rm orchestrator /app/.venv/bin/aiq market-data-check --require-fresh   # public real-time data
```

- PostgreSQL is initialised by the official image on first start (volume `pgdata`).
- The runtime never creates or drops tables on PostgreSQL. Only the `migrate` one-shot does, and only additively.
- Optional: apply the least-privilege role `infrastructure/postgres/roles.sql` and point the runtime at `aiq_runtime` (`docs/BACKUP_AND_RECOVERY.md`).

## 6. Start and verify

```bash
docker compose up -d --wait            # postgres, migrate, orchestrator, dashboard; waits for health checks
docker compose ps                      # all "healthy"; migrate "exited (0)"
docker compose exec orchestrator /app/.venv/bin/aiq health --orchestrator
docker compose exec orchestrator /app/.venv/bin/aiq status
```

| Concern | Implementation |
|---|---|
| Restart policy | `restart: unless-stopped` for postgres, orchestrator, dashboard |
| Health checks | postgres `pg_isready`; orchestrator `aiq health --orchestrator` (DB, schema at head, heartbeat younger than 180 s); dashboard `GET /healthz` |
| Resource limits | orchestrator `AIQ_ORCHESTRATOR_CPUS` / `AIQ_ORCHESTRATOR_MEMORY` (default 3 CPU / 6 GB), dashboard 1 CPU / 1 GB, postgres 1 GB |
| Persistent storage | `pgdata` volume (database), `./data` (market data, models), `./reports` |
| Logs | json-file driver, 20 MB × 5 files per container (`x-logging`) |
| Hardening | read-only root filesystem, tmpfs `/tmp`, `cap_drop: ALL`, `no-new-privileges`, non-root uid 10001 |
| Live trading | `AIQ_LIVE_TRADING_ENABLED=false` fixed in compose; the paper stack refuses the live environment |

### Operational monitoring (System Guardian, §6.14)
- Inside the orchestrator: the hourly `system_health` task runs every Guardian check, records an append-only
  `guardian_runs` row, queues alerts and does the bounded recovery steps (`docs/OPERATIONS_RUNBOOK.md`).
- Dead-man check from the HOST, outside the orchestrator, so a stopped scheduler or a dead worker is still announced
  (as user `aiq`, `crontab -e`; `docker compose run` uses the same `.env`, so Telegram credentials apply):
  ```
  */15 * * * * cd ~/app && docker compose run --rm -T orchestrator /app/.venv/bin/aiq guardian check --notify --no-recover > /dev/null 2>&1
  ```
  Exit code 2 means CRITICAL. With the database down the command still answers and, with a Telegram credential,
  sends one direct message (the outbox lives in the database).
- On the owner's Windows laptop the same command can run from Task Scheduler every 15 minutes
  (`docker compose run --rm -T orchestrator /app/.venv/bin/aiq guardian check --notify --no-recover`).
- Dashboard: Operations → "System Guardian" shows live liveness checks (computed on each request, read-only) next
  to the last full run; non-OK checks of the last run also appear as active alerts in the Command Center.

## 7. Secure dashboard access

The professional dashboard (service `web`, login + roles, `docs/DASHBOARD_GUIDE.md`) listens on `127.0.0.1:8000`;
the read-only status dashboard on `127.0.0.1:8765`. Neither is reachable from the internet. Create your login on the
server (password prompted, never on the command line):

```bash
docker compose exec web /app/.venv/bin/aiq user add <name> --role admin
```

Then, from your own computer, open an SSH tunnel and browse `http://127.0.0.1:8000`:

```bash
ssh -N -L 8000:127.0.0.1:8000 -L 8765:127.0.0.1:8765 aiq@<server>
```

The status dashboard needs the header `Authorization: Bearer <AIQ_DASHBOARD_TOKEN>`; tokens are never accepted in the
URL. Do not publish either port through a reverse proxy without TLS and authentication
(`infrastructure/reverse-proxy/`).

## 8. Backups and restore

- As user `aiq`, via `crontab -e`: a verified backup daily and a full restore drill on the 1st of each month
  (`infrastructure/vps/dr_drill.sh`; recorded in `dr_events`, checked by the System Guardian):
  ```
  15 3 * * * bash ~/app/infrastructure/vps/dr_drill.sh >> ~/app/backups/dr.log 2>&1
  45 3 1 * * bash ~/app/infrastructure/vps/dr_drill.sh --drill >> ~/app/backups/dr.log 2>&1
  ```
  Set `AIQ_OFFHOST_DIR` in the crontab to a mounted off-host target to copy and re-verify each dump.
- Copy `backups/` off the host, encrypted. Examples: `restic` or `borg` to object storage you control. A backup on the same disk is not disaster recovery.
- Also back up `.env`, `secrets/` (encrypted) and `data/models`. Market data can be rebuilt with `aiq data-build`.
- The monthly drill restores into a scratch database and verifies it; a real recovery follows `docs/BACKUP_AND_RECOVERY.md` (restore into a new database, `aiq verify-ledger`, `aiq paper reconcile`, owner-signed kill-switch release).

## 9. Update and rollback

```bash
cd ~/app && docker compose exec -T postgres pg_dump -U aiq -Fc aiq > backups/pre_update.dump   # always first
docker compose exec orchestrator /app/.venv/bin/aiq kill-switch engage --mode HALT_NEW_ORDERS
git fetch && git checkout <new tested commit> && sed -i "s/^AIQ_IMAGE_TAG=.*/AIQ_IMAGE_TAG=$(git rev-parse --short HEAD)/" .env
docker compose build && docker compose up migrate && docker compose up -d --wait
docker compose exec orchestrator /app/.venv/bin/aiq health --orchestrator
```

Releasing the kill switch needs an owner-signed `kill_switch.release` token.

**Rollback:**
- Code only (no new migration): `git checkout <previous commit>`, restore the previous `AIQ_IMAGE_TAG`, then `docker compose up -d --wait`. Images are tagged per commit, so the previous image is still present.
- After a migration: migrations are additive and older code keeps working with newer columns. If not, restore `backups/pre_update.dump` into a new database (`docs/BACKUP_AND_RECOVERY.md`). Downgrade migrations are deliberately not supported.

## 10. Emergency shutdown

| Situation | Action |
|---|---|
| Stop new paper orders, keep protective stops | `docker compose exec orchestrator /app/.venv/bin/aiq kill-switch engage --mode HALT_NEW_ORDERS` |
| Cancel working orders (stops kept) | `... kill-switch engage --mode CANCEL_AND_HALT` |
| Stop AI spending immediately | set `AIQ_LLM_ENABLED=false` in `.env`, then `docker compose up -d orchestrator` |
| Stop everything | `docker compose stop` (orchestrator finishes in-flight tasks within 2 min; state is durable) |
| Suspected compromise | `docker compose down` (volumes kept), revoke the Anthropic key in the console, rotate `.env` secrets, revoke the owner key if exposed (`OWNER_KEY_SECURITY_GUIDE.md` §6.2), then restore from a known-good backup |

Protective stops reduce risk but **do not guarantee a maximum loss** (gaps, outages, simulation limits).

## 11. Staging verification

The `docker` job in `.github/workflows/ci.yml` runs on every PR on an isolated GitHub-hosted runner, which serves as a disposable staging environment. It:
1. builds the image;
2. writes a `.env` with a random password;
3. runs `docker compose up -d --no-build --wait` for postgres, migrate, orchestrator and dashboard;
4. checks `aiq db current`, `aiq health --orchestrator`, `/healthz` and that the live environment is refused;
5. tears everything down.

Results per commit are in `docs/evidence/FINAL_INTEGRATION_ACCEPTANCE.md`. The `market-data` job checks the public providers from the same kind of runner (informational).

## 12. Notifications (Telegram, optional, notification-only)

The platform only sends messages (`sendMessage`); it never reads Telegram, so nothing written there can control it
(`docs/evidence/TELEGRAM_ACCEPTANCE.md`). To enable delivery:
1. Create a bot with @BotFather and send it one message from your account; look up your numeric chat id once on your
   own machine.
2. On the server: put the bot token into `secrets/telegram_bot_token` with an editor (`chmod 600`), add
   `TELEGRAM_CHAT_ID` to `.env`, and uncomment `TELEGRAM_BOT_TOKEN_FILE` and the `telegram_bot_token` secret in
   `docker-compose.yml`. Never paste the token into chat, tickets or the repository.
3. `docker compose up -d orchestrator`, then `docker compose exec orchestrator /app/.venv/bin/aiq notify test`.

Without a token, notifications stay queued and expire after 48 h; nothing is sent.

## 13. Local workstation (Windows + Docker Desktop)
For evaluation on the owner's own computer (verified 2026-12-14 on Windows 11 with Docker Desktop, commit `2cb4132`):
- Clone with `git -c core.autocrlf=false clone ...` so shell scripts and YAML keep LF line endings.
- Create `.env` as in §4 (random database password and dashboard token; never print or commit it), then run §5-§6
  with `docker compose` from PowerShell. Bind mounts (`data`, `reports`, `backups`, `secrets`) work without overrides.
- Create the dashboard login: `docker compose exec web /app/.venv/bin/aiq user add <name> --role admin`
  (the password is typed interactively; PowerShell rejects `<` `>`, so type the name without them), then open
  http://127.0.0.1:8000. Change it later with `aiq user passwd <name>` (signs out every session of that user).
- The stack runs only while the computer is on and Docker Desktop is running; containers restart automatically
  (`restart: unless-stopped`). Daily data refresh and scheduled research resume on the next schedule.
- Without an Anthropic key the AI agents stay paused (0 USD); deterministic research, paper trading and monitoring run.

