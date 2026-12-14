"""`aiq user` CLI: add / passwd / role (software test, SQLite)."""
from __future__ import annotations

import json

import pytest

from aiq import cli
from aiq.api.auth import AuthError, AuthService
from aiq.registry.db import make_session_factory


def _setup(tmp_path, monkeypatch, passwords):
    url = f"sqlite:///{tmp_path / 'u.db'}"
    monkeypatch.setenv("AIQ_DATABASE_URL", url)
    it = iter(passwords)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(it))
    return url


def test_passwd_changes_password_and_revokes_sessions(tmp_path, monkeypatch, capsys):
    old, new = "old-password-123", "new-password-456"
    url = _setup(tmp_path, monkeypatch, [old, old, new, new])
    assert cli.main(["user", "add", "jan", "--role", "admin"]) == 0
    auth = AuthService(make_session_factory(url))
    token = auth.login("jan", old, client="t")["token"]
    assert auth.resolve(token)["username"] == "jan"
    assert cli.main(["user", "passwd", "jan"]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["action"] == "passwd"
    assert auth.users()[0]["role"] == "admin"
    with pytest.raises(AuthError):
        auth.resolve(token)  # existing sessions are revoked
    with pytest.raises(AuthError):
        auth.login("jan", old, client="t2")
    assert auth.login("jan", new, client="t3")["role"] == "admin"


def test_passwd_mismatch_and_unknown_user_refused(tmp_path, monkeypatch, capsys):
    _setup(tmp_path, monkeypatch, ["a-password-1234", "different-12345", "x-password-1234", "x-password-1234"])
    assert cli.main(["user", "passwd", "jan"]) == 2
    assert "differ" in capsys.readouterr().out
    assert cli.main(["user", "passwd", "nobody"]) == 2
    assert "unknown user" in capsys.readouterr().out


def test_role_requires_explicit_role(tmp_path, monkeypatch, capsys):
    url = _setup(tmp_path, monkeypatch, ["pw-123456789012", "pw-123456789012"])
    assert cli.main(["user", "add", "eva"]) == 0
    auth = AuthService(make_session_factory(url))
    assert auth.users()[0]["role"] == "viewer"
    assert cli.main(["user", "role", "eva"]) == 2
    assert cli.main(["user", "role", "eva", "--role", "operator"]) == 0
    assert auth.users()[0]["role"] == "operator"
