"""Prices for the market holding account: fund price from the issuer, exchange and repo rates from the Czech National Bank.

Public files, no key. Everything is untrusted input: fixed hosts, no redirects, size limits, defused XML, and every value is
checked before use. Only the NEWEST fund price is read; the older rows of the file (which cover the sealed holdout) are
skipped by their date, without reading their numbers.
"""
from __future__ import annotations

import io
import math
import re
import time
import zipfile
import zlib
from dataclasses import dataclass
from datetime import date, datetime

import httpx
from defusedxml import DefusedXmlException, ElementTree

NAV_URL = "https://www.ssga.com/library-content/products/fund-data/etfs/emea/navhist-emea-en-{}.xlsx"
CNB = "https://www.cnb.cz"
FX_URL = (CNB + "/en/financial-markets/foreign-exchange-market/central-bank-exchange-rate-fixing/"
          "central-bank-exchange-rate-fixing/daily.txt?date={:%d.%m.%Y}")
REPO_URL = CNB + "/cs/casto-kladene-dotazy/.galleries/vyvoj_repo_historie.txt"
MAX_BYTES = 5_000_000            # download
MAX_UNPACKED = 5_000_000         # one part of the workbook (about 1 MB in 2026)
MAX_SECONDS = 120                # one download in total
MAX_FX_GAP_DAYS = 7              # the bank publishes no rate on weekends and holidays
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


class FundDataError(RuntimeError):
    pass


@dataclass(frozen=True)
class Quote:
    day: date                    # of the fund price
    price: float                 # in the fund's currency
    fx: float                    # CZK for one unit of that currency
    fx_day: date


def _positive(text: str, what: str) -> float:
    try:
        v = float(text)
    except (TypeError, ValueError):
        raise FundDataError(f"{what}: not a number") from None
    if not math.isfinite(v) or v <= 0:
        raise FundDataError(f"{what}: must be above zero")
    return v


def parse_nav(blob: bytes, isin: str, currency: str) -> tuple[date, float]:
    """Newest (day, price) of the issuer's price history workbook."""
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            def part(name: str):
                if z.getinfo(name).compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise FundDataError(f"{name}: unexpected compression")
                with z.open(name) as fh:         # bounded read: the size stated in the file is not trusted
                    data = fh.read(MAX_UNPACKED + 1)
                if len(data) > MAX_UNPACKED:
                    raise FundDataError(f"{name} is too large")
                return ElementTree.fromstring(data)
            strings = ["".join(t.text or "" for t in si.iter(f"{_NS}t")) for si in part("xl/sharedStrings.xml")]
            sheet = part("xl/worksheets/sheet1.xml")
    except FundDataError:
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, KeyError, ElementTree.ParseError,
            DefusedXmlException) as exc:
        raise FundDataError(f"price file is not readable ({type(exc).__name__})") from None

    def cell(c) -> str:
        v = c.findtext(f"{_NS}v") or ""
        if c.get("t") != "s":
            return v
        try:
            return strings[int(v)]
        except (ValueError, IndexError):
            raise FundDataError("price file has a broken text reference") from None
    head: dict[str, str] = {}
    table, newest = False, None
    for row in sheet.iter(f"{_NS}row"):
        cells = {re.sub(r"\d", "", c.get("r", "")): c for c in row.iter(f"{_NS}c")}
        if "A" not in cells or "B" not in cells:
            continue
        a = cell(cells["A"]).strip()
        if not table:
            head[a.rstrip(":")] = cell(cells["B"]).strip()
            table = a == "Date"
            continue
        try:
            day = datetime.strptime(a, "%d-%b-%Y").date()
        except ValueError:
            continue
        if newest is None or day > newest[0]:
            newest = (day, cells["B"])
    if head.get("ISIN") != isin or head.get("NAV Currency") != currency or head.get("Date") != "NAV":
        raise FundDataError("price file is for another fund, another currency or has another layout")
    if newest is None:
        raise FundDataError("price file has no prices")
    return newest[0], _positive(cell(newest[1]), "fund price")


def parse_fx(text: str, currency: str) -> tuple[date, float]:
    """'29 Dec 2026 #248', a header line, then 'country|currency|amount|code|rate'."""
    lines = text.splitlines()
    try:
        day = datetime.strptime(lines[0].split("#")[0].strip(), "%d %b %Y").date()
    except (IndexError, ValueError):
        raise FundDataError("exchange rates: no date") from None
    for line in lines[2:]:
        c = line.strip().split("|")
        if len(c) == 5 and c[3] == currency:
            return day, _positive(c[4], "exchange rate") / _positive(c[2], "exchange rate amount")
    raise FundDataError(f"exchange rates: {currency} is missing")


def parse_repo(text: str) -> list[tuple[date, float]]:
    """'YYYYMMDD|4,00' per change of the two-week repo rate, in percent a year, oldest first."""
    out = []
    for line in text.lstrip("\ufeff").splitlines()[1:]:
        c = line.strip().split("|")
        if len(c) != 2:
            continue
        try:
            out.append((datetime.strptime(c[0], "%Y%m%d").date(), float(c[1].replace(",", "."))))
        except ValueError:
            raise FundDataError("repo rates: unreadable line") from None
    if not out or any(not -5 <= r <= 50 for _, r in out):
        raise FundDataError("repo rates: missing or implausible")
    return sorted(out)


class PublicFundPrices:
    def __init__(self, fund: dict, transport: httpx.BaseTransport | None = None, timeout: float = 30.0):
        if not re.fullmatch(r"[a-z0-9]{2,8}-[a-z]{2}", fund["nav_file"]):
            raise ValueError("fund.nav_file: unexpected name")
        self.fund, self.transport, self.timeout = fund, transport, timeout

    def _get(self, url: str) -> bytes:
        end = time.monotonic() + MAX_SECONDS
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=False, transport=self.transport) as client, \
                    client.stream("GET", url) as r:
                if r.status_code != 200:
                    raise FundDataError(f"{r.url.host}: HTTP {r.status_code}")
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise FundDataError(f"{r.url.host}: answer is too large")
                    if time.monotonic() > end:
                        raise FundDataError(f"{r.url.host}: answer takes too long")
                return body
        except httpx.HTTPError as exc:
            raise FundDataError(f"{httpx.URL(url).host}: {type(exc).__name__}") from None

    def latest(self) -> Quote:
        day, price = parse_nav(self._get(NAV_URL.format(self.fund["nav_file"])), self.fund["isin"], self.fund["currency"])
        fx_day, fx = parse_fx(self._get(FX_URL.format(day)).decode("utf-8", "replace"), self.fund["currency"])
        if not 0 <= (day - fx_day).days <= MAX_FX_GAP_DAYS:
            raise FundDataError(f"exchange rate of {fx_day} does not fit the fund price of {day}")
        return Quote(day, price, fx, fx_day)

    def repo_rates(self) -> list[tuple[date, float]]:
        return parse_repo(self._get(REPO_URL).decode("utf-8", "replace"))
