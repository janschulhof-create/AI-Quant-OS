#!/usr/bin/env bash
# AI Quant OS: read-only readiness audit of a deployment host (docs/DEPLOYMENT_GUIDE.md §14).
#   bash ~/app/infrastructure/vps/preflight.sh [--json FILE]
# Run as the service user `aiq`; root-only checks (firewall, sshd) use `sudo -n` when allowed, else report UNKNOWN.
# Changes nothing. Prints only setting NAMES, never values of .env or secrets.
# Statuses: PASS, WARN (works, below the recommendation), FAIL (must be fixed before 24/7 operation), UNKNOWN.
# Exit 0 = no FAIL, 1 = at least one FAIL.
set -uo pipefail
APP="${AIQ_APP_DIR:-$HOME/app}"
ROOT="${AIQ_PREFLIGHT_ROOT:-}"                       # filesystem prefix for /etc and /proc (tests only)
ALLOWED_PORTS=" ${AIQ_PREFLIGHT_ALLOWED_PORTS:-22} " # public TCP listeners allowed (SSH; add 443 for a TLS proxy)
JSON=""
[ "${1:-}" = "--json" ] && JSON="${2:?--json needs a file}"
NAMES=(); STATUSES=(); DETAILS=()
FAILS=0

check() {   # check NAME STATUS DETAIL
  local d
  d="$(printf '%s' "$3" | tr '\n\t\r' '   ')"
  NAMES+=("$1"); STATUSES+=("$2"); DETAILS+=("$d")
  [ "$2" = FAIL ] && FAILS=$((FAILS + 1))
  printf '%-8s %-22s %s\n' "$2" "$1" "$d"
}
have() { command -v "$1" >/dev/null 2>&1; }
privileged() {   # run a root-only read command directly as root, else via passwordless sudo, else fail
  if [ "$(id -u)" -eq 0 ]; then "$@"; elif have sudo; then sudo -n "$@"; else return 1; fi
}
mode_of() { stat -c %a "$1" 2>/dev/null; }
APP_OWNER="$(stat -c %U "$APP" 2>/dev/null || id -un)"
gitapp() { git -c safe.directory="$APP" -C "$APP" "$@"; }

# --- host ------------------------------------------------------------------------------------------------------
# shellcheck source=/dev/null
OS_ID="$(. "$ROOT/etc/os-release" 2>/dev/null && echo "${ID:-unknown} ${VERSION_ID:-}")"
case "$OS_ID" in
  "ubuntu 24.04"|"debian 12") check os PASS "$OS_ID" ;;
  ubuntu*|debian*) check os WARN "$OS_ID (tested: Ubuntu 24.04, Debian 12)" ;;
  *) check os WARN "${OS_ID:-unknown} (tested: Ubuntu 24.04, Debian 12)" ;;
esac
if [ "$(id -un)" = aiq ]; then check service_user PASS "running as aiq"
else check service_user WARN "running as $(id -un); the stack is meant to run as the unprivileged user aiq"; fi

if have docker && docker version >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  check docker PASS "engine $(docker version --format '{{.Server.Version}}' 2>/dev/null), $(docker compose version --short 2>/dev/null)"
else check docker FAIL "docker engine or compose plugin missing or not reachable for $(id -un)"; fi

if ! have ufw && ! [ -x /usr/sbin/ufw ]; then check firewall FAIL "ufw not installed (bootstrap.sh)"
elif UFW="$(privileged ufw status verbose 2>/dev/null)"; then
  if printf '%s' "$UFW" | grep -q '^Status: active' && printf '%s' "$UFW" | grep -q 'deny (incoming)'; then
    check firewall PASS "ufw active, default deny incoming"
  else check firewall FAIL "ufw not active with default deny incoming (bootstrap.sh)"; fi
else check firewall UNKNOWN "ufw status needs root (run with sudo for this check)"; fi

if ! have sshd && ! [ -x /usr/sbin/sshd ]; then check ssh UNKNOWN "sshd not installed on this host"
elif SSHD="$(privileged sshd -T -C "user=$APP_OWNER,host=preflight.invalid,addr=203.0.113.1" 2>/dev/null)"; then
  # evaluated for a remote login of the service user, so Match blocks apply; root evaluated separately
  SSHR="$(privileged sshd -T -C "user=root,host=preflight.invalid,addr=203.0.113.1" 2>/dev/null)"
  PW="$(printf '%s\n' "$SSHD" | awk '$1=="passwordauthentication"{print $2}')"
  KI="$(printf '%s\n' "$SSHD" | awk '$1=="kbdinteractiveauthentication"||$1=="challengeresponseauthentication"{print $2; exit}')"
  RPW="$(printf '%s\n' "$SSHR" | awk '$1=="passwordauthentication"{print $2}')"
  RL="$(printf '%s\n' "$SSHR" | awk '$1=="permitrootlogin"{print $2}')"
  if [ "$PW" = no ] && [ "$KI" = no ] && [ "$RPW" = no ] && [ -n "$RL" ] && [ "$RL" != yes ]; then
    check ssh PASS "key-only login (password + keyboard-interactive off), root login $RL"
  else check ssh FAIL "passwordauthentication=$PW/$RPW(root) kbdinteractiveauthentication=$KI permitrootlogin=$RL (want no / no / not yes; bootstrap.sh)"; fi
else check ssh UNKNOWN "sshd -T needs root (run with sudo for this check)"; fi

if grep -Eq '^[[:space:]]*APT::Periodic::Unattended-Upgrade[[:space:]]+"1"' "$ROOT"/etc/apt/apt.conf.d/*auto-upgrades 2>/dev/null; then
  check security_updates PASS "unattended-upgrades enabled"
else check security_updates WARN "unattended security upgrades not enabled (bootstrap.sh)"; fi

if have timedatectl && NTP="$(timedatectl show -p NTPSynchronized --value 2>/dev/null)"; then
  TZN="$(timedatectl show -p Timezone --value 2>/dev/null)"
  if [ "$NTP" = yes ] && { [ "$TZN" = UTC ] || [ "$TZN" = Etc/UTC ]; }; then check clock PASS "NTP synchronised, UTC"
  elif [ "$NTP" = yes ]; then check clock WARN "NTP synchronised, timezone $TZN (cron times in install_cron.sh assume UTC)"
  else check clock FAIL "clock not NTP-synchronised (bar-close timing and audit timestamps depend on it)"; fi
else check clock UNKNOWN "timedatectl unavailable"; fi

# public listeners: Docker-published ports bypass ufw, so nothing but SSH (and an explicit TLS proxy) may listen
# UDP 68/546 are the DHCP(v6) CLIENT sockets of the host's own network configuration, not services
if have ss && LST="$(ss -Hltn 2>/dev/null; ss -Hlun 2>/dev/null | awk '{n = split($4, a, ":"); if (a[n] != 68 && a[n] != 546) print}')"; then
  PUBLIC=""
  while read -r _ _ _ LOCAL _; do
    [ -n "${LOCAL:-}" ] || continue
    PORT="${LOCAL##*:}"; ADDR="${LOCAL%:*}"; ADDR="${ADDR#[}"; ADDR="${ADDR%]}"; ADDR="${ADDR%%%*}"
    case "$ADDR" in 127.*|::1|::ffff:127.*) continue ;; esac
    case "$ALLOWED_PORTS" in *" $PORT "*) continue ;; esac
    PUBLIC="$PUBLIC $ADDR:$PORT"
  done <<< "$LST"
  if have docker && DPS="$(docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null)"; then
    while read -r CN CP; do
      [ -n "${CP:-}" ] || continue
      for E in ${CP//,/ }; do
        case "$E" in 0.0.0.0:*|\[::\]:*|:::*) PUBLIC="$PUBLIC $CN=$E" ;; esac
      done
    done <<< "$DPS"
  fi
  if [ -z "$PUBLIC" ]; then check public_listeners PASS "only loopback listeners (TCP+UDP, containers) plus allowed ports:$ALLOWED_PORTS"
  else check public_listeners FAIL "publicly reachable listeners:$PUBLIC"; fi
else check public_listeners UNKNOWN "ss unavailable"; fi

MEM_KB="$(awk '/^MemTotal:/{print $2}' "$ROOT/proc/meminfo" 2>/dev/null)"
if [ -n "$MEM_KB" ]; then
  MEM_MB=$((MEM_KB / 1024))
  if [ "$MEM_MB" -ge 3500 ]; then check memory PASS "${MEM_MB} MB"
  elif [ "$MEM_MB" -ge 1800 ]; then check memory WARN "${MEM_MB} MB (4 GB recommended)"
  else check memory FAIL "${MEM_MB} MB (minimum 2 GB)"; fi
else check memory UNKNOWN "meminfo unavailable"; fi

if [ -d "$APP" ]; then
  FREE_GB=$(( $(df -Pk "$APP" | awk 'NR==2{print $4}') / 1048576 ))
  if [ "$FREE_GB" -ge 20 ]; then check disk PASS "${FREE_GB} GB free"
  elif [ "$FREE_GB" -ge 5 ]; then check disk WARN "${FREE_GB} GB free (20 GB recommended: data, dumps, images)"
  else check disk FAIL "${FREE_GB} GB free (minimum 5 GB)"; fi
fi

# --- application -----------------------------------------------------------------------------------------------
if [ ! -d "$APP/.git" ]; then
  check checkout FAIL "$APP is not a checkout (deploy.sh <commit>)"
else
  if ! HEADC="$(gitapp rev-parse --short HEAD 2>/dev/null)" || ! DIRTY="$(gitapp status --porcelain --untracked-files=no 2>/dev/null)"; then
    check checkout FAIL "git cannot read $APP"
  elif [ -n "$DIRTY" ]; then
    check checkout FAIL "$HEADC with modified tracked files (config drift from the tested commit)"
  else check checkout PASS "$HEADC, tracked files unmodified"; fi
fi

ENVF="$APP/.env"
if [ ! -f "$ENVF" ]; then check env_file FAIL ".env missing (deploy.sh creates it)"
else
  M="$(mode_of "$ENVF")"
  MISSING=""
  for k in AIQ_POSTGRES_PASSWORD AIQ_DASHBOARD_TOKEN AIQ_IMAGE_TAG; do
    grep -Eq "^[[:space:]]*(export[[:space:]]+)?$k=[\"']?[^\"'[:space:]]" "$ENVF" || MISSING="$MISSING $k"
  done
  if [ "$M" != 600 ] && [ "$M" != 400 ]; then check env_file FAIL ".env mode $M (want 600)"
  elif [ -n "$MISSING" ]; then check env_file FAIL ".env lacks:$MISSING"
  else check env_file PASS ".env mode $M, required settings present"; fi
  # live trading must stay impossible: no exchange credentials anywhere in the environment file (names only)
  ENV_NAMES="$(sed -nE 's/^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=.*/\2/p' "$ENVF")"
fi
# live trading must stay impossible: no exchange credentials in .env, secrets/ or the effective compose environment
EXCH='BINANCE|COINBASE|KRAKEN|BYBIT|OKX|BITFINEX|KUCOIN|BITSTAMP|GEMINI|EXCHANGE|API_SECRET|SECRET_KEY|PASSPHRASE'
SECRET_NAMES="$(find "$APP/secrets" -maxdepth 1 -type f -printf 'secrets/%f\n' 2>/dev/null)"

PERM_BAD=""
for d in secrets backups; do
  [ -d "$APP/$d" ] || continue
  M="$(mode_of "$APP/$d")"; [ "$M" = 700 ] || PERM_BAD="$PERM_BAD $d/($M)"
  while IFS= read -r -d '' f; do PERM_BAD="$PERM_BAD ${f#"$APP"/}"; done \
    < <(find "$APP/$d" -type f -perm /077 -print0 2>/dev/null)
done
if [ -z "$PERM_BAD" ]; then check secret_permissions PASS "secrets/ and backups/ private to the owner"
else check secret_permissions FAIL "group/world access:$PERM_BAD"; fi

AUTO="$APP/config/autonomy.yaml"
if [ -f "$AUTO" ]; then
  V="$(grep -E '^live_venue_available:' "$AUTO" | awk '{print $2}')"
  F="$(grep -E '^full_autonomy_mode:' "$AUTO" | awk '{print $2}')"
  C="$(grep -E '^  max_capital_usd:' "$AUTO" | awk '{print $2}')"
  if [ "$V" = false ] && [ "$F" = disabled ] && [ "$C" = 0 ]; then
    check live_trading_disabled PASS "live_venue_available=false, full_autonomy_mode=disabled, max_capital_usd=0"
  else check live_trading_disabled FAIL "live_venue_available=$V full_autonomy_mode=$F max_capital_usd=$C (needs explicit owner authorisation)"; fi
else check live_trading_disabled FAIL "config/autonomy.yaml missing"; fi

if have docker && have python3 && CFG="$(cd "$APP" 2>/dev/null && docker compose config --format json 2>/dev/null)"; then
  OPEN="$(printf '%s' "$CFG" | python3 -I -c '
import json, sys
for name, svc in sorted(json.load(sys.stdin).get("services", {}).items()):
    for p in svc.get("ports") or []:
        if p.get("host_ip") not in ("127.0.0.1", "::1"):
            print(name + ":" + str(p.get("published")), end=" ")
')" || OPEN="unparseable"
  COMPOSE_ENV="$(printf '%s' "$CFG" | python3 -I -c '
import json, sys
for svc in json.load(sys.stdin).get("services", {}).values():
    for k in (svc.get("environment") or {}):
        print(k)
' 2>/dev/null)"
  EXPECTED="$(printf '%s' "$CFG" | python3 -I -c '
import json, sys
print(" ".join(sorted(json.load(sys.stdin).get("services", {}))))
' 2>/dev/null)"
  if [ -z "$OPEN" ]; then check compose_ports PASS "all published ports bound to 127.0.0.1"
  else check compose_ports FAIL "ports published beyond localhost: $OPEN"; fi
  if ! PS="$(cd "$APP" && docker compose ps -a --format '{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}' 2>/dev/null)"; then
    check services FAIL "docker daemon not reachable"
  elif [ -z "$PS" ]; then check services WARN "no services created yet (deploy.sh)"
  else
    BADSVC=""
    for SVC in $EXPECTED; do
      LINE="$(printf '%s\n' "$PS" | awk -F'|' -v s="$SVC" '$1 == s' | tail -n 1)"
      IFS='|' read -r _ STATE HEALTH CODE <<< "$LINE"
      if [ -z "$LINE" ]; then BADSVC="$BADSVC $SVC(missing)"
      elif [ "$SVC" = migrate ]; then
        # one-shot: must have finished successfully (or be running right now)
        [ "$STATE" = running ] || { [ "$STATE" = exited ] && [ "$CODE" = 0 ]; } || BADSVC="$BADSVC $SVC($STATE exit $CODE)"
      elif [ "$STATE" != running ] || { [ -n "$HEALTH" ] && [ "$HEALTH" != healthy ]; }; then
        BADSVC="$BADSVC $SVC($STATE${HEALTH:+ $HEALTH})"
      fi
    done
    if [ -z "$BADSVC" ]; then check services PASS "$EXPECTED: running and healthy (migrate completed)"
    else check services FAIL "not running/healthy:$BADSVC"; fi
  fi
else check compose_ports UNKNOWN "docker compose config (or python3) unavailable in $APP"; COMPOSE_ENV=""; fi

if [ -f "$ENVF" ] || [ -n "${COMPOSE_ENV:-}" ] || [ -n "$SECRET_NAMES" ]; then
  BAD="$(printf '%s\n%s\n%s\n' "${ENV_NAMES:-}" "${COMPOSE_ENV:-}" "$SECRET_NAMES" | grep -Ei "$EXCH" | sort -u | tr '\n' ' ')"
  if [ -z "$BAD" ]; then check no_exchange_credentials PASS "no exchange credential names in .env, secrets/ or the compose environment"
  else check no_exchange_credentials FAIL "exchange-like credential settings present (names): $BAD"; fi
fi

# the schedule belongs to the owner of the checkout (aiq), also when this audit runs as root
if [ "$(id -un)" != "$APP_OWNER" ] && [ "$(id -u)" -eq 0 ]; then CRON="$(crontab -l -u "$APP_OWNER" 2>/dev/null || true)"
else CRON="$(crontab -l 2>/dev/null || true)"; fi
ACTIVE="$(printf '%s\n' "$CRON" | grep -Ev '^[[:space:]]*(#|$)')"
MISS=""
printf '%s\n' "$ACTIVE" | grep -Eq '^\*/15 \* \* \* \* .*aiq guardian check' || MISS="$MISS guardian-dead-man(*/15)"
printf '%s\n' "$ACTIVE" | grep -E '^[0-9]+ [0-9]+ \* \* \* .*dr_drill\.sh' | grep -vq -- '--drill' || MISS="$MISS daily-backup"
printf '%s\n' "$ACTIVE" | grep -Eq '^[0-9]+ [0-9]+ [0-9]+ \* \* .*dr_drill\.sh --drill' || MISS="$MISS monthly-drill"
if [ -z "$MISS" ]; then check schedule PASS "guardian dead-man, daily backup and monthly drill scheduled for $APP_OWNER"
else check schedule FAIL "missing cron jobs for $APP_OWNER:$MISS (install_cron.sh)"; fi
OFF="$(printf '%s\n' "$ACTIVE" | sed -nE 's/.*AIQ_OFFHOST_DIR=([^ ]+) .*dr_drill\.sh.*/\1/p' | head -n 1)"
if [ -z "$OFF" ]; then
  check offhost_backup WARN "no off-host backup target (install_cron.sh --offhost DIR); a same-disk backup is not DR"
elif [ ! -d "$OFF" ]; then check offhost_backup FAIL "off-host target $OFF does not exist"
elif [ "$(stat -c %d "$OFF")" = "$(stat -c %d "$APP")" ]; then
  check offhost_backup WARN "off-host target $OFF is on the same filesystem as $APP (not mounted?)"
else check offhost_backup PASS "dumps copied to $OFF (separate filesystem) and re-verified"; fi

# --- result ----------------------------------------------------------------------------------------------------
esc() { local s="${1//\\/\\\\}"; s="${s//\"/\\\"}"; printf '%s' "$s"; }
if [ -n "$JSON" ]; then
  {
    printf '{"generated_at": "%s", "fails": %d, "checks": [' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$FAILS"
    for i in "${!NAMES[@]}"; do
      [ "$i" -gt 0 ] && printf ', '
      printf '{"name": "%s", "status": "%s", "detail": "%s"}' "${NAMES[$i]}" "${STATUSES[$i]}" "$(esc "${DETAILS[$i]}")"
    done
    printf ']}\n'
  } > "$JSON"
fi
if [ "$FAILS" -eq 0 ]; then echo "preflight: no FAIL"; exit 0; fi
echo "preflight: $FAILS FAIL"; exit 1
