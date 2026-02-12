import asyncio
import time
import ccxt.async_support as ccxt

QUOTE = "USDT"
BRIDGE = "BTC"

# ===== CONFIG =====
EXCHANGE_IDS = ["binance", "mexc"]  # přidej další dle potřeby
MAX_XEX_SYMBOLS = 40
MAX_TRI_TOKENS_PER_EX = 60

SLEEP_S = 2
REPORT_EVERY_S = 60

XEX_CSV = "arb_log.csv"

BLACKLIST_BASE = {
    "USDT", "USDC", "DAI", "TUSD", "BUSD", "FDUSD", "EUR", "EURT", "BTC"
}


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


def csv_append(path: str, line: str):
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


async def discover_xex_symbols_all(exchanges):
    per_ex = []
    for ex in exchanges:
        syms = [m["symbol"] for m in ex.markets.values() if is_spot_usdt_market(m)]
        per_ex.append(set(syms))
    common = set.intersection(*per_ex) if per_ex else set()
    return sorted(common)[:MAX_XEX_SYMBOLS]


async def discover_tri_tokens(ex):
    if f"{BRIDGE}/{QUOTE}" not in ex.markets:
        return []
    tokens = []
    for m in ex.markets.values():
        if not is_spot_usdt_market(m):
            continue
        token = m.get("base")
        if f"{token}/{BRIDGE}" in ex.markets:
            tokens.append(token)
    return sorted(set(tokens))[:MAX_TRI_TOKENS_PER_EX]


async def top_tri_edges(ex, tokens, fee=0.0, slip=0.0, max_tokens=25):
    best = []
    btc_usdt = f"{BRIDGE}/{QUOTE}"
    for token in tokens[:max_tokens]:
        p1 = f"{token}/{QUOTE}"
        p2 = f"{token}/{BRIDGE}"
        if p1 not in ex.markets or p2 not in ex.markets:
            continue
        try:
            t1, t2, t3 = await asyncio.gather(
                ex.fetch_ticker(p1),
                ex.fetch_ticker(p2),
                ex.fetch_ticker(btc_usdt),
            )
            ask_token_usdt = t1.get("ask")
            bid_token_btc = t2.get("bid")
            bid_btc_usdt = t3.get("bid")
            if not ask_token_usdt or not bid_token_btc or not bid_btc_usdt:
                continue

            usdt = 1.0
            token_amt = (usdt / ask_token_usdt) * (1 - fee) * (1 - slip)
            btc_amt = (token_amt * bid_token_btc) * (1 - fee) * (1 - slip)
            usdt_end = (btc_amt * bid_btc_usdt) * (1 - fee) * (1 - slip)
            edge = usdt_end - usdt
            best.append((edge, token))
        except Exception:
            continue

    best.sort(key=lambda x: x[0], reverse=True)
    return best[:5]


def fmt_top(edges):
    if not edges:
        return "NONE"
    return " | ".join([f"{t}:{e*100:.4f}%" for e, t in edges])


def fmt_xex(rows):
    if not rows:
        return "NONE"
    return " | ".join([f"{sym} {buy}->{sell}:{s*100:.4f}%" for s, sym, buy, sell in rows])


async def fetch_all_tickers(exchanges, symbol: str):
    results = {}

    async def one(ex):
        try:
            t = await ex.fetch_ticker(symbol)
            bid, ask = t.get("bid"), t.get("ask")
            if bid and ask:
                results[ex.id] = (bid, ask)
        except Exception:
            pass

    await asyncio.gather(*[one(ex) for ex in exchanges])
    return results


async def scan_xex_all(exchanges, symbols, max_syms=25):
    best = []
    ts = int(time.time())

    for symbol in symbols[:max_syms]:
        quotes = await fetch_all_tickers(exchanges, symbol)
        ex_ids = list(quotes.keys())
        if len(ex_ids) < 2:
            continue

        for i in range(len(ex_ids)):
            for j in range(i + 1, len(ex_ids)):
                a = ex_ids[i]
                b = ex_ids[j]
                a_bid, a_ask = quotes[a]
                b_bid, b_ask = quotes[b]

                s_ab = (b_bid - a_ask) / a_ask
                best.append((s_ab, symbol, a, b))
                csv_append(XEX_CSV, f"{ts},{symbol},{a},{b},{s_ab*100:.4f}")

                s_ba = (a_bid - b_ask) / b_ask
                best.append((s_ba, symbol, b, a))
                csv_append(XEX_CSV, f"{ts},{symbol},{b},{a},{s_ba*100:.4f}")

    best.sort(key=lambda x: x[0], reverse=True)
    return best[:5]


async def main():
    exchanges = []
    try:
        for ex_id in EXCHANGE_IDS:
            ex_cls = getattr(ccxt, ex_id)
            exchanges.append(ex_cls({"enableRateLimit": True}))

        await asyncio.gather(*[ex.load_markets() for ex in exchanges])

        tri_tokens = {}
        for ex in exchanges:
            tri_tokens[ex.id] = await discover_tri_tokens(ex)

        xex_symbols = await discover_xex_symbols_all(exchanges)

        print("L1 PROBE STARTED (MEASUREMENT ONLY)", flush=True)
        print(f"EXCHANGES={','.join([ex.id for ex in exchanges])}", flush=True)
        print(f"XEX symbols={len(xex_symbols)}", flush=True)

        last_report = 0.0
        while True:
            try:
                if time.time() - last_report > REPORT_EVERY_S:
                    last_report = time.time()

                    for ex in exchanges:
                        top_tri = await top_tri_edges(ex, tri_tokens[ex.id])
                        print(f"[TOP TRI {ex.id.upper():<5}] ", fmt_top(top_tri), flush=True)

                    top_xex = await scan_xex_all(exchanges, xex_symbols)
                    print("[TOP XEX]     ", fmt_xex(top_xex), flush=True)

            except Exception as e:
                print("ERROR:", repr(e), flush=True)

            await asyncio.sleep(SLEEP_S)

    finally:
        await asyncio.gather(*[ex.close() for ex in exchanges], return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
