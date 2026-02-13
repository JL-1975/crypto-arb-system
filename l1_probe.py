import asyncio
import time
import csv
import os
import ccxt.async_support as ccxt

# ======================
# CONFIG
# ======================
QUOTE = "USDT"

# Multi-bridge pro INTRA (TRI): USDT -> TOKEN (ask) -> BRIDGE (bid) -> USDT (bid)
BRIDGES = ["BTC", "ETH", "USDC"]

# Burzy (CCXT ids) – nechávám přesně jak chceš
EXCHANGE_IDS = [
    "binance",
    "mexc",
    "okx",
    "bybit",
    "kucoin",
    "gateio",
    "bitget",
    "htx",   # dříve huobi
]

# XEX: průnik symbolů napříč všemi ALIVE burzami
MAX_COMMON_XEX_SYMBOLS = 40

# TRI: discovery tokenů na bridge
MAX_TRI_TOKENS_PER_EX = 60
TRI_MAX_TOKENS_FETCH = 25  # kolik tokenů reálně fetchovat na bridge v jednom cyklu (kvůli API)

# Loop
SLEEP_S = 2
REPORT_EVERY_S = 30

# Logging
WRITE_CSV = True
XEX_CSV = "l1_xex_log.csv"   # ts,symbol,buy_ex,sell_ex,spread_pct
TRI_CSV = "l1_tri_log.csv"   # ts,exchange,route,edge_pct

# Top-N ukládané do CSV za report cyklus
TOP_XEX_PER_CYCLE = 50
TOP_TRI_PER_EX_PER_CYCLE = 10  # per exchange per bridge

# Concurrency pro requesty (stabilita / rate-limit)
MAX_CONCURRENCY = 12

BLACKLIST_BASE = {"USDT", "USDC", "DAI", "TUSD", "BUSD", "FDUSD", "EUR", "EURT", "BTC"}


# ======================
# HELPERS
# ======================
def is_spot_usdt_market(m):
    if m.get("spot") is False:
        return False
    if m.get("active") is False:
        return False
    if m.get("quote") != QUOTE:
        return False
    base = m.get("base")
    if not base or base in BLACKLIST_BASE:
        return False
    return True


def ensure_csv_header(path, header):
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return
    with open(path, "a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(header)


def csv_append_rows(path, rows):
    if not rows:
        return
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerows(rows)


async def safe_load_markets(ex):
    try:
        await ex.load_markets()
        return True
    except Exception as e:
        print(f"[WARN] load_markets failed: {ex.id} -> {repr(e)}", flush=True)
        return False


async def discover_common_xex_symbols(exchanges):
    sets = []
    for ex in exchanges:
        syms = {m["symbol"] for m in ex.markets.values() if is_spot_usdt_market(m)}
        sets.append(syms)
    common = set.intersection(*sets) if sets else set()
    return sorted(common)[:MAX_COMMON_XEX_SYMBOLS]


async def discover_tri_tokens_multi(ex):
    """
    Vrací dict: bridge -> [token1, token2, ...]
    Token je zahrnut, pokud existuje token/USDT a token/bridge a bridge/USDT.
    """
    bridges_alive = [b for b in BRIDGES if f"{b}/{QUOTE}" in ex.markets]
    out = {b: [] for b in BRIDGES}

    if not bridges_alive:
        return out

    for m in ex.markets.values():
        if not is_spot_usdt_market(m):
            continue
        token = m.get("base")
        if not token:
            continue
        for b in bridges_alive:
            if f"{token}/{b}" in ex.markets:
                out[b].append(token)

    for b in out:
        out[b] = sorted(set(out[b]))[:MAX_TRI_TOKENS_PER_EX]
    return out


# ======================
# TRI (INTRA) – multi-bridge
# ======================
async def top_tri_edges_bridge(ex, tokens, bridge, fee=0.0, slip=0.0, max_tokens=TRI_MAX_TOKENS_FETCH):
    """
    USDT -> TOKEN (ask) -> BRIDGE (bid) -> USDT (bid)
    Vrací list (edge_pct, token), seřazeno sestupně.
    """
    best = []
    bridge_usdt = f"{bridge}/{QUOTE}"
    sem = asyncio.Semaphore(MAX_CONCURRENCY)

    async def one(token):
        p1 = f"{token}/{QUOTE}"
        p2 = f"{token}/{bridge}"
        if p1 not in ex.markets or p2 not in ex.markets or bridge_usdt not in ex.markets:
            return
        try:
            async with sem:
                t1, t2, t3 = await asyncio.gather(
                    ex.fetch_ticker(p1),
                    ex.fetch_ticker(p2),
                    ex.fetch_ticker(bridge_usdt),
                )
            ask_token_usdt = t1.get("ask")
            bid_token_bridge = t2.get("bid")
            bid_bridge_usdt = t3.get("bid")
            if not ask_token_usdt or not bid_token_bridge or not bid_bridge_usdt:
                return

            usdt = 1.0
            token_amt = (usdt / ask_token_usdt) * (1 - fee) * (1 - slip)
            bridge_amt = (token_amt * bid_token_bridge) * (1 - fee) * (1 - slip)
            usdt_end = (bridge_amt * bid_bridge_usdt) * (1 - fee) * (1 - slip)
            edge_pct = (usdt_end - usdt) * 100.0
            best.append((edge_pct, token))
        except Exception:
            return

    await asyncio.gather(*[one(t) for t in tokens[:max_tokens]])
    best.sort(key=lambda x: x[0], reverse=True)
    return best


# ======================
# XEX (INTER) – all exchanges, both directions
# ======================
async def fetch_ticker_pair(ex_a, ex_b, symbol, sem):
    try:
        async with sem:
            ta, tb = await asyncio.gather(
                ex_a.fetch_ticker(symbol),
                ex_b.fetch_ticker(symbol),
            )
        a_bid, a_ask = ta.get("bid"), ta.get("ask")
        b_bid, b_ask = tb.get("bid"), tb.get("ask")
        if not a_bid or not a_ask or not b_bid or not b_ask:
            return []

        # A -> B: buy A ask, sell B bid
        s_ab = (b_bid - a_ask) / a_ask * 100.0
        # B -> A: buy B ask, sell A bid
        s_ba = (a_bid - b_ask) / b_ask * 100.0

        return [
            (s_ab, symbol, ex_a.id, ex_b.id),
            (s_ba, symbol, ex_b.id, ex_a.id),
        ]
    except Exception:
        return []


async def scan_xex_all_pairs(exchanges, symbols):
    sem = asyncio.Semaphore(MAX_CONCURRENCY)
    out = []
    n = len(exchanges)

    tasks = []
    for i in range(n):
        for j in range(i + 1, n):
            ex_a = exchanges[i]
            ex_b = exchanges[j]
            for symbol in symbols:
                tasks.append(fetch_ticker_pair(ex_a, ex_b, symbol, sem))

    for coro in asyncio.as_completed(tasks):
        rows = await coro
        if rows:
            out.extend(rows)

    # out: (spread_pct, symbol, buy_ex, sell_ex)
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def fmt_xex_top(rows, topn=10):
    if not rows:
        return "NONE"
    return " | ".join([f"{sym} {buy}->{sell}:{s:.4f}%" for s, sym, buy, sell in rows[:topn]])


def fmt_tri_top(rows, topn=5):
    if not rows:
        return "NONE"
    return " | ".join([f"{t}:{e:.4f}%" for e, t in rows[:topn]])


# ======================
# MAIN
# ======================
async def main():
    # init exchanges
    ex_objs = []
    for ex_id in EXCHANGE_IDS:
        try:
            ex_cls = getattr(ccxt, ex_id)
            ex_objs.append(ex_cls({"enableRateLimit": True}))
        except Exception as e:
            print(f"[WARN] cannot init exchange {ex_id}: {repr(e)}", flush=True)

    # load markets
    ok = await asyncio.gather(*[safe_load_markets(ex) for ex in ex_objs])
    alive = [ex for ex, is_ok in zip(ex_objs, ok) if is_ok]

    print("L1 PROBE STARTED (MEASUREMENT ONLY)", flush=True)
    print("ALIVE:", [ex.id for ex in alive], flush=True)

    if len(alive) < 2:
        print("[FATAL] Need at least 2 ALIVE exchanges.", flush=True)
        await asyncio.gather(*[ex.close() for ex in alive], return_exceptions=True)
        return

    # discovery
    common_symbols = await discover_common_xex_symbols(alive)
    tri_tokens = {ex.id: await discover_tri_tokens_multi(ex) for ex in alive}

    print(f"COMMON XEX symbols={len(common_symbols)} (cap {MAX_COMMON_XEX_SYMBOLS})", flush=True)
    print("TRI tokens per ex/bridge:", {k: {b: len(v.get(b, [])) for b in BRIDGES} for k, v in tri_tokens.items()}, flush=True)

    if WRITE_CSV:
        ensure_csv_header(XEX_CSV, ["ts", "symbol", "buy_ex", "sell_ex", "spread_pct"])
        ensure_csv_header(TRI_CSV, ["ts", "exchange", "route", "edge_pct"])

    last_report = 0.0
    try:
        while True:
            if time.time() - last_report > REPORT_EVERY_S:
                last_report = time.time()
                ts = int(time.time())

                print("\n[REPORT]", time.strftime("%H:%M:%S"), flush=True)

                # TRI multi-bridge per exchange
                tri_log_rows = []
                for ex in alive:
                    for b in BRIDGES:
                        toks = tri_tokens[ex.id].get(b, [])
                        if not toks:
                            continue
                        rows = await top_tri_edges_bridge(ex, toks, bridge=b, fee=0.0, slip=0.0, max_tokens=TRI_MAX_TOKENS_FETCH)
                        top_rows = rows[:TOP_TRI_PER_EX_PER_CYCLE]
                        print(f"[TOP TRI {ex.id.upper()} via {b}] {fmt_tri_top(top_rows, topn=5)}", flush=True)

                        if WRITE_CSV and top_rows:
                            for edge_pct, token in top_rows:
                                route = f"{token}/USDT -> {token}/{b} -> {b}/USDT"
                                tri_log_rows.append([ts, ex.id, route, round(edge_pct, 4)])

                if WRITE_CSV and tri_log_rows:
                    csv_append_rows(TRI_CSV, tri_log_rows)

                # XEX all pairs + both directions
                xex_rows = await scan_xex_all_pairs(alive, common_symbols)
                top_xex = xex_rows[:TOP_XEX_PER_CYCLE]
                print(f"[TOP XEX ALL] {fmt_xex_top(top_xex, topn=10)}", flush=True)

                if WRITE_CSV and top_xex:
                    xex_log_rows = []
                    for s_pct, sym, buy_ex, sell_ex in top_xex:
                        xex_log_rows.append([ts, sym, buy_ex, sell_ex, round(s_pct, 4)])
                    csv_append_rows(XEX_CSV, xex_log_rows)

            await asyncio.sleep(SLEEP_S)

    except KeyboardInterrupt:
        print("\n[STOP] KeyboardInterrupt", flush=True)
    finally:
        await asyncio.gather(*[ex.close() for ex in alive], return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
