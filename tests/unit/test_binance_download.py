"""Download robustness for the Binance public archive (software test; synthetic payloads, no network)."""
from __future__ import annotations

import hashlib
import threading

import httpx
import pytest

from aiq.market_data import binance_vision as bv

PREFIX = "data/spot/monthly/klines/BTCUSDT/1d/"
NAME = "BTCUSDT-1d-2024-01.zip"
BLOB = b"synthetic archive bytes"
DIGEST = hashlib.sha256(BLOB).hexdigest()


def _transport(calls: list[str], checksum_body: bytes = f"{DIGEST}  {NAME}\n".encode(), delay=None):
    listing = f"<ListBucketResult><Key>{PREFIX}{NAME}</Key><Key>{PREFIX}{NAME}.CHECKSUM</Key></ListBucketResult>"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if delay is not None:
            delay()
        if "prefix=" in url:
            return httpx.Response(200, text=listing)
        if url.endswith(".CHECKSUM"):
            return httpx.Response(200, content=checksum_body)
        if url.endswith(".zip"):
            return httpx.Response(200, content=BLOB)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@pytest.fixture
def mock_client(monkeypatch):
    state: dict = {"calls": [], "kwargs": {}}

    def factory():
        return httpx.Client(transport=_transport(state["calls"], **state["kwargs"]))

    monkeypatch.setattr(bv, "_client", factory)
    return state


def test_download_writes_archive_and_checksum(tmp_path, mock_client):
    entries = bv.download_archives("BTCUSDT", "1d", tmp_path)
    out = tmp_path / bv.SOURCE_ID / "BTCUSDT" / "1d"
    assert entries == [{"file": NAME, "sha256": DIGEST}]
    assert (out / NAME).read_bytes() == BLOB
    assert bv._parse_checksum((out / (NAME + ".CHECKSUM")).read_bytes()) == DIGEST
    assert not list(out.glob("*.tmp")), "no temporary files may remain"


def test_empty_cached_checksum_is_refetched(tmp_path, mock_client):
    """Regression: an empty CHECKSUM left by an interrupted or concurrent write raised IndexError."""
    out = tmp_path / bv.SOURCE_ID / "BTCUSDT" / "1d"
    out.mkdir(parents=True)
    (out / (NAME + ".CHECKSUM")).write_bytes(b"")
    entries = bv.download_archives("BTCUSDT", "1d", tmp_path)
    assert entries == [{"file": NAME, "sha256": DIGEST}]
    assert any(c.endswith(".CHECKSUM") for c in mock_client["calls"])
    assert bv._parse_checksum((out / (NAME + ".CHECKSUM")).read_bytes()) == DIGEST


def test_valid_cached_checksum_is_reused(tmp_path, mock_client):
    bv.download_archives("BTCUSDT", "1d", tmp_path)
    mock_client["calls"].clear()
    bv.download_archives("BTCUSDT", "1d", tmp_path)
    assert not any(c.endswith(".CHECKSUM") or c.endswith(".zip") for c in mock_client["calls"])


def test_invalid_remote_checksum_fails_closed(tmp_path, mock_client):
    mock_client["kwargs"] = {"checksum_body": b""}
    with pytest.raises(bv.DataIntegrityError, match="invalid CHECKSUM"):
        bv.download_archives("BTCUSDT", "1d", tmp_path)
    out = tmp_path / bv.SOURCE_ID / "BTCUSDT" / "1d"
    assert not (out / (NAME + ".CHECKSUM")).exists()
    assert not (out / NAME).exists()


def test_checksum_mismatch_does_not_store_archive(tmp_path, mock_client):
    mock_client["kwargs"] = {"checksum_body": f"{'0' * 64}  {NAME}".encode()}
    with pytest.raises(bv.DataIntegrityError, match="checksum mismatch"):
        bv.download_archives("BTCUSDT", "1d", tmp_path)
    assert not (tmp_path / bv.SOURCE_ID / "BTCUSDT" / "1d" / NAME).exists()


def test_parse_checksum_rejects_malformed():
    assert bv._parse_checksum(b"") is None
    assert bv._parse_checksum(b"   \n") is None
    assert bv._parse_checksum(b"nothex  file.zip") is None
    assert bv._parse_checksum(f"{DIGEST.upper()}  x".encode()) == DIGEST


def test_concurrent_downloads_are_serialised(tmp_path, monkeypatch):
    """Two concurrent runs (manual data-build vs scheduled data_refresh) both succeed."""
    calls: list[str] = []
    active = {"n": 0, "max": 0}
    lock = threading.Lock()

    def slow():
        with lock:
            active["n"] += 1
            active["max"] = max(active["max"], active["n"])
        threading.Event().wait(0.02)
        with lock:
            active["n"] -= 1

    monkeypatch.setattr(bv, "_client", lambda: httpx.Client(transport=_transport(calls, delay=slow)))
    errors: list[BaseException] = []

    def run():
        try:
            assert bv.download_archives("BTCUSDT", "1d", tmp_path) == [{"file": NAME, "sha256": DIGEST}]
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    # the archive/CHECKSUM are fetched once; later runs reuse the verified files
    assert sum(c.endswith(".zip") for c in calls) == 1
    assert sum(c.endswith(".CHECKSUM") for c in calls) == 1
