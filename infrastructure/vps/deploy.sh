#!/usr/bin/env bash
# AI Quant OS: reproducible install / update as the service user `aiq` (docs/DEPLOYMENT_GUIDE.md §4-6, §9).
#   sudo -iu aiq bash -c 'curl -fsSL https://raw.githubusercontent.com/janschulhof-create/AI-Quant-OS/<commit>/infrastructure/vps/deploy.sh | bash -s -- <commit>'
# or, with the repository already cloned at ~/app:  bash ~/app/infrastructure/vps/deploy.sh <commit>
# Idempotent. Never prints secrets. Paper trading and research only: live trading is impossible in this stack.
set -euo pipefail
COMMIT="${1:?usage: deploy.sh <tested commit sha>}"
REPO="https://github.com/janschulhof-create/AI-Quant-OS.git"
APP="${AIQ_APP_DIR:-$HOME/app}"
[ "$(id -un)" = "aiq" ] || { echo "run as the service user aiq (sudo -iu aiq)"; exit 1; }
umask 077

if [ ! -d "$APP/.git" ]; then git clone -q "$REPO" "$APP"; fi
cd "$APP"
FIRST_INSTALL=1
if [ -f .env ] && [ -n "$(docker compose ps -q postgres 2>/dev/null || true)" ]; then FIRST_INSTALL=0; fi

# 1. back up before any update (no-op on the first install)
mkdir -p backups secrets data reports && chmod 700 backups secrets
if [ "$FIRST_INSTALL" = 0 ]; then
  docker compose exec -T postgres pg_dump -U aiq -Fc aiq > "backups/pre_update_$(date -u +%Y%m%dT%H%M%SZ).dump"
  docker compose exec -T orchestrator /app/.venv/bin/aiq kill-switch engage --mode HALT_NEW_ORDERS \
    --reason "deployment update" || true
fi

# 2. exact tested commit
git fetch -q origin
git -c advice.detachedHead=false checkout -q "$COMMIT"
echo "deploying $(git rev-parse --short HEAD)"

# 3. environment (generated once; secrets never printed)
if [ ! -f .env ]; then
  cat > .env <<ENV
AIQ_POSTGRES_PASSWORD=$(openssl rand -base64 32 | tr -d '/+=')
AIQ_DASHBOARD_TOKEN=$(openssl rand -hex 32)
AIQ_LLM_ENABLED=true
AIQ_IMAGE_TAG=$(git rev-parse --short HEAD)
ENV
  echo ".env created (random database password and dashboard token)"
else
  sed -i "s/^AIQ_IMAGE_TAG=.*/AIQ_IMAGE_TAG=$(git rev-parse --short HEAD)/" .env
fi
chmod 600 .env
# data and reports are written by the container user uid 10001
if [ "$(stat -c %u data)" != "10001" ]; then
  echo "note: run once as root: chown -R 10001:10001 $APP/data $APP/reports"
fi

# 4. build, migrate (additive), start, verify
docker compose build -q
docker compose up -d postgres
docker compose up migrate
docker compose run --rm migrate /app/.venv/bin/aiq db current
docker compose up -d --wait
docker compose ps
docker compose exec -T orchestrator /app/.venv/bin/aiq health --orchestrator
if [ "$FIRST_INSTALL" = 1 ]; then
  echo "first install: building historical datasets (several minutes)"
  docker compose run --rm orchestrator /app/.venv/bin/aiq data-build
fi
docker compose exec -T orchestrator /app/.venv/bin/aiq status | head -40
cat <<NEXT
Done. Next steps (owner):
- dashboard user:  docker compose exec web /app/.venv/bin/aiq user add <name> --role admin   (password prompted)
- Claude API key:  secrets/anthropic_api_key (chmod 600) + uncomment the secret in docker-compose.yml
- Telegram (optional): secrets/telegram_bot_token + TELEGRAM_CHAT_ID in .env (docs/DEPLOYMENT_GUIDE.md §12)
- After an update the kill switch is HALT_NEW_ORDERS: release needs an owner-signed kill_switch.release token.
NEXT
