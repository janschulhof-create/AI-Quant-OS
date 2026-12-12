"""API key handling: .env / *_FILE loading, no leaks into logs, repr, the repository or the dashboard.
All key values here are FAKE strings built at runtime (never a real credential)."""
import logging
import os
import subprocess

import pytest

from aiq.agents.credentials import (
    REDACTED,
    SecretRedactionFilter,
    anthropic_credential,
    get_credential,
    load_dotenv,
    redact,
    scan_for_secrets,
)
from aiq.agents.runtime import build_llm_gateway, kill_switch_on
from aiq.registry.db import make_session_factory
from tests.conftest import REPO

FAKE = "sk-" + "ant-api03-" + "x" * 40   # fake, assembled at runtime so the repository scan stays clean


def test_dotenv_loads_names_without_overriding(tmp_path, monkeypatch):
    monkeypatch.delenv("AIQ_TEST_A", raising=False)
    monkeypatch.setenv("AIQ_TEST_B", "from-env")
    f = tmp_path / ".env"
    f.write_text(f"# comment\nAIQ_TEST_A='{FAKE}'\nexport AIQ_TEST_B=from-file\nAIQ_TEST_C=v # trailing\n")
    f.chmod(0o600)
    names = load_dotenv(f)
    assert "AIQ_TEST_A" in names and "AIQ_TEST_B" not in names
    assert os.environ["AIQ_TEST_A"] == FAKE and os.environ["AIQ_TEST_B"] == "from-env"
    assert os.environ["AIQ_TEST_C"] == "v"
    for k in ("AIQ_TEST_A", "AIQ_TEST_C"):
        monkeypatch.delenv(k)


def test_credential_sources_and_repr(tmp_path):
    c = anthropic_credential({"ANTHROPIC_API_KEY": FAKE})
    assert c.present and c.source == "env:ANTHROPIC_API_KEY" and len(c.fingerprint) == 8
    assert FAKE not in repr(c) and FAKE not in str(c) and FAKE not in f"{c}"
    secret = tmp_path / "key"
    secret.write_text(FAKE + "\n")
    c2 = get_credential("ANTHROPIC_API_KEY", {"ANTHROPIC_API_KEY_FILE": str(secret)})
    assert c2.present and c2.reveal() == FAKE and c2.source.startswith("file:")
    assert not anthropic_credential({}).present


def test_log_redaction_covers_messages_args_and_tracebacks(caplog):
    lg = logging.getLogger("aiq.test.redaction")
    f = SecretRedactionFilter({"ANTHROPIC_API_KEY": FAKE})
    caplog.handler.addFilter(f)
    try:
        lg.warning("key is %s", FAKE)
        lg.warning("embedded sk-ant-" + "abcdefghijklmnop" + " in text")
        try:
            raise RuntimeError(f"auth failed for {FAKE}")
        except RuntimeError:
            lg.exception("boom")
    finally:
        caplog.handler.removeFilter(f)
    text = caplog.text + "".join(r.exc_text or "" for r in caplog.records)
    assert FAKE not in text and "sk-ant-" + "abcdefghijklmnop" not in text and REDACTED in text


def test_redact_patterns():
    assert redact(f"x {FAKE} y") == f"x {REDACTED} y"
    assert redact("ghp_" + "a" * 36) == REDACTED


def test_repository_contains_no_secrets_and_env_is_ignored():
    files = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True).stdout.split()
    if not files:
        pytest.skip("not a git checkout")
    assert scan_for_secrets([REPO / f for f in files if (REPO / f).is_file()]) == []
    ignored = subprocess.run(["git", "check-ignore", ".env", ".env.local", "secrets/x"], cwd=REPO,
                             capture_output=True, text=True).stdout.split()
    assert ".env" in ignored and ".env.local" in ignored
    assert ".env" in (REPO / ".dockerignore").read_text().split()


def test_kill_switch_semantics():
    assert kill_switch_on({}) and kill_switch_on({"AIQ_LLM_ENABLED": "true"})
    for off in ("false", "0", "off", "no", "FALSE"):
        assert not kill_switch_on({"AIQ_LLM_ENABLED": off})


def test_gateway_activates_only_with_a_credential(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'g.db'}")
    g = build_llm_gateway(REPO / "config", sf, env={})
    assert not g.enabled and g.availability()["status"] == "PAUSED_NO_CREDENTIAL"
    g2 = build_llm_gateway(REPO / "config", sf, env={"ANTHROPIC_API_KEY": FAKE})
    assert g2.enabled and g2.credential_source.startswith("env:ANTHROPIC_API_KEY")
    assert FAKE not in g2.credential_source
    g3 = build_llm_gateway(REPO / "config", sf, env={"ANTHROPIC_API_KEY": FAKE, "AIQ_LLM_ENABLED": "false"})
    assert not g3.enabled


def test_key_provided_at_runtime_is_picked_up_without_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("AIQ_LLM_ENABLED", raising=False)
    sf = make_session_factory(f"sqlite:///{tmp_path / 'g.db'}")
    g = build_llm_gateway(REPO / "config", sf)
    assert g.availability(probe=False)["status"] == "PAUSED_NO_CREDENTIAL"
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE)
    a = g.availability(probe=False)
    assert a["status"] == "ACTIVE" and g.enabled and FAKE not in a["credential_source"]


def test_anthropic_key_alias_for_hosts_that_strip_the_standard_name():
    c = anthropic_credential({"AIQ_ANTHROPIC_API_KEY": FAKE})
    assert c.present and c.source == "env:AIQ_ANTHROPIC_API_KEY" and FAKE not in repr(c)
    # the standard name still wins when both are set
    assert anthropic_credential({"ANTHROPIC_API_KEY": FAKE, "AIQ_ANTHROPIC_API_KEY": FAKE + "x"}).name == "ANTHROPIC_API_KEY"
