import re
import subprocess

from tests.conftest import REPO

SECRET_PATTERNS = [re.compile(p) for p in (r"sk-ant-[A-Za-z0-9_-]{20,}", r"AKIA[0-9A-Z]{16}",
                                            r"-----BEGIN (RSA |EC )?PRIVATE KEY-----", r"ghp_[A-Za-z0-9]{30,}")]


def _tracked_files():
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=REPO,
                         capture_output=True, text=True, check=True).stdout.split()
    return [REPO / f for f in out if (REPO / f).is_file()]


def test_no_secrets_in_repository():
    for f in _tracked_files():
        if f.suffix in {".zip", ".parquet", ".db", ".sqlite3"}:
            continue
        body = f.read_text(errors="ignore")
        for p in SECRET_PATTERNS:
            assert not p.search(body), f"possible secret in {f}"


def test_env_example_has_no_secret_values():
    for line in (REPO / ".env.example").read_text().splitlines():
        if line.strip() and not line.startswith("#") and any(k in line for k in ("KEY", "SECRET", "TOKEN", "PASSWORD")):
            assert line.split("=", 1)[1].strip() == "", f"secret value in .env.example: {line}"


def test_data_and_env_are_gitignored():
    gi = (REPO / ".gitignore").read_text()
    for entry in ("data/", ".env"):
        assert entry in gi
