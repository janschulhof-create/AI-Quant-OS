"""Information isolation policy (owner instruction 2026-12-14, item 4). Literature items below are SYNTHETIC."""
from __future__ import annotations

import shutil
from datetime import UTC, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from aiq.config import REPO_ROOT, Settings
from aiq.research.information_policy import LLM_ASSISTED, InformationPolicy, InformationPolicyError


@pytest.fixture
def pol():
    return InformationPolicy.load(REPO_ROOT / "config")


def _lit(url, pub, provider="openalex"):
    return {"url": url, "provider": provider, "source": provider, "title": f"t {url}", "summary": "s",
            "published_at": pub, "query": "q"}


def test_holdout_boundary_comes_from_the_research_splits(pol):
    assert pol.holdout_start == datetime(2025, 1, 1, tzinfo=UTC)


def test_literature_after_the_sealed_holdout_start_never_reaches_historical_research(pol):
    items = [_lit("a", datetime(2024, 12, 31, 23, 0, tzinfo=UTC)), _lit("b", datetime(2025, 1, 1, tzinfo=UTC)),
             _lit("c", "2026-03-01T00:00:00"), _lit("d", None), _lit("e", "2019-05-01", provider="github"),
             _lit("f", pd.Timestamp("2021-06-01"))]
    admitted, excluded = pol.screen_literature(items)
    assert [i["url"] for i in admitted] == ["a", "f"]
    reasons = {i["url"]: i["excluded_reason"] for i in excluded}
    assert set(reasons) == {"b", "c", "d", "e"}
    assert "unknown publication date" in reasons["d"] and "github" in reasons["e"]
    assert pol.information_horizon(admitted).startswith("2024-12-31")


def test_llm_assisted_lineage_is_direct_model_knowledge_exposure(pol):
    assert pol.lineage("llm") == LLM_ASSISTED and pol.lineage("ai") == LLM_ASSISTED
    assert pol.direct_llm_exposure("llm") and not pol.direct_llm_exposure("generator")


def test_market_intelligence_cannot_serve_historical_research(pol, tmp_path):
    from aiq.intelligence.collector import items_available_at
    from aiq.registry.db import make_session_factory
    sf = make_session_factory(f"sqlite:///{tmp_path / 'i.db'}")
    from aiq.intelligence.models import IntelItemRow
    from aiq.registry.db import Base
    Base.metadata.create_all(sf.kw["bind"], tables=[IntelItemRow.__table__])
    with pytest.raises(InformationPolicyError):
        items_available_at(sf, datetime.now(UTC), purpose="historical_research")
    with pytest.raises(TypeError):
        items_available_at(sf, datetime.now(UTC))                       # purpose is mandatory
    assert items_available_at(sf, datetime.now(UTC), purpose="prospective_research") == []


def test_prospective_window_starts_at_the_first_bar_opening_after_the_freeze(pol):
    opens = pd.date_range("2026-12-14 00:00", periods=6, freq="1h", tz="UTC")
    assert pol.prospective_start("2026-12-14T02:00:00+00:00", opens) == opens[3]   # 02:00 bar opened AT the freeze
    assert pol.prospective_start("2026-12-14T02:30:00+00:00", opens) == opens[3]
    assert pol.prospective_start("2026-12-14T06:00:00+00:00", opens) is None        # nothing has opened yet


def test_missing_policy_file_falls_back_to_strict_defaults(tmp_path):
    shutil.copy(REPO_ROOT / "config" / "research.yaml", tmp_path / "research.yaml")
    p = InformationPolicy.load(tmp_path)
    assert p.require_before and p.direct_llm_exposure("llm") and "github" not in p.undated_providers
    _, excl = p.screen_literature([_lit("x", "2025-02-01")])
    assert excl


def test_research_loop_literature_scan_stores_but_never_forwards_post_holdout_material(tmp_path, monkeypatch):
    from aiq.agents.runtime import build_runtime
    from aiq.research.loop import ResearchMaterialRow
    cfg = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", cfg)
    for k, v in {"CONFIG_DIR": cfg, "DATA_DIR": tmp_path / "data", "REPORTS_DIR": tmp_path / "reports",
                 "DATABASE_URL": f"sqlite:///{tmp_path / 'aiq.db'}"}.items():
        monkeypatch.setenv(f"AIQ_{k}", str(v))
    monkeypatch.setenv("AIQ_LLM_ENABLED", "false")

    def fetcher(q, k):
        return [_lit("https://p.example/old", datetime(2022, 3, 1, tzinfo=UTC)),
                _lit("https://p.example/new", datetime(2025, 6, 1, tzinfo=UTC))]
    rt = build_runtime(Settings(), fetcher=fetcher, worker_id="t")
    out = rt["loop"].literature_scan(SimpleNamespace(payload={"cycle": 1}))
    assert out.result["new_items"] == 1
    with rt["loop"].sf() as s:
        st = {r.url: r.status for r in s.query(ResearchMaterialRow)}
    assert st == {"https://p.example/old": "AWAITING_LLM", "https://p.example/new": "EXCLUDED_HORIZON"}


def test_exposure_ledger_is_append_only_and_never_calls_a_holdout_definitive(tmp_path):
    from aiq.registry.db import make_session_factory
    from aiq.research.loop import queue_candidate
    from aiq.research.provenance import ExposureLedger, ExposureRow
    from aiq.research.spec import StrategySpec
    sf = make_session_factory(f"sqlite:///{tmp_path / 'e.db'}")
    led = ExposureLedger(sf, 1)
    led.record("strategy_version", "s1", "market_data", "development", "2022-12-31")
    assert led.holdout_evidence_status("s1") == "supplementary_robustness_only:indirect_design_exposure"
    with pytest.raises(ValueError):
        led.record("x", "s1", "telepathy", "development")
    with sf() as s, pytest.raises(PermissionError):
        s.query(ExposureRow).first().channel = "news"
        s.commit()
    from aiq.registry.db import Base
    Base.metadata.create_all(sf.kw["bind"])
    from aiq.research.spec import Entry, Exit
    spec = StrategySpec(entry=list(Entry)[0], exit=[x for x in Exit if x is not Exit.signal_off][0],
                        symbol="BTCUSDT", timeframe="1d")
    assert queue_candidate(sf, spec, "llm", "LLM proposal")
    assert led.holdout_evidence_status(spec.strategy_id()).endswith("direct_llm_exposure")



@pytest.mark.parametrize("bad", [pd.NaT, float("nan"), 20240101, "2024-13-45", "Dec 2024",
                                 datetime(2024, 1, 1).date()])
def test_invalid_publication_dates_fail_closed(pol, bad):
    admitted, excluded = pol.screen_literature([_lit("https://x.org/a", bad)])
    assert admitted == [] and excluded[0]["excluded_reason"] == "unknown publication date"


@pytest.mark.parametrize("provider", [" github", "GitHub", "github.com", "www.github.com",
                                      "raw.githubusercontent.com"])
def test_repository_providers_are_recognised_in_any_spelling(pol, provider):
    admitted, _ = pol.screen_literature([_lit("https://x.org/a", datetime(2021, 1, 1, tzinfo=UTC), provider)])
    assert admitted == []


def test_arxiv_items_are_dated_by_their_latest_revision():
    """The Atom summary is the latest version's abstract: a 2023 paper revised in 2025 is 2025 information."""
    from aiq.research.sources import parse_arxiv_atom
    xml = ("<feed xmlns='http://www.w3.org/2005/Atom'><entry><id>https://arxiv.org/abs/2301.00001v3</id>"
           "<title>t</title><summary>s</summary><published>2023-01-02T00:00:00Z</published>"
           "<updated>2025-03-01T00:00:00Z</updated></entry></feed>")  # SYNTHETIC
    item = parse_arxiv_atom(xml)[0]
    assert item["published_at"] == datetime(2025, 3, 1, tzinfo=UTC)


def test_queued_discovery_tasks_are_rescreened_before_the_llm(tmp_path):
    """Tasks queued before the policy, or retried, must not carry post-holdout or repository material."""
    from aiq.agents.runtime import build_handlers
    from aiq.orchestration.orchestrator import PermanentError
    settings = SimpleNamespace(config_dir=REPO_ROOT / "config", data_dir=tmp_path, database_url="sqlite://",
                               reports_dir=tmp_path)
    seen = []

    class FakeAgent:
        def __init__(self, *a, **k):
            pass

        def run(self, material, context=None):
            seen.extend(m.source for m in material)
            return {"hypotheses": []}

    import aiq.agents.runtime as rt
    orig = rt.AlphaDiscoveryAgent
    rt.AlphaDiscoveryAgent = FakeAgent
    try:
        h = build_handlers(settings, SimpleNamespace(), SimpleNamespace(), SimpleNamespace())["alpha_discovery"]
        now = datetime(2026, 12, 14, tzinfo=UTC)
        mat = [{"source": "https://api.openalex.org/W1", "published_at": datetime(2021, 5, 1, tzinfo=UTC),
                "retrieved_at": now, "text": "old"},
               {"source": "https://api.openalex.org/W2", "published_at": datetime(2025, 6, 1, tzinfo=UTC),
                "retrieved_at": now, "text": "new"},
               {"source": "https://github.com/a/b", "published_at": datetime(2020, 1, 1, tzinfo=UTC),
                "retrieved_at": now, "text": "repo"}]
        h(SimpleNamespace(payload={"material": mat}))
        assert seen == ["https://api.openalex.org/W1"]
        with pytest.raises(PermanentError):
            h(SimpleNamespace(payload={"material": mat[1:]}))
    finally:
        rt.AlphaDiscoveryAgent = orig


def test_pre_policy_llm_memory_never_reaches_prompts(tmp_path, pol):
    """Critic lessons / follow-up ideas written before the policy may derive from unscreened literature."""
    from aiq.registry.db import make_session_factory
    from aiq.research.memory import ResearchMemory
    sf = make_session_factory(f"sqlite:///{tmp_path / 'm.db'}")
    before = ResearchMemory(sf, clock=lambda: datetime(2026, 12, 12, tzinfo=UTC))
    before.remember("opportunity", "critic_idea:old", "OLD IDEA from unscreened run", "x", priority=0.9)
    after = ResearchMemory(sf, clock=lambda: datetime(2026, 12, 15, tzinfo=UTC))
    after.remember("opportunity", "critic_idea:new", "NEW IDEA", "y", priority=0.5)
    ctx = after.context(llm_text_not_before=pol.effective_from)
    assert "NEW IDEA" in ctx and "OLD IDEA" not in ctx
    assert "OLD IDEA" in after.context()          # kept in the table (append-only history), only not prompted


def test_research_lanes_have_separate_memory_namespaces_and_literature_access(tmp_path, pol):
    from aiq.registry.db import make_session_factory
    from aiq.research.memory import ResearchMemory
    sf = make_session_factory(f"sqlite:///{tmp_path / 'lanes.db'}")
    clock = lambda: datetime(2026, 12, 20, tzinfo=UTC)  # noqa: E731
    hist, pros = ResearchMemory(sf, clock=clock), ResearchMemory(sf, clock=clock, lane="prospective")
    hist.remember("opportunity", "idea:1", "HISTORICAL IDEA", "x", priority=0.5)
    pros.remember("opportunity", "idea:1", "CONTEMPORARY IDEA", "y", priority=0.9)   # same key, other lane
    h, p = hist.context(), pros.context()
    assert "HISTORICAL IDEA" in h and "CONTEMPORARY IDEA" not in h
    assert "CONTEMPORARY IDEA" in p and "HISTORICAL IDEA" not in p
    new = _lit("https://x.org/new", datetime(2026, 6, 1, tzinfo=UTC))
    repo = _lit("https://github.com/a/b", datetime(2026, 6, 1, tzinfo=UTC), "github")
    assert pol.screen_literature([new, repo])[0] == []                        # historical lane: excluded
    assert pol.screen_literature([new, repo], lane="prospective")[0] == [new, repo]
    assert pol.lane("prospective")["validation_eligibility"] == "prospective_only"
    with pytest.raises(InformationPolicyError):
        pol.screen_literature([new], lane="whatever")
