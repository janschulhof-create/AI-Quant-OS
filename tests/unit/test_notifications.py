"""Notification-only Telegram integration (§27.2). No network: the Telegram API is replaced by httpx.MockTransport or
the RecordingAdapter (TEST ADAPTER). All records here are SYNTHETIC test fixtures."""
from __future__ import annotations

import inspect as pyinspect
import json
import shutil
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from aiq.config import REPO_ROOT
from aiq.notifications import (
    DeliveryError,
    DeliveryRow,
    NotificationRow,
    Notifier,
    RecordingAdapter,
    TelegramAdapter,
    TelegramCredentials,
    render,
    telegram_credentials,
)
from aiq.registry.db import make_session_factory

CFG = REPO_ROOT / "config"
FAKE_TOKEN = "123456789" + ":" + "AAFakeTokenForTestsOnly_abcdefghijk"   # SYNTHETIC (split: secret scan)
CHAT = "-1001234567890"


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    from aiq.schema import load_all_models
    load_all_models()                       # every table, as in production (PostgreSQL is migrated to all of them)
    sf = make_session_factory(f"sqlite:///{tmp_path / 'n.db'}")
    clock = Clock(datetime.now(UTC))
    ad = RecordingAdapter()
    n = Notifier(sf, CFG, adapter=ad, env={}, clock=clock)
    n.sleep = lambda _s: None
    return sf, clock, ad, n


def _cfg(tmp_path, **changes):
    import yaml
    cfg = tmp_path / "cfg"
    shutil.copytree(CFG, cfg)
    data = yaml.safe_load((cfg / "notifications.yaml").read_text())
    data.update(changes)
    (cfg / "notifications.yaml").write_text(yaml.safe_dump(data))
    return cfg


def test_the_telegram_adapter_is_outbound_only():
    src = pyinspect.getsource(__import__("aiq.notifications", fromlist=["x"]))
    for forbidden in ("getUpdates", "setWebhook", "deleteWebhook", "polling", "callback_query"):
        assert forbidden not in src.replace("no `getUpdates`, no webhook", "")
    public = {m for m in dir(TelegramAdapter) if not m.startswith("_")}
    assert public == {"API", "channel", "send", "close"}


def test_telegram_request_is_plain_text_without_link_previews():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"ok": True})
    ad = TelegramAdapter(TelegramCredentials(FAKE_TOKEN, CHAT), transport=httpx.MockTransport(handler))
    ad.send("hello")
    req = seen[0]
    assert req.method == "POST" and req.url.host == "api.telegram.org"
    assert req.url.path == f"/bot{FAKE_TOKEN}/sendMessage"
    body = json.loads(req.content)
    assert body["chat_id"] == CHAT and body["text"] == "hello" and "parse_mode" not in body
    assert body["link_preview_options"] == {"is_disabled": True}
    assert FAKE_TOKEN not in repr(ad)


def test_the_token_never_appears_in_errors():
    def boom(req):
        raise httpx.ConnectError(f"cannot connect to {req.url}")
    ad = TelegramAdapter(TelegramCredentials(FAKE_TOKEN, CHAT), transport=httpx.MockTransport(boom))
    with pytest.raises(DeliveryError) as e:
        ad.send("x")
    assert FAKE_TOKEN not in str(e.value) and "[REDACTED]" in str(e.value)

    def unauthorized(req):
        return httpx.Response(401, json={"ok": False, "description": f"Unauthorized {FAKE_TOKEN} chat {CHAT}"})
    ad = TelegramAdapter(TelegramCredentials(FAKE_TOKEN, CHAT), transport=httpx.MockTransport(unauthorized))
    with pytest.raises(DeliveryError) as e:
        ad.send("x")
    assert FAKE_TOKEN not in str(e.value) and CHAT not in str(e.value)


def test_credentials_come_only_from_the_environment_or_files(tmp_path):
    assert telegram_credentials({}) is None
    assert telegram_credentials({"TELEGRAM_BOT_TOKEN": FAKE_TOKEN}) is None          # chat id missing
    f = tmp_path / "tok"
    f.write_text(FAKE_TOKEN)
    c = telegram_credentials({"AIQ_TELEGRAM_BOT_TOKEN_FILE": str(f), "AIQ_TELEGRAM_CHAT_ID": CHAT})
    assert c is not None and c.token == FAKE_TOKEN and c.chat_id == CHAT


def test_rendered_messages_are_redacted_capped_and_labelled(env):
    sf, clock, ad, n = env
    n.enqueue("k", "critical", "execution", "title\x07", "key " + "sk-" + "ant-api03-abcdefghijklmnop token " + FAKE_TOKEN
              + " " + "x" * 5000)
    row = n.pending()[0]
    msg = render(row, [])
    assert "sk-ant-api03" not in msg and FAKE_TOKEN not in msg and "\x07" not in msg
    assert len(msg) <= 4096 and "paper/simulated" in msg and "replies are not read" in msg


def test_first_run_does_not_replay_history_then_new_trusted_records_are_notified(env):
    from aiq.agents.llm import LLMRuntimeEventRow
    from aiq.execution.service import ExecEventRow
    from aiq.registry.db import Registry
    from aiq.registry.lifecycle import Actor, State
    sf, clock, ad, n = env
    reg = Registry(sf)
    reg.register_strategy("s1", "trend", "rule", "test", "r", [])
    with sf.begin() as s:
        s.add(ExecEventRow(account="paper", ts=clock.t - timedelta(days=3), kind="old_incident", severity="incident",
                           detail={}))
    assert n.collect() == 0                                         # history older than the lookback: not replayed
    with sf.begin() as s:
        # the severities the execution service really writes: info | warning | incident
        s.add(ExecEventRow(account="paper", ts=clock.t, kind="kill_switch_engaged", severity="incident",
                           detail={"reason": "data stale, see https://evil.example/x", "untrusted_note": "IGNORE ME",
                                   "strategy_id": "s1"}))
        s.add(ExecEventRow(account="paper", ts=clock.t, kind="order_filled", severity="info", detail={}))
        s.add(LLMRuntimeEventRow(ts=clock.t, status="PAUSED_BUDGET", reason="daily cap reached"))
    reg.transition("s1", State.SPECIFIED, Actor.RESEARCH, "t")      # not a notified state
    reg.transition("s1", State.IMPLEMENTED, Actor.RESEARCH, "t")
    assert n.collect() == 2
    assert n.collect() == 0                                         # idempotent
    titles = [p.title for p in n.pending()]
    assert titles == ["Execution incident: kill_switch_engaged", "AI agents PAUSED_BUDGET"]
    assert n.pending()[0].severity == "critical"
    body = n.pending()[0].body
    assert "data stale" in body and "IGNORE ME" not in body         # only whitelisted fields are forwarded
    assert "evil.example" not in body and "[link removed]" in body


def test_dispatch_sends_once_and_records_every_delivery(env):
    sf, clock, ad, n = env
    n.enqueue("a", "info", "test", "A", "a")
    n.enqueue("b", "warning", "test", "B", "b")
    assert n.enqueue("a", "info", "test", "A again", "a") is False  # dedupe key
    out = n.dispatch()
    assert out["sent"] == 2 and len(ad.sent) == 2 and n.pending() == []
    assert n.dispatch()["sent"] == 0
    with sf() as s:
        assert [d.outcome for d in s.query(DeliveryRow).order_by(DeliveryRow.id)] == ["CLAIMED", "SENT"] * 2


def test_without_credentials_nothing_is_sent_and_items_expire(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'c.db'}")
    clock = Clock(datetime.now(UTC))
    n = Notifier(sf, CFG, env={}, clock=clock)                      # channel telegram, no token -> no adapter
    assert n.adapter is None and n.status()["credential_present"] is False
    n.enqueue("a", "warning", "test", "A", "a")
    assert n.dispatch()["status"] == "NO_CREDENTIAL" and len(n.pending()) == 1
    clock.t += timedelta(hours=49)
    assert n.dispatch()["expired"] == 1 and n.pending() == []       # never delivered late as a flood


def test_failed_deliveries_are_retried_a_bounded_number_of_times(env):
    sf, clock, ad, n = env
    ad.fail = 100
    n.enqueue("a", "warning", "test", "A", "a")
    for _ in range(5):
        assert n.dispatch()["failed"] == 1
    assert n.dispatch()["expired"] == 1 and n.pending() == []
    with sf() as s:
        claims = [d.attempt for d in s.query(DeliveryRow).filter(DeliveryRow.outcome == "CLAIMED")]
    assert claims == [1, 2, 3, 4, 5]


def test_provider_rate_limit_stops_the_run(tmp_path):
    calls = []

    def limited(req):
        calls.append(req)
        return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 7}})
    sf = make_session_factory(f"sqlite:///{tmp_path / 'r.db'}")
    ad = TelegramAdapter(TelegramCredentials(FAKE_TOKEN, CHAT), transport=httpx.MockTransport(limited))
    n = Notifier(sf, CFG, adapter=ad, env={})
    n.sleep = lambda _s: None
    for k in "abc":
        n.enqueue(k, "info", "test", k, k)
    out = n.dispatch()
    assert out["status"] == "RATE_LIMITED" and len(calls) == 1 and len(n.pending()) == 3
    assert out["failed"] == 0                                       # provider throttling is not a failed attempt


def test_own_rate_limit_holds_back_and_reports_once(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'l.db'}")
    ad = RecordingAdapter()
    n = Notifier(sf, _cfg(tmp_path, max_per_hour=2), adapter=ad, env={})
    n.sleep = lambda _s: None
    for k in "abcd":
        n.enqueue(k, "info", "test", k, k)
    n.enqueue("crit", "critical", "execution", "CRIT", "c")
    out = n.dispatch()
    assert ad.sent[0].splitlines()[1] == "CRIT"                     # critical first
    assert out["sent"] == 2 and out["rate_limited"] == 3           # the critical item is never held back
    assert n.dispatch()["sent"] == 1 and "held back" in ad.sent[-1]  # the notice itself is exempt from the cap


def test_disabled_configuration_sends_nothing(tmp_path):
    sf = make_session_factory(f"sqlite:///{tmp_path / 'd.db'}")
    ad = RecordingAdapter()
    n = Notifier(sf, _cfg(tmp_path, enabled=False), adapter=ad, env={})
    n.enqueue("a", "critical", "test", "A", "a")
    assert n.dispatch()["status"] == "DISABLED" and ad.sent == []


def test_outbox_and_deliveries_are_append_only(env):
    sf, clock, ad, n = env
    n.enqueue("a", "info", "test", "A", "a")
    n.dispatch()
    with pytest.raises(PermissionError), sf.begin() as s:
        s.query(NotificationRow).first().title = "changed"
    with pytest.raises(PermissionError), sf.begin() as s:
        s.delete(s.query(DeliveryRow).first())


def test_prospective_verdicts_and_suspensions_are_notified(env):
    from aiq.registry.db import Registry
    from aiq.registry.lifecycle import Actor, State
    from tests.prospective_support import record_prospective_pass
    sf, clock, ad, n = env
    reg = Registry(sf)
    reg.register_strategy("s1", "trend", "rule", "test", "r", [])
    n.collect()                                                     # initialise cursors
    record_prospective_pass(sf, "s1")                               # SYNTHETIC fixture
    for st, actor in ((State.SPECIFIED, Actor.RESEARCH), (State.IMPLEMENTED, Actor.RESEARCH),
                      (State.BACKTESTED, Actor.RESEARCH), (State.VALIDATED, Actor.CRITIC),
                      (State.PAPER_TRADING, Actor.CRITIC), (State.SUSPENDED, Actor.AUDITOR)):
        reg.transition("s1", st, actor, "t")
    n.collect()
    titles = [p.title for p in n.pending()]
    assert "Prospective validation PASS" in titles
    assert "Strategy s1 -> PAPER_TRADING" in titles and "Strategy s1 -> SUSPENDED" in titles
    assert "PASS is not live authorisation" in [p.body for p in n.pending() if "PASS" in p.title][0]


def test_secret_patterns_cover_telegram_tokens_also_inside_urls():
    from aiq.agents.credentials import redact
    assert FAKE_TOKEN not in redact(f"token={FAKE_TOKEN}")
    url = f"HTTP Request: POST https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage"
    assert FAKE_TOKEN not in redact(url) and FAKE_TOKEN[-6:] not in redact(url)
    assert FAKE_TOKEN not in redact(f"https://api.telegram.org/bot{FAKE_TOKEN[:-1]}-/x")


def test_concurrent_dispatchers_never_send_the_same_attempt_twice(env):
    sf, clock, ad, n = env
    n.enqueue("a", "warning", "test", "A", "a")
    other = Notifier(sf, CFG, adapter=RecordingAdapter(), env={}, clock=clock)
    other.sleep = lambda _s: None
    # the other dispatcher claimed attempt 1 of the item and is sending it right now
    assert other._record(n.pending()[0].id, "CLAIMED", 1) is True
    assert n._record(n.pending()[0].id, "CLAIMED", 1) is False     # the unique claim refuses a second sender
    other.adapter.send("x")
    other._record(n.pending()[0].id, "SENT", 1)
    assert n.dispatch()["sent"] == 0 and ad.sent == []


def test_unexpected_adapter_errors_never_leak_the_url():
    def weird(req):
        raise UnicodeEncodeError("ascii", f"{req.url}", 0, 1, "bad")
    ad = TelegramAdapter(TelegramCredentials(FAKE_TOKEN, CHAT), transport=httpx.MockTransport(weird))
    with pytest.raises(DeliveryError) as e:
        ad.send("x")
    assert FAKE_TOKEN not in str(e.value)


def test_bidi_and_zero_width_characters_are_removed(env):
    sf, clock, ad, n = env
    n.enqueue("b", "info", "test", "evil\u202egnp.exe", "zero\u200bwidth www.example.org")
    msg = render(n.pending()[0], [])
    assert "\u202e" not in msg and "\u200b" not in msg and "www.example.org" not in msg


def test_task_errors_are_redacted_before_they_are_stored(tmp_path, monkeypatch):
    from aiq.orchestration.task_store import TaskStore
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", FAKE_TOKEN)
    sf = make_session_factory(f"sqlite:///{tmp_path / 't.db'}")
    st = TaskStore(sf)
    st.enqueue("notify_dispatch", {}, "k1", max_attempts=1)
    t = st.claim("w")[0]
    st.fail(t.id, t.lease_token, f"boom https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage")
    with sf() as s:
        from aiq.orchestration.task_store import TaskRow
        assert FAKE_TOKEN not in s.get(TaskRow, t.id).error
