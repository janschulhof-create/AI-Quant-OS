#!/usr/bin/env bash
# AI Quant OS: install the host schedule for the service user `aiq` (docs/DEPLOYMENT_GUIDE.md §6, §8). Idempotent.
#   bash ~/app/infrastructure/vps/install_cron.sh [--offhost /mnt/backup-target] [--remove]
# Writes ONE managed block (between the markers below) into the invoking user's crontab and keeps every other line:
# - every 15 min: System Guardian dead-man check from outside the orchestrator (alerts even if the scheduler died)
# - daily 03:15 UTC: verified backup (dr_drill.sh), optional verified off-host copy
# - 1st of the month 03:45 UTC: full restore drill into a scratch database (dr_drill.sh --drill)
# The host clock must be UTC (preflight.sh checks it). Never writes secrets: Telegram/DB credentials stay in .env.
set -euo pipefail
APP="${AIQ_APP_DIR:-$HOME/app}"
BEGIN="# BEGIN aiq-managed (infrastructure/vps/install_cron.sh; edits inside this block are overwritten)"
END="# END aiq-managed"
OFFHOST=""
REMOVE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --offhost) OFFHOST="${2:?--offhost needs a directory}"; shift 2 ;;
    --remove) REMOVE=1; shift ;;
    *) echo "usage: install_cron.sh [--offhost DIR] [--remove]"; exit 1 ;;
  esac
done
# the paths are written into cron command lines: allow-list only (no shell or cron metacharacters, absolute)
for P in "$APP" ${OFFHOST:+"$OFFHOST"}; do
  [[ "$P" =~ ^/[A-Za-z0-9._/-]+$ ]] || { echo "path must be absolute and contain only A-Z a-z 0-9 . _ / -: $P"; exit 1; }
done
if [ -n "$OFFHOST" ]; then
  if [ ! -d "$OFFHOST" ] || [ ! -w "$OFFHOST" ]; then echo "off-host target $OFFHOST is not a writable directory"; exit 1; fi
fi
[ -f "$APP/infrastructure/vps/dr_drill.sh" ] || { echo "$APP is not an AI Quant OS checkout"; exit 1; }

# an absent crontab is fine; any other read error must not lead to replacing the user's crontab
if ! CURRENT="$(crontab -l 2>/tmp/aiq_crontab_err.$$)"; then
  if grep -qi 'no crontab' /tmp/aiq_crontab_err.$$; then CURRENT=""
  else cat /tmp/aiq_crontab_err.$$; rm -f /tmp/aiq_crontab_err.$$; echo "cannot read the crontab: nothing changed"; exit 1; fi
fi
rm -f /tmp/aiq_crontab_err.$$
NB="$(printf '%s\n' "$CURRENT" | grep -cxF "$BEGIN" || true)"
NE="$(printf '%s\n' "$CURRENT" | grep -cxF "$END" || true)"
if [ "$NB" != "$NE" ] || [ "$NB" -gt 1 ]; then
  echo "crontab has $NB BEGIN and $NE END aiq-managed markers: fix it by hand (crontab -e); nothing changed"; exit 1
fi
# drop an existing managed block, keep everything else unchanged
KEPT="$(printf '%s\n' "$CURRENT" | awk -v b="$BEGIN" -v e="$END" '
  $0 == b {skip = 1; next}
  $0 == e {skip = 0; next}
  !skip {print}')"
if [ "$REMOVE" = 0 ] && printf '%s\n' "$KEPT" | grep -q 'dr_drill.sh\|aiq guardian check'; then
  echo "unmanaged AI Quant OS cron lines exist; remove them first (crontab -e) to avoid running jobs twice:"
  printf '%s\n' "$KEPT" | grep 'dr_drill.sh\|aiq guardian check'
  exit 1
fi
ENVPFX=""
[ -n "$OFFHOST" ] && ENVPFX="AIQ_OFFHOST_DIR=$OFFHOST "
{
  printf '%s\n' "$KEPT" | sed '/^$/N;/^\n$/D'
  if [ "$REMOVE" = 0 ]; then
    echo "$BEGIN"
    # umask 077 first: the log files are created by cron's shell, before the scripts set their own umask
    echo "*/15 * * * * umask 077; cd $APP && docker compose run --rm --no-deps -T orchestrator /app/.venv/bin/aiq guardian check --notify --no-recover > $APP/backups/guardian_last.log 2>&1"
    echo "15 3 * * * umask 077; ${ENVPFX}AIQ_APP_DIR=$APP bash $APP/infrastructure/vps/dr_drill.sh >> $APP/backups/dr.log 2>&1"
    echo "45 3 1 * * umask 077; ${ENVPFX}AIQ_APP_DIR=$APP bash $APP/infrastructure/vps/dr_drill.sh --drill >> $APP/backups/dr.log 2>&1"
    echo "$END"
  fi
} | sed '/./,$!d' | crontab -
if [ "$REMOVE" = 1 ]; then echo "managed cron block removed"; else
  echo "managed cron block installed (guardian every 15 min, backup daily 03:15, drill monthly)"
  [ -n "$OFFHOST" ] || echo "WARNING: no off-host target: a backup on the same disk is not disaster recovery (--offhost DIR)"
fi
