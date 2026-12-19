#!/usr/bin/env bash
# AI Quant OS: verified backup + restore drill on a Docker Compose host (docs/BACKUP_AND_RECOVERY.md).
#   bash ~/app/infrastructure/vps/dr_drill.sh            # daily: backup + manifest; add --drill for a full drill
#   bash ~/app/infrastructure/vps/dr_drill.sh --drill    # monthly (or after every upgrade): restore + verify
# pg_dump / pg_restore run INSIDE the postgres container (client = server version) as the schema owner; fingerprint,
# manifest, verification and the records run in the orchestrator image. The live database is only read and
# appended to (dr_events). Restores go into a NEW scratch database aiq_drill_<UTC>_<random>, which is always dropped.
# Every failed stage is recorded (DRILL/BACKUP FAILED), so the System Guardian reports it.
# Optional: AIQ_OFFHOST_DIR=/mnt/backup-target copies each dump + manifest there and re-checks the SHA-256.
# Never prints secrets. Exit 0 OK, 2 verification failed, 1 a stage failed.
set -euo pipefail
APP="${AIQ_APP_DIR:-$HOME/app}"
PGUSER_="${AIQ_POSTGRES_USER:-aiq}"      # must match the user/database in AIQ_DATABASE_URL (docker-compose.yml)
PGDB_="${AIQ_POSTGRES_DB:-aiq}"
DRILL=0
[ "${1:-}" = "--drill" ] && DRILL=1
cd "$APP"
umask 077
mkdir -p backups && chmod 700 backups
DC=(docker compose)
AIQ=("${DC[@]}" run --rm --no-deps -T -e AIQ_DB_AUTO_MIGRATE=0 orchestrator /app/.venv/bin/aiq)
TS="$(date -u +%Y%m%dT%H%M%SZ)"
DUMP="backups/aiq_${TS}.dump"
FP="backups/aiq_${TS}.fingerprint.json"
SCRATCH=""

fail() {   # record the failed stage (best effort: the database may be the problem), then stop
  echo "stage $1 FAILED"
  "${AIQ[@]}" db record-failure --stage "$1" --file "$(basename "$DUMP")" >/dev/null 2>&1 || true
  exit 1
}
# shellcheck disable=SC2317  # invoked by the EXIT trap
cleanup() {
  rm -f "${DUMP}.partial" "${DUMP}.manifest.json.partial" "$FP"
  if [ -n "$SCRATCH" ]; then
    "${DC[@]}" exec -T postgres dropdb -U "$PGUSER_" --if-exists --force "$SCRATCH" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

# 1. fingerprint of the live database BEFORE the dump (the restored copy must contain this history)
"${AIQ[@]}" db fingerprint > "$FP" || fail fingerprint

# 2. consistent dump, written atomically
"${DC[@]}" exec -T postgres pg_dump -U "$PGUSER_" -Fc --no-owner "$PGDB_" > "${DUMP}.partial" || fail dump
mv "${DUMP}.partial" "$DUMP"
SHA="$(sha256sum "$DUMP" | cut -d' ' -f1)"
BYTES="$(wc -c < "$DUMP" | tr -d ' ')"

# 3. manifest (fingerprint + SHA-256), written atomically, THEN recorded as a BACKUP event
"${AIQ[@]}" db manifest --sha256 "$SHA" --bytes "$BYTES" --file "$(basename "$DUMP")" \
  < "$FP" > "${DUMP}.manifest.json.partial" || fail manifest
mv "${DUMP}.manifest.json.partial" "${DUMP}.manifest.json"
"${AIQ[@]}" db record-backup < "${DUMP}.manifest.json" || fail record
echo "backup $(basename "$DUMP") sha256=$SHA bytes=$BYTES"

# 4. optional off-host copy, verified
if [ -n "${AIQ_OFFHOST_DIR:-}" ]; then
  cp "$DUMP" "${DUMP}.manifest.json" "$AIQ_OFFHOST_DIR/" || fail offhost
  [ "$(sha256sum "$AIQ_OFFHOST_DIR/$(basename "$DUMP")" | cut -d' ' -f1)" = "$SHA" ] || fail offhost
  echo "off-host copy verified in $AIQ_OFFHOST_DIR"
fi

# 5. retention: 35 days of dumps on this host (copy off-host for longer); never other files
find backups -maxdepth 1 -name 'aiq_*.dump' -mtime +35 -print0 | while IFS= read -r -d '' f; do
  rm -f "$f" "$f.manifest.json"
done

[ "$DRILL" = 1 ] || exit 0

# 6. restore drill into a scratch database, verify, always drop (EXIT trap)
SCRATCH="aiq_drill_$(date -u +%Y%m%d%H%M%S)_$(openssl rand -hex 3)"
"${DC[@]}" exec -T postgres createdb -U "$PGUSER_" "$SCRATCH" || fail createdb
START="$(date +%s)"
"${DC[@]}" exec -T postgres pg_restore -U "$PGUSER_" --no-owner --exit-on-error -d "$SCRATCH" < "$DUMP" \
  || fail restore
echo "restored into $SCRATCH in $(( $(date +%s) - START )) s"
RC=0
"${AIQ[@]}" db verify-restore --database "$SCRATCH" < "${DUMP}.manifest.json" || RC=$?
if [ "$RC" = 0 ]; then echo "restore drill OK"; else echo "restore drill FAILED (recorded; the System Guardian reports it)"; fi
exit "$RC"
