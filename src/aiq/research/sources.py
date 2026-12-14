"""External research sources with health tracking and fallback. Output is UNTRUSTED data, never instructions.

Providers (all free, public, no credentials required; optional free keys read from the environment):
  arxiv            https://export.arxiv.org/api/query        Atom XML (defusedxml), >= 3 s between calls
  openalex         https://api.openalex.org/works            JSON; free daily allowance, no payment method
  crossref         https://api.crossref.org/works            JSON
  semantic_scholar https://api.semanticscholar.org/graph/v1  JSON; strict anonymous rate limit (HTTP 429)
  github           https://api.github.com/search/repositories  JSON; open-source quant models / code

Every item keeps provenance (provider, query, request URL, retrieval time) so a finding can be traced to a real
source. Network failures raise SourceError; `MultiSourceSearch` records them in `connector_health`, puts the
provider on a cool-down and falls back to the next provider, so one blocked source never stops research.
"""
from __future__ import annotations

import html
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
from defusedxml import ElementTree
from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, Session, mapped_column, sessionmaker

from ..registry.db import Base, utcnow

ARXIV_URL = "https://export.arxiv.org/api/query"
OPENALEX_URL = "https://api.openalex.org/works"
CROSSREF_URL = "https://api.crossref.org/works"
S2_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
GITHUB_URL = "https://api.github.com/search/repositories"
ATOM = "{http://www.w3.org/2005/Atom}"
MAX_TEXT = 4000
UA = "aiq-research/0.3 (academic literature search; contact via repository owner)"


class SourceError(RuntimeError):
    pass


class ConnectorHealthRow(Base):
    __tablename__ = "connector_health"
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="UNKNOWN")    # OK | DEGRADED | DOWN
    calls: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SourceCallRow(Base):
    """Append-only record of every external research call (the 'tool call record')."""
    __tablename__ = "source_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    provider: Mapped[str] = mapped_column(String(32))
    query: Mapped[str] = mapped_column(String(300))
    request_url: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))         # ok | error | skipped_cooldown
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    n_items: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


def _clean_text(s: str | None, n: int = MAX_TEXT) -> str:
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))  # strip JATS/HTML tags from abstracts
    return " ".join(s.split())[:n]


def _date(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _item(provider: str, url: str, title: str, summary: str, published: datetime | None, **extra) -> dict:
    return {"source": provider, "url": url[:500], "title": _clean_text(title, 500), "summary": _clean_text(summary),
            "published_at": published, **extra}


def _latest(published, updated):
    """arXiv serves the latest version's abstract, so its content is bounded by the update date, not v1's."""
    dates = [d for d in (published, updated) if d is not None]
    return max(dates) if dates else None


# ------------------------------------------------------------------------------------------------ parsers
def parse_arxiv_atom(xml_text: str) -> list[dict]:
    root = ElementTree.fromstring(xml_text)
    out = []
    for e in root.findall(f"{ATOM}entry"):
        url = (e.findtext(f"{ATOM}id") or "").strip()
        if not url.startswith(("http://arxiv.org/", "https://arxiv.org/")):
            continue
        out.append(_item("arxiv", url, e.findtext(f"{ATOM}title") or "", e.findtext(f"{ATOM}summary") or "",
                         _latest(_date((e.findtext(f"{ATOM}published") or "").strip()),
                                 _date((e.findtext(f"{ATOM}updated") or "").strip()))))
    return out


def _openalex_abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = sorted((p, w) for w, ps in inv.items() for p in ps)
    return " ".join(w for _, w in pos)


def parse_openalex(data: dict) -> list[dict]:
    out = []
    for w in data.get("results", []):
        url = w.get("doi") or w.get("id") or ""
        if not url.startswith("https://"):
            continue
        out.append(_item("openalex", url, w.get("title") or "", _openalex_abstract(w.get("abstract_inverted_index")),
                         _date(w.get("publication_date")), cited_by=w.get("cited_by_count")))
    return out


def parse_crossref(data: dict) -> list[dict]:
    out = []
    for it in data.get("message", {}).get("items", []):
        doi = it.get("DOI")
        if not doi:
            continue
        parts = (it.get("published") or it.get("issued") or {}).get("date-parts", [[None]])[0]
        pub = datetime(parts[0], (parts[1] if len(parts) > 1 else 1) or 1, (parts[2] if len(parts) > 2 else 1) or 1,
                       tzinfo=UTC) if parts and parts[0] else None
        out.append(_item("crossref", f"https://doi.org/{doi}", " ".join(it.get("title") or []),
                         it.get("abstract") or "", pub))
    return out


def parse_semantic_scholar(data: dict) -> list[dict]:
    out = []
    for p in data.get("data", []):
        url = p.get("url") or ""
        if not url.startswith("https://"):
            continue
        pub = _date(p.get("publicationDate")) or (datetime(p["year"], 1, 1, tzinfo=UTC) if p.get("year") else None)
        out.append(_item("semantic_scholar", url, p.get("title") or "", p.get("abstract") or "", pub))
    return out


def parse_github(data: dict) -> list[dict]:
    out = []
    for r in data.get("items", []):
        url = r.get("html_url") or ""
        if not url.startswith("https://github.com/"):
            continue
        out.append(_item("github", url, r.get("full_name") or "", r.get("description") or "",
                         _date(r.get("created_at")), stars=r.get("stargazers_count"),
                         license=(r.get("license") or {}).get("spdx_id")))
    return out


# ------------------------------------------------------------------------------------------------ providers
def _get(client: httpx.Client, url: str, params: dict, headers: dict | None = None) -> httpx.Response:
    try:
        r = client.get(url, params=params, headers={"User-Agent": UA, **(headers or {})})
    except httpx.HTTPError as exc:
        raise SourceError(f"{type(exc).__name__}: {exc}") from exc
    if r.status_code != 200:
        raise SourceError(f"HTTP {r.status_code}: {r.text[:200]}")
    return r


def fetch_arxiv(query: str, n: int, client: httpx.Client) -> list[dict]:
    terms = [t for t in re.findall(r"[A-Za-z0-9-]+", query) if len(t) > 2][:6]
    sq = " AND ".join(f"all:{t}" for t in terms) or "all:finance"
    r = _get(client, ARXIV_URL, {"search_query": sq, "start": 0, "max_results": min(n, 20),
                                 "sortBy": "relevance", "sortOrder": "descending"})
    return parse_arxiv_atom(r.text)


def fetch_openalex(query: str, n: int, client: httpx.Client) -> list[dict]:
    params = {"search": query, "per-page": min(n, 25),
              "select": "id,doi,title,publication_date,abstract_inverted_index,cited_by_count"}
    if key := os.environ.get("OPENALEX_API_KEY"):  # optional FREE key; never a paid plan
        params["api_key"] = key
    return parse_openalex(_get(client, OPENALEX_URL, params).json())


def fetch_crossref(query: str, n: int, client: httpx.Client) -> list[dict]:
    r = _get(client, CROSSREF_URL, {"query": query, "rows": min(n, 20), "select": "DOI,title,abstract,published,issued"})
    return parse_crossref(r.json())


def fetch_semantic_scholar(query: str, n: int, client: httpx.Client) -> list[dict]:
    headers = {"x-api-key": k} if (k := os.environ.get("SEMANTIC_SCHOLAR_API_KEY")) else None
    r = _get(client, S2_URL, {"query": query, "limit": min(n, 20),
                              "fields": "title,abstract,url,year,publicationDate"}, headers)
    return parse_semantic_scholar(r.json())


def fetch_github(query: str, n: int, client: httpx.Client) -> list[dict]:
    headers = {"Accept": "application/vnd.github+json"}
    r = _get(client, GITHUB_URL, {"q": query, "sort": "stars", "per_page": min(n, 20)}, headers)
    return parse_github(r.json())


PROVIDERS: dict[str, Callable[[str, int, httpx.Client], list[dict]]] = {
    "arxiv": fetch_arxiv, "openalex": fetch_openalex, "crossref": fetch_crossref,
    "semantic_scholar": fetch_semantic_scholar, "github": fetch_github,
}
MIN_INTERVAL = {"arxiv": 3.0, "semantic_scholar": 1.5}


class MultiSourceSearch:
    """Queries several providers, records every call and health, and falls back when a provider fails."""

    def __init__(self, sf: sessionmaker[Session], providers: list[str], *, timeout: float = 20.0,
                 fetchers: dict | None = None, clock=lambda: datetime.now(UTC), sleep=time.sleep,
                 cooldown_seconds: int = 1800):
        Base.metadata.create_all(sf.kw["bind"])
        self.sf, self.providers, self.timeout = sf, providers, timeout
        self.fetchers = fetchers or PROVIDERS
        self.clock, self.sleep, self.cooldown = clock, sleep, cooldown_seconds
        self._last_call: dict[str, float] = {}

    def _health(self, s: Session, p: str) -> ConnectorHealthRow:
        row = s.get(ConnectorHealthRow, p)
        if row is None:
            row = ConnectorHealthRow(provider=p, calls=0, failures=0, consecutive_failures=0)
            s.add(row)
        return row

    def available(self, p: str) -> bool:
        with self.sf() as s:
            row = s.get(ConnectorHealthRow, p)
        if row is None or row.cooldown_until is None:
            return True
        cu = row.cooldown_until if row.cooldown_until.tzinfo else row.cooldown_until.replace(tzinfo=UTC)
        return cu <= self.clock()

    def call(self, provider: str, query: str, n: int) -> list[dict]:
        if provider not in self.fetchers:
            raise SourceError(f"unknown provider {provider}")
        wait = MIN_INTERVAL.get(provider, 0) - (time.monotonic() - self._last_call.get(provider, -1e9))
        if wait > 0:
            self.sleep(wait)
        t0 = time.monotonic()
        status, err, items, code = "ok", None, [], None
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
                items = self.fetchers[provider](query, n, client)
        except SourceError as exc:
            status, err = "error", str(exc)[:500]
            m = re.match(r"HTTP (\d+)", err)
            code = int(m.group(1)) if m else None
        finally:
            self._last_call[provider] = time.monotonic()
        now = self.clock()
        retrieved = now.isoformat()
        for it in items:
            it.update(provider=provider, query=query, retrieved_at=retrieved)
        with self.sf.begin() as s:
            s.add(SourceCallRow(ts=now, provider=provider, query=query[:300], status=status, http_status=code,
                                request_url=f"{provider}:{query}"[:1000], n_items=len(items),
                                latency_ms=int((time.monotonic() - t0) * 1000), error=err))
            h = self._health(s, provider)
            h.calls = (h.calls or 0) + 1
            if status == "ok":
                h.status, h.consecutive_failures, h.last_ok_at = "OK", 0, now
            else:
                h.failures = (h.failures or 0) + 1
                h.consecutive_failures = (h.consecutive_failures or 0) + 1
                h.last_error_at, h.last_error = now, err
                h.status = "DOWN" if h.consecutive_failures >= 3 else "DEGRADED"
                h.cooldown_until = now + timedelta(seconds=self.cooldown * min(h.consecutive_failures, 8))
        if status != "ok":
            raise SourceError(f"{provider}: {err}")
        return items

    def search(self, query: str, n: int = 5, min_items: int = 3, max_providers: int = 3,
               rotate: int = 0) -> tuple[list[dict], list[str]]:
        """Try providers in order (rotated by `rotate`, skipping those on cool-down) until `min_items` unique items
        or `max_providers` successful calls. Returns (items, errors)."""
        items: dict[str, dict] = {}
        errors: list[str] = []
        used = 0
        k = rotate % len(self.providers) if self.providers else 0
        for p in self.providers[k:] + self.providers[:k]:
            if used >= max_providers or len(items) >= min_items:
                break
            if not self.available(p):
                with self.sf.begin() as s:
                    s.add(SourceCallRow(ts=self.clock(), provider=p, query=query[:300], request_url=p,
                                        status="skipped_cooldown", n_items=0, latency_ms=0))
                errors.append(f"{p}: on cool-down after failures")
                continue
            try:
                for it in self.call(p, query, n):
                    items.setdefault(it["url"], it)
                used += 1
            except SourceError as exc:
                errors.append(str(exc))
        return list(items.values()), errors

    def health_check(self, query: str = "cryptocurrency momentum") -> dict:
        """Call every provider once (connector health check task)."""
        out = {}
        for p in self.providers:
            try:
                out[p] = {"ok": True, "items": len(self.call(p, query, 1))}
            except SourceError as exc:
                out[p] = {"ok": False, "error": str(exc)[:300]}
        return out
