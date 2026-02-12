import asyncio
import time
import csv
import os
import traceback
from typing import Dict, List, Tuple, Optional

import ccxt.async_support as ccxt

# ============================================================
# MASTER AUTO BOT (PAPER) – TRI + XEX – AUTO TOKEN DISCOVERY
# DETECTION MODE: cílem je generovat signály a data (ne LIVE)
# ============================================================

# -------------------------
# GLOBAL PARAMS (NEEDITUJ)
# -------------------------
QUOTE = "USDT"
BRIDGE = "BTC"

# Kolik instrumentů maximálně sledovat (chrání API)
MAX_XEX_SYMBOLS = 40          # průnik TOKEN/USDT na obou burzách
MAX_TRI_TOKENS_PER_EX = 60    # tokeny pro TRI na jedné burze

# DETECTION THRESHOLDS (sběr dat)
MIN_XEX_SPREAD = 0.0010       # 0.10% cross-exchange – detekce
MIN_TRI_EDGE = 0.0003         # 0.03% triangular – detekce

# PAPER SIZING
XEX_TRADE_USDT = 200
TRI_TRADE_USDT = 150

# Poplatky + rezerva (detection, ne LIVE)
FEE_TAKER = 0.0008            # 0.08%
SLIP_BUFFER = 0.0002          # 0.02%

# Loop timing
SLEEP_S = 2
HEARTBEAT_S = 30
REFRESH_MARKETS_EVERY_S = 60 * 30  # 30 min

# Cooldowny – v detection vypnuto
XEX_COOLDOWN_S = 0
TRI_COOLDOWN_S = 0

LOG_FILE = "arb_master_log.csv"

BLACKLIST_BASE = {
    "USDT", "USDC", "DAI", "TUSD", "BUSD", "FDUSD",
    "EUR", "EURT",
    "BTC",
}

EXCHANGES = {
    "binance": ccxt.binance,
    "mexc": ccxt.mexc,
}

# -------------------------
# PAPER BALANCES
# -------------------------
def make_balances() -> Dict[str, Dict[str, float]]:
    b = {}
    for ex in EXCHANGES.keys():
        b[ex] = {
            QUOTE: 1000.0,
            BRIDGE: 0.02,
        }
    return b

balances = make_balances()

# -------------------------
# LOGGING
# -------------------------
def ensure_log():
    if os.path.exists(LOG_FILE):
        return
    with open(LOG_FILE, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "ts",
            "module",
            "exchange",
            "exchange2",
            "symbol_or_token",
            "path",
            "edge_pct",
            "pnl_usdt",
            "buy_price",
            "sell_price",
            "binance_usdt",
            "mexc_usdt"
        ])

def log_row(row: List):
    ensure_log()
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(row)

def now_ts() -> int:
    return int(time.time())

def pct(x: float) -> float:
    return x * 100.0

# -------------------------
# COOLDOWN + LOCK
# -------------------------
class Cooldowns:
    def _init_(self):
        self.t: Dict[Tuple[str, str], float] = {}
    def ok(self, k1: str, k2: str, cooldown_s: int) -> bool:
        if cooldown_s <= 0:
            return True
        last = self.t.get((k1, k2), 0.0)
        return (time.time() - last) >= cooldown_s
    def set(self, k1: str, k2: str):
        self.t[(k1, k2)] = time.time()

cool = Cooldowns()
trade_lock = asyncio.Lock()

# -------------------------
# TOKEN DISCOVERY
# -------------------------
def is_spot_usdt_market(m) -> bool:
    if m.get("spot") is False:
        return False
    if m.get("active") is False:
        return False
    if m.get("quote") != QUOTE:
        return False
    base = m.get("base")
    if not base:
        return False
    if base in BLACKLIST_BASE:
        return False
    return True

async def discover_xex_symbols(ex_a, ex_b) -> List[str]:
    a = [m["symbol"] for m in ex_a.markets.values() if is_spot_usdt_market(m)]
    b = [m["symbol"] for m in ex_b.markets.values() if is_spot_usdt_market(m)]
    common = sorted(set(a).intersection(set(b)))
    return common[:MAX_XEX_SYMBOLS]

async def discover_tri_tokens(ex) -> List[str]:
    if f"{BRIDGE}/{QUOTE}" not in ex.markets:
        return []
    tokens = []
    for m in ex.markets.values():
        if not is_spot_usdt_market(m):
            continue
        token = m.get("base")
        if not token or token in BLACKLIST_BASE:
            continue
        if f"{token}/{BRIDGE}" in ex.markets:
            tokens.append(token)
    tokens = sorted(set(tokens))
    return tokens[:MAX_TRI_TOKENS_PER_EX]

# -------------------------
# PAPER EXECUTION
# -------------------------
def paper_xex_trade(symbol: str, buy_ex: str, sell_ex: str, buy_p: float, sell_p: float) -> Optional[float]:
    base = symbol.split("/")[0]
    amount = XEX_TRADE_USDT / buy_p

    cost = amount * buy_p * (1 + FEE_TAKER) * (1 + SLIP_BUFFER)
    revenue = amount * sell_p * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    pnl = revenue - cost

    if balances[buy_ex][QUOTE] < cost:
        return None
    if balances[sell_ex].get(base, 0.0) < amount:
        return None

    balances[buy_ex][QUOTE] -= cost
    balances[buy_ex][base] = balances[buy_ex].get(base, 0.0) + amount

    balances[sell_ex][base] = balances[sell_ex].get(base, 0.0) - amount
    balances[sell_ex][QUOTE] += revenue
    return pnl

def paper_tri_cycle_a(ex_name: str, token: str,
                     ask_token_usdt: float,
                     bid_token_btc: float,
                     bid_btc_usdt: float) -> Optional[float]:
    usdt = TRI_TRADE_USDT
    if balances[ex_name][QUOTE] < usdt:
        return None

    token_amt = (usdt / ask_token_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    btc_amt = (token_amt * bid_token_btc) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    usdt_end = (btc_amt * bid_btc_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)

    pnl = usdt_end - usdt
    balances[ex_name][QUOTE] -= usdt
    balances[ex_name][QUOTE] += usdt_end
    return pnl

def paper_tri_cycle_b(ex_name: str, token: str,
                      ask_btc_usdt: float,
                      ask_token_btc: float,
                      bid_token_usdt: float) -> Optional[float]:
    usdt = TRI_TRADE_USDT
    if balances[ex_name][QUOTE] < usdt:
        return None

    btc_amt = (usdt / ask_btc_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    token_amt = (btc_amt / ask_token_btc) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    usdt_end = (token_amt * bid_token_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)

    pnl = usdt_end - usdt
    balances[ex_name][QUOTE] -= usdt
    balances[ex_name][QUOTE] += usdt_end
    return pnl

# -------------------------
# SCANNERS
# -------------------------
async def scan_xex(ex_a, ex_b, name_a: str, name_b: str, xex_symbols: List[str]):
    for symbol in xex_symbols:
        if not cool.ok("XEX", symbol, XEX_COOLDOWN_S):
            continue
        try:
            ta, tb = await asyncio.gather(
                ex_a.fetch_ticker(symbol),
                ex_b.fetch_ticker(symbol),
            )
            a_bid, a_ask = ta.get("bid"), ta.get("ask")
            b_bid, b_ask = tb.get("bid"), tb.get("ask")
            if not a_bid or not a_ask or not b_bid or not b_ask:
                continue

            spread1 = (b_bid - a_ask) / a_ask
            spread2 = (a_bid - b_ask) / b_ask

            if spread1 > MIN_XEX_SPREAD:
                async with trade_lock:
                    pnl = paper_xex_trade(symbol, name_a, name_b, a_ask, b_bid)
                if pnl is not None:
                    cool.set("XEX", symbol)
                    log_row([now_ts(), "XEX", name_a, name_b, symbol, f"{name_a}->{name_b}",
                             round(pct(spread1), 4), round(pnl, 4),
                             round(a_ask, 8), round(b_bid, 8),
                             round(balances["binance"][QUOTE], 2), round(balances["mexc"][QUOTE], 2)])
                    print(f"[XEX] {symbol} {name_a}->{name_b} spread={pct(spread1):.3f}% pnl={pnl:.3f}", flush=True)

            elif spread2 > MIN_XEX_SPREAD:
                async with trade_lock:
                    pnl = paper_xex_trade(symbol, name_b, name_a, b_ask, a_bid)
                if pnl is not None:
                    cool.set("XEX", symbol)
                    log_row([now_ts(), "XEX", name_b, name_a, symbol, f"{name_b}->{name_a}",
                             round(pct(spread2), 4), round(pnl, 4),
                             round(b_ask, 8), round(a_bid, 8),
                             round(balances["binance"][QUOTE], 2), round(balances["mexc"][QUOTE], 2)])
                    print(f"[XEX] {symbol} {name_b}->{name_a} spread={pct(spread2):.3f}% pnl={pnl:.3f}", flush=True)

        except Exception:
            continue

async def scan_tri(ex, ex_name: str, tri_tokens: List[str]):
    btc_usdt = f"{BRIDGE}/{QUOTE}"
    for token in tri_tokens:
        if token in BLACKLIST_BASE:
            continue
        if not cool.ok(f"TRI:{ex_name}", token, TRI_COOLDOWN_S):
            continue

        p1 = f"{token}/{QUOTE}"
        p2 = f"{token}/{BRIDGE}"

        try:
            t1, t2, t3 = await asyncio.gather(
                ex.fetch_ticker(p1),
                ex.fetch_ticker(p2),
                ex.fetch_ticker(btc_usdt),
            )

            ask_token_usdt = t1.get("ask")
            bid_token_usdt = t1.get("bid")
            bid_token_btc = t2.get("bid")
            ask_token_btc = t2.get("ask")
            bid_btc_usdt = t3.get("bid")
            ask_btc_usdt = t3.get("ask")

            if ask_token_usdt and bid_token_btc and bid_btc_usdt:
                usdt_start = 1.0
                token_amt = (usdt_start / ask_token_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                btc_amt = (token_amt * bid_token_btc) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                usdt_end = (btc_amt * bid_btc_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                edge = usdt_end - usdt_start

                if edge > (MIN_TRI_EDGE * 0.5):
                    async with trade_lock:
                        pnl = paper_tri_cycle_a(ex_name, token, ask_token_usdt, bid_token_btc, bid_btc_usdt)
                    if pnl is not None:
                        cool.set(f"TRI:{ex_name}", token)
                        log_row([now_ts(), "TRI", ex_name, "", token, f"{QUOTE}->{token}->{BRIDGE}->{QUOTE}",
                                 round(pct(edge), 4), round(pnl, 4),
                                 round(ask_token_usdt, 8), round(bid_btc_usdt, 8),
                                 round(balances["binance"][QUOTE], 2), round(balances["mexc"][QUOTE], 2)])
                        print(f"[TRI] {ex_name} {token} edge={pct(edge):.3f}% pnl={pnl:.3f}", flush=True)

            if ask_btc_usdt and ask_token_btc and bid_token_usdt:
                usdt_start = 1.0
                btc_amt = (usdt_start / ask_btc_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                token_amt = (btc_amt / ask_token_btc) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                usdt_end = (token_amt * bid_token_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                edge = usdt_end - usdt_start

                if edge > (MIN_TRI_EDGE * 0.5):
                    async with trade_lock:
                        pnl = paper_tri_cycle_b(ex_name, token, ask_btc_usdt, ask_token_btc, bid_token_usdt)
                    if pnl is not None:
                        cool.set(f"TRI:{ex_name}", token)
                        log_row([now_ts(), "TRI", ex_name, "", token, f"{QUOTE}->{BRIDGE}->{token}->{QUOTE}",
                                 round(pct(edge), 4), round(pnl, 4),
                                 round(ask_btc_usdt, 8), round(bid_token_usdt, 8),
                                 round(balances["binance"][QUOTE], 2), round(balances["mexc"][QUOTE], 2)])
                        print(f"[TRI] {ex_name} {token} edge={pct(edge):.3f}% pnl={pnl:.3f}", flush=True)

        except Exception:
            continue

# -------------------------
# MAIN
# -------------------------
async def main():
    ensure_log()
    print("ARB MASTER AUTO (PAPER) STARTED: TRI + XEX | AUTO TOKEN DISCOVERY | DETECTION MODE", flush=True)
    print(f"Log file: {LOG_FILE}", flush=True)

    ex_objs = {}
    for name, klass in EXCHANGES.items():
        ex = klass({"enableRateLimit": True})
        ex_objs[name] = ex
        await ex.load_markets()

    binance = ex_objs["binance"]
    mexc = ex_objs["mexc"]

    last_refresh = 0.0
    last_hb = 0.0

    xex_symbols: List[str] = []
    tri_tokens: Dict[str, List[str]] = {"binance": [], "mexc": []}

    while True:
        try:
            if (time.time() - last_refresh > REFRESH_MARKETS_EVERY_S) or (not xex_symbols):
                await asyncio.gather(binance.load_markets(), mexc.load_markets())

                xex_symbols = await discover_xex_symbols(binance, mexc)
                tri_tokens["binance"] = await discover_tri_tokens(binance)
                tri_tokens["mexc"] = await discover_tri_tokens(mexc)

                for sym in xex_symbols:
                    base = sym.split("/")[0]
                    for exn in ["binance", "mexc"]:
                        if base not in balances[exn]:
                            balances[exn][base] = 0.0

                last_refresh = time.time()
                print(f"\n[REFRESH] XEX symbols={len(xex_symbols)} | TRI binance={len(tri_tokens['binance'])} | TRI mexc={len(tri_tokens['mexc'])}", flush=True)

            if time.time() - last_hb > HEARTBEAT_S:
                last_hb = time.time()
                print(f"[HB] running | XEX={len(xex_symbols)} | TRI binance={len(tri_tokens['binance'])} | TRI mexc={len(tri_tokens['mexc'])} | bal binance USDT={balances['binance'][QUOTE]:.2f} | bal mexc USDT={balances['mexc'][QUOTE]:.2f}", flush=True)

            await asyncio.gather(
                scan_tri(binance, "binance", tri_tokens["binance"]),
                scan_tri(mexc, "mexc", tri_tokens["mexc"]),
                scan_xex(binance, mexc, "binance", "mexc", xex_symbols),
            )

        except Exception as e:
            print("MAIN ERROR:", repr(e), flush=True)
            traceback.print_exc()

        await asyncio.sleep(SLEEP_S)

if __name__ == "__main__":
    asyncio.run(main())