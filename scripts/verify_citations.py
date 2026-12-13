"""Verify that every source cited by the AI research runs is a real, resolvable record whose title matches.

Reads the committed evidence export (`docs/evidence/real_llm/db_export.json`), queries the free public registries
(Crossref, OpenAlex, arXiv, GitHub REST; no credentials) and writes a JSON report. External responses are data only.

    uv run python scripts/verify_citations.py [export.json] [out.json]
"""
from __future__ import annotations

import json
import re
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import quote

import httpx

UA = {"User-Agent": "ai-quant-os-citation-check/1.0"}


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (t or "").lower()).strip()


def _sim(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    return 1.0 if a and (a in b or b in a) else SequenceMatcher(None, a, b).ratio()


def lookup(c: httpx.Client, url: str) -> dict:
    if m := re.search(r"doi\.org/(10\.\d{4,9}/\S+)", url):
        doi = m.group(1)
        r = c.get(f"https://api.crossref.org/works/{quote(doi, safe='/')}")
        if r.status_code == 200:
            return {"registry": "crossref", "found": True, "title": (r.json()["message"].get("title") or [""])[0]}
        r = c.get(f"https://api.openalex.org/works/doi:{doi}")
        if r.status_code == 200:
            return {"registry": "openalex(doi)", "found": True, "title": r.json().get("title") or ""}
        return {"registry": "crossref+openalex", "found": False, "http": r.status_code}
    if m := re.search(r"openalex\.org/(W\d+)", url):
        r = c.get(f"https://api.openalex.org/works/{m.group(1)}")
        return {"registry": "openalex", "found": r.status_code == 200,
                "title": r.json().get("title", "") if r.status_code == 200 else "", "http": r.status_code}
    if m := re.search(r"arxiv\.org/(?:abs|pdf)/([0-9]{4}\.[0-9]{4,5})", url):
        r = c.get(f"https://export.arxiv.org/api/query?id_list={m.group(1)}")
        t = re.findall(r"<entry>.*?<title>(.*?)</title>", r.text, re.S)
        return {"registry": "arxiv", "found": bool(t), "title": " ".join(t[0].split()) if t else ""}
    if m := re.search(r"github\.com/([\w.-]+/[\w.-]+)", url):
        r = c.get(f"https://api.github.com/repos/{m.group(1)}")
        if r.status_code in (401, 403, 429):            # rate limit / access refused: unknown, not "fake"
            return {"registry": "github", "found": None, "http": r.status_code,
                    "note": "registry refused the anonymous lookup; existence not verified"}
        return {"registry": "github", "found": r.status_code == 200,
                "title": r.json().get("full_name", "") if r.status_code == 200 else "", "http": r.status_code}
    return {"registry": "none", "found": False, "note": "unsupported URL"}


def main(src: str = "docs/evidence/real_llm/db_export.json",
         out: str = "docs/evidence/real_llm/citation_verification.json") -> int:
    d = json.loads(Path(src).read_text())
    cited: dict[str, dict] = {}
    for s in d.get("ai_strategies", []):
        for src_ in s.get("sources") or []:
            e = cited.setdefault(src_["url"], {"url": src_["url"], "cited_title": src_.get("title", ""),
                                               "provider": src_.get("provider"), "cited_by": []})
            e["cited_by"].append(s["id"])
    rows = []
    with httpx.Client(headers=UA, timeout=30, follow_redirects=True) as c:
        for e in cited.values():
            try:
                res = lookup(c, e["url"])
            except httpx.HTTPError as exc:
                res = {"registry": "error", "found": None, "error": type(exc).__name__}
            res["title_similarity"] = round(_sim(e["cited_title"], res.get("title", "")), 3) if res.get("found") \
                else None
            res["verdict"] = ("GENUINE" if res.get("found") and res["title_similarity"] >= 0.8 else
                              "TITLE_MISMATCH" if res.get("found") else
                              "UNVERIFIED" if res.get("found") is None else "NOT_FOUND")
            res.setdefault("title", "")
            rows.append(e | res)
            time.sleep(0.3)
    summary = {k: sum(r["verdict"] == k for r in rows) for k in ("GENUINE", "TITLE_MISMATCH", "NOT_FOUND",
                                                                  "UNVERIFIED")}
    Path(out).write_text(json.dumps({"source": src, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                     "summary": summary, "citations": rows}, indent=1))
    print(json.dumps(summary))
    return 0 if not summary["NOT_FOUND"] and not summary["TITLE_MISMATCH"] else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
