import os
import time
from datetime import datetime, timedelta, timezone

import ccxt
import pandas as pd
import yaml

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "data", "raw")
os.makedirs(OUT, exist_ok=True)

# ---------- CONFIG ----------
with open(os.path.join(ROOT, "config.yaml"), "r", encoding="utf-8") as f:
    cfg = yaml.safe_load(f)

HISTORY_DAYS = int(cfg["history_days"])
TIMEFRAMES = cfg["timeframes"]
TOP_N = int(cfg["top_n_pairs"])
EXCHANGES = cfg["exchanges"].keys()

now = datetime.now(timezone.utc)
since = now - timedelta(days=HISTORY_DAYS)
since_ms = int(since.timestamp() * 1000)

print(f"START {since.isoformat()} -> {now.isoformat()}")
print("")

# ---------- MAIN ----------
for ex_name in EXCHANGES:
    ex = getattr(ccxt, ex_name)({
        "enableRateLimit": True,
        "timeout": 30000,
    })

    print(f"=== {ex.id.upper()} ===")

    ex.load_markets()
    tickers = ex.fetch_tickers()

    symbols = [
        s for s, t in tickers.items()
        if s.endswith("/USDT") and isinstance(t.get("quoteVolume"), (int, float))
    ]

    symbols = sorted(
        symbols,
        key=lambda s: tickers[s]["quoteVolume"],
        reverse=True
    )[:TOP_N]

    print(f"Symbols: {len(symbols)}")
    print(f"Sample: {symbols[:5]}")
    print("")

    ex_dir = os.path.join(OUT, ex.id)
    os.makedirs(ex_dir, exist_ok=True)

    for sym in symbols:
        for tf in TIMEFRAMES:
            print(f"FETCH {ex.id} {sym} {tf}")

            try:
                rows = ex.fetch_ohlcv(sym, tf, since=since_ms, limit=1000)
            except Exception as e:
                print(f"ERROR {sym} {tf}: {e}")
                continue

            if not rows:
                print("NO DATA")
                continue

            df = pd.DataFrame(
                rows,
                columns=["ts", "open", "high", "low", "close", "volume"]
            )
            df["timestamp"] = pd.to_datetime(df["ts"], unit="ms", utc=True)

            base, quote = sym.split("/")
            path = os.path.join(ex_dir, f"{base}{quote}_{tf}.csv")
            df.to_csv(path, index=False)

            print(f"SAVED {len(df)} rows -> {path}")
            time.sleep(0.2)

    print(f"=== DONE {ex.id} ===\n")

print("ALL DONE")