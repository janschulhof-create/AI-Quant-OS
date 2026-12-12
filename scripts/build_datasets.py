"""Download, verify and build processed datasets for the default research universe."""
import json
import sys

from aiq.config import Settings
from aiq.market_data.store import build_dataset

symbols = sys.argv[1].split(",") if len(sys.argv) > 1 else ["BTCUSDT", "ETHUSDT"]
timeframes = sys.argv[2].split(",") if len(sys.argv) > 2 else ["1d", "4h", "1h"]
s = Settings()
for sym in symbols:
    for tf in timeframes:
        m = build_dataset(s.data_dir, sym, tf)
        q = m["quality"]
        print(json.dumps({k: m[k] for k in ("symbol", "timeframe", "dataset_id")} |
                         {k: q[k] for k in ("rows", "start", "end", "missing_bars", "gap_count", "fatal")}), flush=True)
