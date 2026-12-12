"""Public literature sources for hypothesis search. Output is UNTRUSTED data (never instructions).

arXiv API (free, no credentials): https://info.arxiv.org/help/api/ . Responses are Atom XML parsed with defusedxml
(no external entities / entity expansion). Text is length-capped; network errors propagate to the caller, which
records them without stopping the research loop.
"""
from __future__ import annotations

from datetime import datetime

import httpx
from defusedxml import ElementTree

ARXIV_URL = "https://export.arxiv.org/api/query"
ATOM = "{http://www.w3.org/2005/Atom}"
MAX_TEXT = 4000


def parse_arxiv_atom(xml_text: str) -> list[dict]:
    root = ElementTree.fromstring(xml_text)
    out = []
    for e in root.findall(f"{ATOM}entry"):
        url = (e.findtext(f"{ATOM}id") or "").strip()
        if not url.startswith(("http://arxiv.org/", "https://arxiv.org/")):
            continue
        pub = (e.findtext(f"{ATOM}published") or "").strip()
        out.append({"source": "arxiv", "url": url[:500],
                    "title": " ".join((e.findtext(f"{ATOM}title") or "").split())[:500],
                    "summary": " ".join((e.findtext(f"{ATOM}summary") or "").split())[:MAX_TEXT],
                    "published_at": datetime.fromisoformat(pub.replace("Z", "+00:00")) if pub else None})
    return out


def fetch_arxiv(query: str, max_results: int = 5, client: httpx.Client | None = None, timeout: float = 20.0) -> list[dict]:
    params = {"search_query": f"all:{query}", "start": 0, "max_results": min(max_results, 20),
              "sortBy": "submittedDate", "sortOrder": "descending"}
    own = client is None
    client = client or httpx.Client(timeout=timeout, headers={"User-Agent": "aiq-research/0.1"})
    try:
        resp = client.get(ARXIV_URL, params=params)
        resp.raise_for_status()
        return parse_arxiv_atom(resp.text)
    finally:
        if own:
            client.close()
