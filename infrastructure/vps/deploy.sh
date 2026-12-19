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
# .env is created by the first install: when it exists this is an update and the database must be backed up
# first, also when postgres is currently stopped (it is started for the dump)
FIRST_INSTALL=1
[ -f .env ] && FIRST_INSTALL=0
PRE=""
trap '[ -n "$PRE" ] && rm -f "$PRE.partial"' EXIT

# 1. back up before any update (no-op on the first install)
mkdir -p backups secrets data reports && chmod 700 backups secrets
if [ "$FIRST_INSTALL" = 0 ]; then
  # the running (old) image may predate dr_drill.sh, so this dump is checked with the postgres tools themselves:
  # non-empty, readable table of contents, SHA-256 sidecar. An unverifiable dump stops the update.
  PRE="backups/pre_update_$(date -u +%Y%m%dT%H%M%SZ).dump"
  docker compose up -d --wait postgres
  docker compose exec -T postgres pg_dump -U aiq -Fc aiq > "$PRE.partial"
  [ -s "$PRE.partial" ] || { rm -f "$PRE.partial"; echo "pre-update backup is empty: update stopped"; exit 1; }
  docker compose exec -T postgres pg_restore --list < "$PRE.partial" > /dev/null \
    || { rm -f "$PRE.partial"; echo "pre-update backup unreadable: update stopped"; exit 1; }
  mv "$PRE.partial" "$PRE" && sha256sum "$PRE" > "$PRE.sha256"
  echo "pre-update backup $PRE verified"
  # keep the 5 newest pre-update dumps (daily verified backups are pruned by dr_drill.sh)
  find backups -maxdepth 1 -name 'pre_update_*.dump' | sort -r | tail -n +6 | while read -r old; do rm -f "$old" "$old.sha256"; done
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
docker compose exec -T orchestrator /app/.venv/bin/aiq status > /tmp/aiq_status.$$ || true
sed -n 1,40p /tmp/aiq_status.$$; rm -f /tmp/aiq_status.$$

# 5. host schedule (guardian dead-man, daily verified backup, monthly drill), then a full restore drill of the
#    database as it is now (proves the new schema restores), then the read-only readiness audit
if [ "${AIQ_SKIP_CRON:-0}" != 1 ]; then
  CRON_RC=0
  bash infrastructure/vps/install_cron.sh ${AIQ_OFFHOST_DIR:+--offhost "$AIQ_OFFHOST_DIR"} || CRON_RC=$?
fi
DRILL_RC=0
bash infrastructure/vps/dr_drill.sh --drill || DRILL_RC=$?
PF_RC=0
bash infrastructure/vps/preflight.sh --json "$HOME/aiq_preflight.json" || PF_RC=$?
cat <<NEXT
Done. Next steps (owner):
- dashboard user:  docker compose exec web /app/.venv/bin/aiq user add <name> --role admin   (password prompted)
- Claude API key:  secrets/anthropic_api_key (chmod 600) + uncomment the secret in docker-compose.yml
- Telegram (optional): secrets/telegram_bot_token + TELEGRAM_CHAT_ID in .env (docs/DEPLOYMENT_GUIDE.md §12)
- After an update the kill switch is HALT_NEW_ORDERS: release needs an owner-signed kill_switch.release token.
- Firewall/sshd checks need root: sudo AIQ_APP_DIR=$APP bash $APP/infrastructure/vps/preflight.sh (read-only)
NEXT
[ "${CRON_RC:-0}" = 0 ] || echo "WARNING: host schedule NOT installed (install_cron.sh exit $CRON_RC): no dead-man check, no backups"
[ "$PF_RC" = 0 ] || echo "WARNING: readiness audit reports FAIL checks (see above, $HOME/aiq_preflight.json)"
[ "$DRILL_RC" = 0 ] || { echo "restore drill FAILED after deployment (exit $DRILL_RC): investigate before relying on backups"; exit "$DRILL_RC"; }
