"""Host readiness audit (infrastructure/vps/preflight.sh) and the managed cron block (install_cron.sh).

Software tests on a SIMULATED host: every host command (docker, ufw, sshd, ss, timedatectl, crontab, sudo) is a
labelled shim in a temporary PATH directory; /etc and /proc come from a temporary root. No real host is changed.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
VPS = REPO / "infrastructure" / "vps"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("git") is None, reason="needs bash+git")

SECRET_VALUE = "s3cr3t-value-never-printed"

GOOD_COMPOSE = {
    "services": {
        "postgres": {"ports": [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 5432, "published": "5432"}]},
        "web": {"ports": [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 8000, "published": "8000"}]},
        "orchestrator": {},
        "migrate": {},
    }
}


def _shim(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n# TEST SHIM (simulated host command, software test only)\n" + body)
    path.chmod(0o755)


@pytest.fixture
def host(tmp_path: Path) -> dict:
    """A simulated, correctly prepared host."""
    bin_ = tmp_path / "bin"
    state = tmp_path / "state"
    root = tmp_path / "root"
    app = tmp_path / "app"
    for d in (bin_, state, root / "etc/apt/apt.conf.d", root / "proc", app):
        d.mkdir(parents=True)
    (root / "etc/os-release").write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
    (root / "etc/apt/apt.conf.d/20auto-upgrades").write_text('APT::Periodic::Unattended-Upgrade "1";\n')
    (root / "proc/meminfo").write_text("MemTotal:        8000000 kB\n")
    (state / "ufw").write_text("Status: active\nDefault: deny (incoming), allow (outgoing), disabled (routed)\n")
    (state / "sshd").write_text("passwordauthentication no\nkbdinteractiveauthentication no\npermitrootlogin prohibit-password\n")
    (state / "ntp").write_text("yes\n")
    (state / "tz").write_text("Etc/UTC\n")
    (state / "ss").write_text(
        "LISTEN 0 4096 127.0.0.1:8000 0.0.0.0:*\nLISTEN 0 4096 0.0.0.0:22 0.0.0.0:*\n"
        "LISTEN 0 4096 [::]:22 [::]:*\nLISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*\nLISTEN 0 4096 [::1]:5432 [::]:*\n"
    )
    # DHCP client sockets exist on every cloud VM (found by the CI staging run): not a service
    (state / "ss_udp").write_text("UNCONN 0 0 10.0.130.3%eth0:68 0.0.0.0:*\nUNCONN 0 0 127.0.0.1:323 0.0.0.0:*\n")
    (state / "compose.json").write_text(json.dumps(GOOD_COMPOSE))
    (state / "ps").write_text(
        "postgres|running|healthy|0\norchestrator|running|healthy|0\nweb|running|healthy|0\nmigrate|exited||0\n"
    )
    (state / "crontab").write_text("MAILTO=''\n0 5 * * * /usr/bin/true  # unrelated job, must survive\n")
    s = f'S="{state}"\n'
    _shim(bin_ / "ufw", s + 'cat "$S/ufw"\n')
    _shim(bin_ / "sshd", s + 'cat "$S/sshd"\n')
    _shim(bin_ / "ss", s + 'case "$1" in -Hlun) cat "$S/ss_udp" 2>/dev/null;; *) cat "$S/ss";; esac\n')
    _shim(bin_ / "sudo", '[ "$1" = -n ] && shift; exec "$@"\n')
    _shim(
        bin_ / "timedatectl",
        s + 'case "$*" in *NTPSynchronized*) cat "$S/ntp";; *Timezone*) cat "$S/tz";; esac\n',
    )
    _shim(bin_ / "crontab", s + 'if [ "$1" = -l ]; then cat "$S/crontab"; else cat > "$S/crontab"; fi\n')
    _shim(
        bin_ / "docker",
        s + 'case "$*" in\n'
        '  "version --format"*) echo 27.4.0;;\n  version) echo ok;;\n'
        '  "compose version --short") echo 2.32.1;;\n  "compose version") echo ok;;\n'
        '  "compose config --format json") cat "$S/compose.json";;\n'
        '  "compose ps -a --format"*) cat "$S/ps";;\n  *) exit 1;;\nesac\n',
    )
    for rel in ("config/autonomy.yaml", "infrastructure/vps/dr_drill.sh", "docker-compose.yml"):
        (app / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, app / rel)
    git = ["git", "-C", str(app), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "fixture"], check=True)
    (app / ".env").write_text(
        f"AIQ_POSTGRES_PASSWORD={SECRET_VALUE}\nAIQ_DASHBOARD_TOKEN={SECRET_VALUE}\nAIQ_IMAGE_TAG=abc1234\n"
    )
    (app / ".env").chmod(0o600)
    for d in ("secrets", "backups"):
        (app / d).mkdir(mode=0o700)
        (app / d).chmod(0o700)
    (app / "secrets/anthropic_api_key").write_text(SECRET_VALUE)
    (app / "secrets/anthropic_api_key").chmod(0o600)
    offhost = tmp_path / "offhost"
    offhost.mkdir()
    env = {
        "PATH": f"{bin_}:{Path(sys.executable).parent}:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "AIQ_APP_DIR": str(app),
        "AIQ_PREFLIGHT_ROOT": str(root),
        "LC_ALL": "C",
    }
    return {"env": env, "app": app, "state": state, "offhost": offhost, "tmp": tmp_path}


def _run(host: dict, script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(VPS / script), *args], env=host["env"], capture_output=True, text=True, timeout=60)


def _preflight(host: dict) -> tuple[int, dict[str, dict], str]:
    out = host["tmp"] / "pf.json"
    r = _run(host, "preflight.sh", "--json", str(out))
    report = json.loads(out.read_text())
    return r.returncode, {c["name"]: c for c in report["checks"]}, r.stdout + r.stderr + out.read_text()


def test_prepared_host_passes_with_cron_installed_by_the_managed_block(host):
    r = _run(host, "install_cron.sh", "--offhost", str(host["offhost"]))
    assert r.returncode == 0, r.stdout + r.stderr
    rc, checks, text = _preflight(host)
    not_pass = {n: c for n, c in checks.items() if c["status"] != "PASS"}
    # expected deviations on a simulated host: not running as aiq, and the "off-host" target is a temporary
    # directory on the same filesystem (a real target is a mount; the check reports that difference)
    assert set(not_pass) <= {"service_user", "offhost_backup"}, not_pass
    assert "same filesystem" in checks["offhost_backup"]["detail"]
    assert rc == 0
    assert SECRET_VALUE not in text


def test_every_weakness_is_reported_as_fail_without_printing_secret_values(host):
    st, app = host["state"], host["app"]
    (st / "ufw").write_text("Status: inactive\n")
    (st / "sshd").write_text("passwordauthentication yes\npermitrootlogin yes\n")
    (st / "ntp").write_text("no\n")
    (st / "ss").write_text("LISTEN 0 4096 0.0.0.0:8000 0.0.0.0:*\nLISTEN 0 4096 *:5432 *:*\n")
    (st / "ss_udp").write_text("UNCONN 0 0 0.0.0.0:51820 0.0.0.0:*\n")
    bad = json.loads(json.dumps(GOOD_COMPOSE))
    bad["services"]["web"]["ports"][0]["host_ip"] = "0.0.0.0"  # noqa: S104 (test data)
    del bad["services"]["postgres"]["ports"][0]["host_ip"]
    (st / "compose.json").write_text(json.dumps(bad))
    (st / "ps").write_text("postgres|running|healthy|0\norchestrator|restarting||0\nmigrate|exited||1\n")
    with (app / ".env").open("a") as f:
        f.write(f"BINANCE_API_KEY={SECRET_VALUE}\n")
    (app / ".env").chmod(0o644)
    (app / "secrets/anthropic_api_key").chmod(0o644)
    auto = app / "config/autonomy.yaml"
    auto.write_text(auto.read_text().replace("live_venue_available: false", "live_venue_available: true"))
    rc, checks, text = _preflight(host)
    assert rc == 1
    for name in (
        "firewall",
        "ssh",
        "clock",
        "public_listeners",
        "compose_ports",
        "services",
        "env_file",
        "no_exchange_credentials",
        "secret_permissions",
        "live_trading_disabled",
        "checkout",
        "schedule",
    ):
        assert checks[name]["status"] == "FAIL", (name, checks[name])
    assert "0.0.0.0:8000" in checks["public_listeners"]["detail"] and "*:5432" in checks["public_listeners"]["detail"]
    assert "0.0.0.0:51820" in checks["public_listeners"]["detail"]  # UDP is checked too
    assert "web:8000" in checks["compose_ports"]["detail"] and "postgres:5432" in checks["compose_ports"]["detail"]
    assert "BINANCE_API_KEY" in checks["no_exchange_credentials"]["detail"]
    assert "secrets/anthropic_api_key" in checks["secret_permissions"]["detail"]
    assert checks["offhost_backup"]["status"] == "WARN"
    assert SECRET_VALUE not in text  # names only, never values


def test_root_only_checks_degrade_to_unknown_without_privilege(host):
    bin_ = Path(host["env"]["PATH"].split(":")[0])
    _shim(bin_ / "sudo", "exit 1\n")  # no passwordless sudo
    _shim(bin_ / "id", '[ "$1" = -u ] && echo 1000 || /usr/bin/id "$@"\n')
    rc, checks, _ = _preflight(host)
    assert checks["firewall"]["status"] == "UNKNOWN"
    assert checks["ssh"]["status"] == "UNKNOWN"


def test_install_cron_is_idempotent_keeps_foreign_lines_and_can_remove(host):
    cron = host["state"] / "crontab"
    for _ in range(2):
        assert _run(host, "install_cron.sh").returncode == 0
    text = cron.read_text()
    assert text.count("# BEGIN aiq-managed") == 1 and text.count("# END aiq-managed") == 1
    assert "unrelated job, must survive" in text and "MAILTO=''" in text
    assert text.count("dr_drill.sh --drill") == 1 and text.count("aiq guardian check") == 1
    assert "AIQ_OFFHOST_DIR" not in text
    assert _run(host, "install_cron.sh", "--offhost", str(host["offhost"])).returncode == 0
    assert cron.read_text().count(f"AIQ_OFFHOST_DIR={host['offhost']} ") == 2
    assert _run(host, "install_cron.sh", "--remove").returncode == 0
    text = cron.read_text()
    assert "aiq-managed" not in text and "dr_drill" not in text and "unrelated job, must survive" in text


def test_install_cron_refuses_unmanaged_duplicates_and_bad_targets(host):
    cron = host["state"] / "crontab"
    cron.write_text("15 3 * * * bash ~/app/infrastructure/vps/dr_drill.sh\n")
    r = _run(host, "install_cron.sh")
    assert r.returncode == 1 and "unmanaged" in r.stdout
    assert cron.read_text() == "15 3 * * * bash ~/app/infrastructure/vps/dr_drill.sh\n"  # unchanged
    cron.write_text("")
    assert _run(host, "install_cron.sh", "--offhost", str(host["tmp"] / "missing")).returncode == 1
    assert _run(host, "install_cron.sh", "--offhost", "/tmp/a b").returncode == 1
    assert cron.read_text() == ""


def test_scripts_are_executable_and_documented():
    guide = (REPO / "docs/DEPLOYMENT_GUIDE.md").read_text()
    for name in ("preflight.sh", "install_cron.sh"):
        assert (VPS / name).stat().st_mode & stat.S_IXUSR
        assert name in guide
    assert os.access(VPS / "deploy.sh", os.R_OK)


def test_review_findings_fooling_attempts_are_caught(host):
    """Regression for the 2026-12-19 review: each of these once produced a false PASS."""
    st, app = host["state"], host["app"]
    # keyboard-interactive password login left on
    (st / "sshd").write_text("passwordauthentication no\nkbdinteractiveauthentication yes\npermitrootlogin no\n")
    # web stopped: absent from the list, migrate failed
    (st / "ps").write_text("postgres|running|healthy|0\norchestrator|running|healthy|0\nmigrate|exited||1\n")
    # exchange credentials via `export`, an indented line, and a secrets/ file
    with (app / ".env").open("a") as f:
        f.write(f"export KRAKEN_KEY={SECRET_VALUE}\n  BYBIT_TOKEN={SECRET_VALUE}\n")
    (app / "secrets/binance_api_secret").write_text(SECRET_VALUE)
    (app / "secrets/binance_api_secret").chmod(0o600)
    # only the monthly drill and commented-out jobs: no daily backup, no dead-man
    (st / "crontab").write_text(
        "45 3 1 * * bash /x/infrastructure/vps/dr_drill.sh --drill >> /x/dr.log 2>&1\n"
        "  # 15 3 * * * bash /x/infrastructure/vps/dr_drill.sh\n # */15 * * * * aiq guardian check\n"
    )
    rc, checks, text = _preflight(host)
    assert rc == 1
    assert checks["ssh"]["status"] == "FAIL"
    assert checks["services"]["status"] == "FAIL"
    assert "web(missing)" in checks["services"]["detail"] and "migrate(exited exit 1)" in checks["services"]["detail"]
    detail = checks["no_exchange_credentials"]["detail"]
    assert "KRAKEN_KEY" in detail and "BYBIT_TOKEN" in detail and "secrets/binance_api_secret" in detail
    assert "daily-backup" in checks["schedule"]["detail"] and "guardian-dead-man" in checks["schedule"]["detail"]
    assert "monthly-drill" not in checks["schedule"]["detail"]
    assert SECRET_VALUE not in text


def test_install_cron_rejects_injection_and_broken_markers_and_sets_private_umask(host):
    cron = host["state"] / "crontab"
    for bad in ("/tmp/off;id>/tmp/PWNED;", "/tmp/a&&id", "/tmp/x#", "/tmp/a\n@hourly\tid", "relative/dir"):
        r = _run(host, "install_cron.sh", "--offhost", bad)
        assert r.returncode == 1, bad
    assert "PWNED" not in cron.read_text() and "@hourly" not in cron.read_text()
    assert _run(host, "install_cron.sh").returncode == 0
    lines = [
        ln for ln in cron.read_text().splitlines() if not ln.startswith("#") and ("dr_drill" in ln or "guardian check" in ln)
    ]
    assert len(lines) == 3 and all(" umask 077; " in ln for ln in lines)
    # a BEGIN marker without END would make the block removal swallow the user's later lines: refused
    text = cron.read_text().replace("# END aiq-managed\n", "") + "0 6 * * * /usr/bin/true  # later user job\n"
    cron.write_text(text)
    r = _run(host, "install_cron.sh")
    assert r.returncode == 1 and "markers" in r.stdout
    assert cron.read_text() == text
