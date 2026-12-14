#!/usr/bin/env bash
# AI Quant OS: one-time host preparation for a clean Ubuntu 24.04 / Debian 12 VPS (docs/DEPLOYMENT_GUIDE.md §2-3).
# Run ONCE as root (or with sudo) on the server. Idempotent. Paper trading and research only: no exchange credentials.
#   sudo bash infrastructure/vps/bootstrap.sh
# It installs Docker from Docker's official repository, creates the unprivileged service user `aiq`, enables the
# firewall (SSH only inbound) and unattended security upgrades, and hardens sshd (keys only, no root login) ONLY if
# at least one authorized SSH key exists for the invoking admin user (so you can't lock yourself out).
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)"; exit 1; }
# shellcheck source=/dev/null
. /etc/os-release
case "$ID" in ubuntu|debian) ;; *) echo "unsupported OS: $ID (Ubuntu 24.04 or Debian 12)"; exit 1 ;; esac

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get -y -q upgrade
apt-get install -y -q ca-certificates curl git ufw unattended-upgrades postgresql-client openssl

if ! command -v docker >/dev/null; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker
docker --version && docker compose version

id aiq >/dev/null 2>&1 || adduser --disabled-password --gecos "" aiq
usermod -aG docker aiq          # docker group == root on the host: shell access as aiq is for operators only

# unattended security upgrades
dpkg-reconfigure -f noninteractive unattended-upgrades || true

# firewall: SSH only inbound. Docker-published ports bypass ufw; compose binds everything to 127.0.0.1.
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw --force enable

# sshd hardening only when key login is already possible for the admin who runs this script
ADMIN="${SUDO_USER:-root}"
ADMIN_HOME="$(getent passwd "$ADMIN" | cut -d: -f6)"
if [ -s "$ADMIN_HOME/.ssh/authorized_keys" ]; then
  install -d -m 0755 /etc/ssh/sshd_config.d
  cat > /etc/ssh/sshd_config.d/60-aiq-hardening.conf <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
CONF
  if sshd -t; then
    systemctl reload ssh 2>/dev/null || systemctl reload sshd
    echo "sshd: key-only login enabled"
  else
    rm -f /etc/ssh/sshd_config.d/60-aiq-hardening.conf
    echo "sshd config test failed: hardening reverted"; exit 1
  fi
else
  echo "WARNING: no authorized SSH key for $ADMIN: sshd hardening skipped (add a key, then re-run)"
fi
# the service user gets the admin's authorized keys so operators can log in as aiq with the same key
if [ -s "$ADMIN_HOME/.ssh/authorized_keys" ] && [ ! -s /home/aiq/.ssh/authorized_keys ]; then
  install -d -m 0700 -o aiq -g aiq /home/aiq/.ssh
  install -m 0600 -o aiq -g aiq "$ADMIN_HOME/.ssh/authorized_keys" /home/aiq/.ssh/authorized_keys
fi
echo "bootstrap done. Next, as aiq: bash infrastructure/vps/deploy.sh <tested commit>"
