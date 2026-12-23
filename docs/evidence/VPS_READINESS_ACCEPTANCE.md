# VPS deployment readiness: acceptance evidence (2026-12-19)

Scope: IMPLEMENTATION_PLAN item 12 / matrix "Deployment package (VPS), CI". Nothing was deployed to a server: a real
VPS needs the owner's authorisation (cost, account). Live trading stays impossible (no venue, `live_venue_available:
false`, Full Autonomy `disabled`, mandate 0 USD); thresholds, risk limits and API caps are unchanged.

## What was added
| Component | Purpose |
|---|---|
| `infrastructure/vps/preflight.sh` | Read-only readiness audit of a deployment host. It prints setting names only and exits 1 on any FAIL (`docs/DEPLOYMENT_GUIDE.md` §14). |
| `infrastructure/vps/install_cron.sh` | One managed crontab block: Guardian dead-man every 15 min, a verified backup daily, a restore drill monthly, an optional verified off-host copy. Paths are allow-listed, mismatched markers are refused, and other lines are kept. |
| `infrastructure/vps/deploy.sh` | Detects an update by `.env`. The pre-update dump must be non-empty and readable by `pg_restore --list`, otherwise the update stops. Afterwards it installs the schedule, runs a full restore drill (non-zero exit on failure) and the readiness audit. |
| `infrastructure/vps/dr_drill.sh` | `--no-deps`: cron runs and drills never start the `migrate` one-shot. |
| CI `docker` job | On the staging stack: `dr_drill.sh --drill` and the audit. These configuration checks must PASS: docker, compose_ports, services, env_file, no_exchange_credentials, secret_permissions, live_trading_disabled, checkout. |

## Real staging run (GitHub-hosted runner, real Docker; not the owner's server)
CI run 50463480068, job `docker`, PR #28 head `dbc6d3a` (merge ref `4a7c713`): green.

**Backup and drill**
- `backup aiq_20261219T080935Z.dump`, 176 893 bytes, SHA-256 recorded.
- `restored into aiq_drill_20261219080937_ae2c7d`.
- `restore drill OK`. The scratch database was dropped.

**Audit**

PASS:
- os ubuntu 24.04;
- docker engine 28.0.4 / compose 2.38.2;
- clock NTP + UTC;
- memory 15 701 MB;
- disk 85 GB;
- checkout unmodified;
- env_file 600;
- secret_permissions;
- live_trading_disabled;
- compose_ports (all 127.0.0.1);
- services: dashboard, migrate (exit 0), orchestrator, postgres, web running and healthy;
- no_exchange_credentials.

Expected deviations on a CI runner, which is not a prepared host:

| Check | Status | Reason |
|---|---|---|
| firewall | FAIL | ufw inactive |
| ssh | UNKNOWN | no root |
| schedule | FAIL | no cron jobs |
| security_updates | WARN | not configured |
| service_user | WARN | runs as `runner` |
| offhost_backup | WARN | no target configured |

So the audit does not pass an unprepared host.

**Finding from the run:** `public_listeners` reported the runner's DHCP client socket (UDP 68 on the VM address). Every
cloud VM has this socket, so every VPS would have failed the check. Fixed: the UDP 68 and 546 DHCP(v6) *client*
sockets are ignored. A regression test keeps them ignored while other UDP listeners (e.g. 51820) still FAIL.

## Development container run (no Docker daemon, no ufw/sshd; labelled, not a deployment host)
`docs/evidence/vps/preflight_dev_container_20261219.json` (local paths redacted). The run reported 4 FAIL, each for
the reason given:
- docker: daemon unreachable;
- firewall: ufw not installed;
- services: daemon unreachable;
- schedule: none.

The configuration checks passed: checkout, env_file, secret_permissions, live_trading_disabled, compose_ports
(parsed from the real `docker compose config`), no_exchange_credentials.

## Independent review (risk-security-auditor)
The review found 2 high, 7 medium and 9 low findings. All are fixed, with regression tests in
`tests/unit/test_vps_scripts.py`:

**High**
- The CI gate would have failed on runner disk: memory/disk WARN is now accepted in CI.
- `services` gave a false PASS for stopped containers: now `ps -a` against the compose service list, and `migrate`
  must have exited 0.

**Medium**
- A root run read the wrong git and cron context: `safe.directory`, git errors fail, and the checkout owner's crontab
  is read.
- Cron logs were created 0644: every cron line now starts with `umask 077`.
- Cron command injection through paths: allow-listed absolute paths.
- The daily-backup regex matched the drill line, and commented lines counted as active.
- The update skipped the backup when postgres was stopped.
- `export`ed or indented credentials, `secrets/` names and compose environment names were not checked.
- sshd keyboard-interactive login and Match blocks: now evaluated with `sshd -T -C` for `aiq` and root.

**Low**
- `.gitignore` for dumps and overrides.
- Single-line JSON details.
- SIGPIPE under `pipefail`.
- Partial dumps cleaned, and the 5 newest pre-update dumps kept.
- UDP and container port checks.
- Anchored unattended-upgrades check.
- Empty token values.
- An off-host target on the same filesystem gives WARN.
- Dead-man output goes to a 0600 log.
- BEGIN/END marker mismatch and crontab read errors are refused.

## Tests
- `tests/unit/test_vps_scripts.py`: 8 tests on a SIMULATED host. Every host command (docker, ufw, sshd, ss,
  timedatectl, crontab, sudo) is a labelled shim; /etc and /proc come from a temporary root.
- Full suite on PostgreSQL 16 + real datasets: **664 passed, 2 skipped**.
- shellcheck and ruff clean.

## Remaining (owner-gated)
- Authorise and provision a VPS. This costs money and needs an account; the server choice is in DEPLOYMENT_GUIDE §1.
- Then:
  - run `sudo bash bootstrap.sh`;
  - run `deploy.sh <tested commit>`, which installs the schedule and runs a drill;
  - run `preflight.sh` (as `aiq` and with sudo) until it reports no FAIL.
- An off-host backup target (`install_cron.sh --offhost DIR` on a mounted volume, or restic to storage the owner
  controls). Choosing and paying for it is the owner's decision.
- The laptop deployment is still on an older `main` (migrations 0011–0013 pending). It is updated through the
  owner's Remote Control session.

## Merge record
PR #28 was squash-merged as `98f8e31` with owner approval on 2026-12-19 (tested head `e6e1265`, CI green).
