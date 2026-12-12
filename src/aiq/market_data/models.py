from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

TIMEFRAME_FREQ = {"1h": "1h", "4h": "4h", "1d": "1D"}
BARS_PER_YEAR = {"1h": 24 * 365, "4h": 6 * 365, "1d": 365}  # crypto trades 24/7

OHLCV_COLUMNS = ["open", "high", "low", "close", "volume", "quote_volume", "trades"]


@dataclass
class DataQualityReport:
    symbol: str
    timeframe: str
    rows: int
    start: pd.Timestamp | None
    end: pd.Timestamp | None
    duplicates: int = 0
    non_monotonic: int = 0
    missing_bars: int = 0
    gaps: list[tuple[str, str, int]] = field(default_factory=list)  # (from, to, missing bars)
    ohlc_violations: int = 0
    non_positive_prices: int = 0
    negative_volume: int = 0
    zero_volume_bars: int = 0
    misaligned_timestamps: int = 0

    @property
    def fatal(self) -> bool:
        """Fatal issues make the dataset unusable for research (fail closed)."""
        return bool(self.duplicates or self.non_monotonic or self.ohlc_violations
                    or self.non_positive_prices or self.negative_volume or self.misaligned_timestamps)

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol, "timeframe": self.timeframe, "rows": self.rows,
            "start": str(self.start), "end": str(self.end), "duplicates": self.duplicates,
            "non_monotonic": self.non_monotonic, "missing_bars": self.missing_bars,
            "gap_count": len(self.gaps), "largest_gaps": sorted(self.gaps, key=lambda g: -g[2])[:5],
            "ohlc_violations": self.ohlc_violations, "non_positive_prices": self.non_positive_prices,
            "negative_volume": self.negative_volume, "zero_volume_bars": self.zero_volume_bars,
            "misaligned_timestamps": self.misaligned_timestamps, "fatal": self.fatal,
        }
