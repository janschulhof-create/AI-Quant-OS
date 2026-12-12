# DATA_SOURCES

## Binance spot public data archive (active)
- Content: monthly kline archives (`data/spot/monthly/klines/<SYMBOL>/<TF>/`), fetched from the archive's S3 origin
  `s3-ap-northeast-1.amazonaws.com/data.binance.vision` (the `data.binance.vision` hostname is not reachable from the
  build environment; same content).
- Integrity: every zip is verified against Binance's published `.CHECKSUM` (SHA-256) before use. Raw zips are
  stored unmodified under `data/raw/`.
- Timestamp semantics: column 0 is the bar **open** time. Archives up to 2024 use milliseconds; 2025+ archives use
  **microseconds**. Both are normalised to UTC.
- Licensing/terms: public data published by Binance for download; use is subject to Binance's terms of use. It is
  used for research only, not redistributed. The owner must confirm that Binance is legally accessible in their
  jurisdiction before any trading connectivity (assumption A8).
- Limitations: one venue's prices; exchange outages create gaps; the latest month appears with a lag of a few days; no
  order-book or trade data in Phase 1.

## Dataset versions built 2026-12-12 (data through 2026-11-30)
| Symbol | TF | Rows | Missing bars (gaps) | Zero-volume bars | Quarantined off-grid bars | Dataset id |
|---|---|---|---|---|---|---|
| BTCUSDT | 1d | 3,393 | 0 (0) | 0 | 0 | 2e925ab2f7ec… |
| BTCUSDT | 4h | 20,340 | 17 (9) | 0 | 0 | cff815ba8bc4… |
| BTCUSDT | 1h | 81,258 | 170 (28) | 4 | 43 | 1c6cd4275ebe… |
| ETHUSDT | 1d | 3,393 | 0 (0) | 0 | 0 | f076828cdf07… |
| ETHUSDT | 4h | 20,340 | 17 (9) | 0 | 0 | ff688c705f0d… |
| ETHUSDT | 1h | 81,258 | 170 (28) | 6 | 43 | 6d6238e94975… |

Quarantine: 43 hourly bars after the 2018-02-08/09 Binance outage are stamped 28m14.789s off the hour. They are dropped
(not shifted or interpolated) and listed in each dataset's manifest, so that period counts as a gap.
Full quality reports: `data/processed/**/<tf>.manifest.json`.

## Candidate sources (not integrated)
CCXT for live/paper market data (Phase 4), exchange REST/WebSocket for real-time bars, funding rates (out of scope:
derivatives), news/sentiment sources with publication timestamps (Phase 2+, each needs licence review).
