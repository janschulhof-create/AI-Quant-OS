"""Parsers and fetchers for the Market Intelligence source register (config/intelligence/sources.yaml).

Every fetcher returns plain dicts (title, url, summary, published_at, event_at, values); everything is UNTRUSTED
text: HTML is stripped, length is capped, XML is parsed with defusedxml, responses are streamed and abandoned as soon
as they exceed the byte cap, redirects are refused, and only https URLs to public hosts are requested (literal
private / loopback / link-local / reserved addresses, localhost and internal names are refused, and a host whose
DNS answer contains such an address is refused). No credentials are used or accepted.
"""
from __future__ import annotations

import email.utils
import ipaddress
import re
import socket
from datetime import UTC, datetime, timedelta

import httpx
from defusedxml import DefusedXmlException, ElementTree

from ..research.sources import SourceError, _clean_text

UA = "aiq-market-intelligence/0.1 (research platform; no credentials)"
ATOM = "{http://www.w3.org/2005/Atom}"


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        d = email.utils.parsedate_to_datetime(s)           # RFC 822 (RSS)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            m = re.fullmatch(r"(\d{8})T(\d{6})Z?", s)     # GDELT / iCal basic format
            if not m:
                m2 = re.fullmatch(r"(\d{8})", s)
                if not m2:
                    return None
                return datetime.strptime(m2.group(1), "%Y%m%d").replace(tzinfo=UTC)
            return datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _http_url(u: str) -> str:
    u = (u or "").strip()
    return u[:500] if u.startswith(("https://", "http://")) else ""


def parse_rss(text: str) -> list[dict]:
    root = ElementTree.fromstring(text)
    out = []
    for it in root.iter("item"):                                    # RSS 2.0
        out.append({"title": _clean_text(it.findtext("title"), 500), "url": _http_url(it.findtext("link") or ""),
                    "summary": _clean_text(it.findtext("description"), 1500),
                    "published_at": _dt(it.findtext("pubDate") or it.findtext("{http://purl.org/dc/elements/1.1/}date"))})
    for e in root.iter(f"{ATOM}entry"):                             # Atom
        link = next((x.get("href") for x in e.findall(f"{ATOM}link") if x.get("rel", "alternate") == "alternate"), "")
        out.append({"title": _clean_text(e.findtext(f"{ATOM}title"), 500), "url": _http_url(link or ""),
                    "summary": _clean_text(e.findtext(f"{ATOM}summary") or e.findtext(f"{ATOM}content"), 1500),
                    "published_at": _dt(e.findtext(f"{ATOM}published") or e.findtext(f"{ATOM}updated"))})
    return [x for x in out if x["title"]]


def parse_gdelt(data: dict) -> list[dict]:
    return [{"title": _clean_text(a.get("title"), 500), "url": _http_url(a.get("url", "")),
             "summary": f"domain {a.get('domain', '')}; language {a.get('language', '')}",
             "published_at": _dt(a.get("seendate"))} for a in (data.get("articles") or []) if a.get("title")]


def parse_fear_greed(data: dict) -> list[dict]:
    out = []
    for d in data.get("data") or []:
        try:
            ts = datetime.fromtimestamp(int(d["timestamp"]), UTC)
            v = int(d["value"])
        except (KeyError, TypeError, ValueError):
            continue
        cls = _clean_text(d.get("value_classification"), 40)
        out.append({"title": f"Crypto Fear & Greed Index {v} ({cls})", "url": "https://alternative.me/crypto/fear-and-greed-index/",
                    "summary": f"Composite sentiment index value {v}/100, classification {cls}, for {ts.date()}.",
                    "published_at": ts, "values": {"fear_greed": v, "classification": cls}})
    return out


def parse_statuspage(data: dict) -> list[dict]:
    out = []
    for inc in data.get("incidents") or []:
        comps = ", ".join(_clean_text(c.get("name"), 60) for c in (inc.get("components") or [])[:8])
        upd = (inc.get("incident_updates") or [{}])[0]
        out.append({"title": _clean_text(inc.get("name"), 500), "url": _http_url(inc.get("shortlink") or ""),
                    "summary": _clean_text(f"status {inc.get('status')}; impact {inc.get('impact')}; components {comps}; "
                                           f"latest update: {upd.get('body', '')}", 1500),
                    "published_at": _dt(inc.get("created_at")),
                    "values": {"status": inc.get("status"), "impact": inc.get("impact"),
                               "resolved_at": inc.get("resolved_at")}})
    return [x for x in out if x["title"]]


def parse_ical(text: str, now: datetime, horizon_days: int = 45) -> list[dict]:
    """Upcoming scheduled releases (economic calendar). Only events from now to now + horizon are kept."""
    out, cur = [], None
    for raw in text.replace("\r\n ", "").splitlines():
        line = raw.strip()
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT" and cur is not None:
            start = _dt(cur.get("DTSTART"))
            if start and now <= start <= now + timedelta(days=horizon_days):
                title = _clean_text(cur.get("SUMMARY", "").replace("\\,", ","), 300)
                out.append({"title": f"Scheduled release: {title}", "url": _http_url(cur.get("URL", "")),
                            "summary": f"Scheduled for {start.isoformat()}", "published_at": None, "event_at": start,
                            "values": {"uid": _clean_text(cur.get("UID"), 120)}})
            cur = None
        elif cur is not None and ":" in line:
            k, v = line.split(":", 1)
            cur[k.split(";")[0]] = v
    return out


_INTERNAL_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home", ".corp", ".intranet")


def _non_public(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return not a.is_global or a.is_multicast


def check_public_url(url: str, resolve=socket.getaddrinfo) -> None:
    """Refuse anything but https to a public host (SSRF guard). When the name does not resolve locally (an egress
    proxy resolves it, as in the development container), the proxy's own policy applies; literal addresses and
    internal names are refused regardless. Residual risk: DNS rebinding between this check and the request."""
    u = httpx.URL(url)
    host = (u.host or "").lower().rstrip(".")
    if u.scheme != "https" or not host:
        raise SourceError("refused: only https URLs with a host are fetched")
    if u.userinfo:
        raise SourceError("refused: credentials in URL")
    if host == "localhost" or host.endswith(_INTERNAL_SUFFIXES) or "." not in host:
        raise SourceError("refused: internal host name")
    try:
        if _non_public(host):
            raise SourceError("refused: non-public address")
        return                                              # public literal address
    except ValueError:
        pass                                                # a name, not an address
    try:
        infos = resolve(host, u.port or 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return                                              # unresolvable here: the egress proxy decides
    if any(_non_public(i[4][0].split("%")[0]) for i in infos):
        raise SourceError("refused: host resolves to a non-public address")


def _read_capped(client: httpx.Client, url: str, params, max_bytes: int) -> httpx.Response:
    try:
        with client.stream("GET", url, params=params, headers={"User-Agent": UA, "Accept": "*/*"}) as r:
            if r.is_redirect:
                raise SourceError(f"refused: redirect (HTTP {r.status_code}) is not followed")
            if r.status_code != 200:
                raise SourceError(f"HTTP {r.status_code}")
            declared = r.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise SourceError(f"response larger than {max_bytes} bytes")
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > max_bytes:
                    raise SourceError(f"response larger than {max_bytes} bytes")
            keep = {k: v for k, v in r.headers.items() if k.lower() == "content-type"}  # body is already decoded
            return httpx.Response(200, content=bytes(buf), headers=keep, request=r.request)
    except httpx.HTTPError as exc:
        raise SourceError(f"network error: {type(exc).__name__}") from None


def fetch(source: dict, client: httpx.Client, now: datetime, max_bytes: int) -> list[dict]:
    params = None
    if source["kind"] == "gdelt":
        params = {"query": source["query"], "mode": "artlist", "format": "json", "maxrecords": "50",
                  "sort": "datedesc", "timespan": "24h"}
    elif source["kind"] == "fear_greed":
        params = {"limit": "2"}
    check_public_url(source["url"])
    r = _read_capped(client, source["url"], params, max_bytes)
    try:
        if source["kind"] == "rss":
            return parse_rss(r.text)
        if source["kind"] == "ical":
            return parse_ical(r.text, now)
        data = r.json()
        return {"gdelt": parse_gdelt, "fear_greed": parse_fear_greed, "statuspage": parse_statuspage}[source["kind"]](data)
    except (ValueError, KeyError, ElementTree.ParseError, DefusedXmlException) as exc:
        raise SourceError(f"unparseable response: {type(exc).__name__}") from None
