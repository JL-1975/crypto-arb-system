import asyncio
import time
import csv
import os
from typing import Dict, List, Tuple, Optional

import ccxt.async_support as ccxt

# =========================
# CONFIG (TRŽNÍ / REALISTICKÉ)
# =========================

EXCHANGES = {
    "binance": ccxt.binance,
    "mexc": ccxt.mexc,
}

# Cross-exchange (XEX) – mezi burzami (jen USDT páry)
XEX_SYMBOLS = ["SOL/USDT", "XRP/USDT", "ETH/USDT"]
XEX_MIN_SPREAD = 0.0025       # 0.25% – konzervativní práh
XEX_TRADE_USDT = 200
XEX_COOLDOWN_S = 45

# Triangular (TRI) – vnitřní arbitráž na JEDNÉ burze přes BTC
TRI_TOKENS = ["SOL", "XRP", "ETH", "HIVE"]  # přidávej tokeny sem
TRI_QUOTE = "USDT"
TRI_BRIDGE = "BTC"
TRI_MIN_EDGE = 0.0015         # 0.15% čistý edge pro tri (konzervativní)
TRI_TRADE_USDT = 150
TRI_COOLDOWN_S = 30

# Poplatky (konzervativně)
FEE_TAKER = 0.0010            # 0.10%
SLIP_BUFFER = 0.0005          # 0.05% navíc jako rezerva

SLEEP_S = 2
LOG_FILE = "arb_master_log.csv"

# =========================
# PAPER BALANCES
# =========================
def make_balances() -> Dict[str, Dict[str, float]]:
    b = {}
    for ex in EXCHANGES.keys():
        b[ex] = {
            "USDT": 1000.0,
            "BTC": 0.02,   # malý seed BTC pro reverse tri cyklus
            # tokeny seed (aby šlo prodávat nohou, když to vyjde naopak)
            "SOL": 1.0,
            "XRP": 200.0,
            "ETH": 0.3,
            "HIVE": 500.0,
        }
    return b

balances = make_balances()

# =========================
# LOGGING
# =========================
def ensure_log():
    if os.path.exists(LOG_FILE):
        return
    with open(LOG_FILE, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "ts", "module",
            "exchange_a", "exchange_b",
            "symbol_or_token", "path",
            "buy_price", "sell_price",
            "edge_pct", "pnl_usdt",
            "bal_binance_usdt", "bal_mexc_usdt"
        ])

def log_row(row: List):
    ensure_log()
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(row)

# =========================
# UTIL
# =========================
def now_ts() -> int:
    return int(time.time())

def pct(x: float) -> float:
    return x * 100.0

class Cooldowns:
    def __init__(self):
        self.t: Dict[Tuple[str, str], float] = {}  # (key1, key2) -> last_ts
    def ok(self, k1: str, k2: str, cooldown_s: int) -> bool:
        last = self.t.get((k1, k2), 0.0)
        return (time.time() - last) >= cooldown_s
    def set(self, k1: str, k2: str):
        self.t[(k1, k2)] = time.time()

cool = Cooldowns()
trade_lock = asyncio.Lock()   # 1 trade v čase (zatím)

# =========================
# PAPER EXECUTION
# =========================
def paper_xex_trade(symbol: str, buy_ex: str, sell_ex: str, buy_p: float, sell_p: float) -> Optional[float]:
    """
    PAPER: koupím base za USDT na buy_ex, prodám base za USDT na sell_ex
    """
    base = symbol.split("/")[0]
    amount = XEX_TRADE_USDT / buy_p

    cost = amount * buy_p * (1 + FEE_TAKER) * (1 + SLIP_BUFFER)
    revenue = amount * sell_p * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    pnl = revenue - cost

    if balances[buy_ex]["USDT"] < cost:
        return None
    if balances[sell_ex].get(base, 0.0) < amount:
        return None

    balances[buy_ex]["USDT"] -= cost
    balances[buy_ex][base] += amount

    balances[sell_ex][base] -= amount
    balances[sell_ex]["USDT"] += revenue
    return pnl

def paper_tri_cycle_usdt_to_usdt(ex_name: str, token: str,
                                 p_token_usdt_ask: float,
                                 p_token_btc_bid: float,
                                 p_btc_usdt_bid: float) -> Optional[float]:
    """
    USDT -> TOKEN (buy ask) -> BTC (sell bid) -> USDT (sell bid)
    """
    usdt = TRI_TRADE_USDT
    if balances[ex_name]["USDT"] < usdt:
        return None

    # USDT -> TOKEN
    token_amt = (usdt / p_token_usdt_ask) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    # TOKEN -> BTC
    btc_amt = (token_amt * p_token_btc_bid) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    # BTC -> USDT
    usdt_end = (btc_amt * p_btc_usdt_bid) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)

    pnl = usdt_end - usdt

    # apply balances (sequence, ends in USDT)
    balances[ex_name]["USDT"] -= usdt
    balances[ex_name][token] = balances[ex_name].get(token, 0.0) + token_amt
    balances[ex_name][token] -= token_amt
    balances[ex_name]["BTC"] += btc_amt
    balances[ex_name]["BTC"] -= btc_amt
    balances[ex_name]["USDT"] += usdt_end

    return pnl

def paper_tri_cycle_reverse(ex_name: str, token: str,
                            p_btc_usdt_ask: float,
                            p_token_btc_ask: float,
                            p_token_usdt_bid: float) -> Optional[float]:
    """
    USDT -> BTC (buy ask) -> TOKEN (buy ask) -> USDT (sell bid)
    """
    usdt = TRI_TRADE_USDT
    if balances[ex_name]["USDT"] < usdt:
        return None

    # USDT -> BTC
    btc_amt = (usdt / p_btc_usdt_ask) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    # BTC -> TOKEN
    token_amt = (btc_amt / p_token_btc_ask) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
    # TOKEN -> USDT
    usdt_end = (token_amt * p_token_usdt_bid) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)

    pnl = usdt_end - usdt

    balances[ex_name]["USDT"] -= usdt
    balances[ex_name]["BTC"] += btc_amt
    balances[ex_name]["BTC"] -= btc_amt
    balances[ex_name][token] = balances[ex_name].get(token, 0.0) + token_amt
    balances[ex_name][token] -= token_amt
    balances[ex_name]["USDT"] += usdt_end

    return pnl

# =========================
# SCANNERS
# =========================
async def scan_xex(ex_a, ex_b, name_a: str, name_b: str):
    for symbol in XEX_SYMBOLS:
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

            # A -> B
            spread1 = (b_bid - a_ask) / a_ask
            # B -> A
            spread2 = (a_bid - b_ask) / b_ask

            # obchodujeme jen když je spread velký (strategie)
            if spread1 > XEX_MIN_SPREAD:
                async with trade_lock:
                    pnl = paper_xex_trade(symbol, name_a, name_b, a_ask, b_bid)
                if pnl is not None:
                    cool.set("XEX", symbol)
                    log_row([now_ts(), "XEX", name_a, name_b, symbol, f"{name_a}-> {name_b}",
                             round(a_ask, 8), round(b_bid, 8),
                             round(pct(spread1), 4), round(pnl, 4),
                             round(balances["binance"]["USDT"], 2), round(balances["mexc"]["USDT"], 2)])
                    print(f"[XEX] {symbol} {name_a}->{name_b} spread={pct(spread1):.3f}% pnl={pnl:.3f} USDT")

            elif spread2 > XEX_MIN_SPREAD:
                async with trade_lock:
                    pnl = paper_xex_trade(symbol, name_b, name_a, b_ask, a_bid)
                if pnl is not None:
                    cool.set("XEX", symbol)
                    log_row([now_ts(), "XEX", name_b, name_a, symbol, f"{name_b}-> {name_a}",
                             round(b_ask, 8), round(a_bid, 8),
                             round(pct(spread2), 4), round(pnl, 4),
                             round(balances["binance"]["USDT"], 2), round(balances["mexc"]["USDT"], 2)])
                    print(f"[XEX] {symbol} {name_b}->{name_a} spread={pct(spread2):.3f}% pnl={pnl:.3f} USDT")

        except Exception as e:
            # jen přeskočit, ať to běží dál
            # print("XEX ERROR", symbol, e)
            pass

async def scan_tri(ex, ex_name: str):
    # pro každý token zkusíme oba cykly
    for token in TRI_TOKENS:
        if token in (TRI_QUOTE, TRI_BRIDGE):
            continue
        if not cool.ok(f"TRI:{ex_name}", token, TRI_COOLDOWN_S):
            continue

        p1 = f"{token}/{TRI_QUOTE}"   # TOKEN/USDT
        p2 = f"{token}/{TRI_BRIDGE}"  # TOKEN/BTC
        p3 = f"{TRI_BRIDGE}/{TRI_QUOTE}"  # BTC/USDT

        try:
            t1, t2, t3 = await asyncio.gather(
                ex.fetch_ticker(p1),
                ex.fetch_ticker(p2),
                ex.fetch_ticker(p3),
            )

            # Cycle 1: USDT -> TOKEN -> BTC -> USDT
            ask_token_usdt = t1.get("ask")
            bid_token_btc = t2.get("bid")
            bid_btc_usdt = t3.get("bid")

            # Cycle 2: USDT -> BTC -> TOKEN -> USDT
            ask_btc_usdt = t3.get("ask")
            ask_token_btc = t2.get("ask")
            bid_token_usdt = t1.get("bid")

            if ask_token_usdt and bid_token_btc and bid_btc_usdt:
                # spočti edge %
                usdt_start = 1.0
                token_amt = (usdt_start / ask_token_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                btc_amt = (token_amt * bid_token_btc) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                usdt_end = (btc_amt * bid_btc_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                edge = usdt_end - usdt_start

                if edge > TRI_MIN_EDGE:
                    async with trade_lock:
                        pnl = paper_tri_cycle_usdt_to_usdt(ex_name, token, ask_token_usdt, bid_token_btc, bid_btc_usdt)
                    if pnl is not None:
                        cool.set(f"TRI:{ex_name}", token)
                        log_row([now_ts(), "TRI", ex_name, "", token, f"{TRI_QUOTE}->{token}->{TRI_BRIDGE}->{TRI_QUOTE}",
                                 round(ask_token_usdt, 8), round(bid_btc_usdt, 8),
                                 round(pct(edge), 4), round(pnl, 4),
                                 round(balances["binance"]["USDT"], 2), round(balances["mexc"]["USDT"], 2)])
                        print(f"[TRI] {ex_name} {token} edge={pct(edge):.3f}% pnl={pnl:.3f} USDT")

            if ask_btc_usdt and ask_token_btc and bid_token_usdt:
                usdt_start = 1.0
                btc_amt = (usdt_start / ask_btc_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                token_amt = (btc_amt / ask_token_btc) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                usdt_end = (token_amt * bid_token_usdt) * (1 - FEE_TAKER) * (1 - SLIP_BUFFER)
                edge = usdt_end - usdt_start

                if edge > TRI_MIN_EDGE:
                    async with trade_lock:
                        pnl = paper_tri_cycle_reverse(ex_name, token, ask_btc_usdt, ask_token_btc, bid_token_usdt)
                    if pnl is not None:
                        cool.set(f"TRI:{ex_name}", token)
                        log_row([now_ts(), "TRI", ex_name, "", token, f"{TRI_QUOTE}->{TRI_BRIDGE}->{token}->{TRI_QUOTE}",
                                 round(ask_btc_usdt, 8), round(bid_token_usdt, 8),
                                 round(pct(edge), 4), round(pnl, 4),
                                 round(balances["binance"]["USDT"], 2), round(balances["mexc"]["USDT"], 2)])
                        print(f"[TRI] {ex_name} {token} edge={pct(edge):.3f}% pnl={pnl:.3f} USDT")

        except Exception:
            # pokud neexistuje pár (typicky TOKEN/BTC), nebo rate-limit
            continue

# =========================
# MAIN
# =========================
async def main():
    ensure_log()
    print("ARB MASTER BOT STARTED (PAPER): TRI + XEX")
    print(f"XEX symbols: {XEX_SYMBOLS} | XEX_MIN_SPREAD={pct(XEX_MIN_SPREAD):.2f}%")
    print(f"TRI tokens: {TRI_TOKENS} via {TRI_BRIDGE} | TRI_MIN_EDGE={pct(TRI_MIN_EDGE):.2f}%")
    print(f"Log: {LOG_FILE}")

    # init exchanges
    ex_objs = {}
    for name, klass in EXCHANGES.items():
        ex = klass({"enableRateLimit": True})
        ex_objs[name] = ex
        await ex.load_markets()

    binance = ex_objs["binance"]
    mexc = ex_objs["mexc"]

    while True:
        try:
            # TRI na každé burze
            await asyncio.gather(
                scan_tri(binance, "binance"),
                scan_tri(mexc, "mexc"),
                scan_xex(binance, mexc, "binance", "mexc"),
            )
        except Exception as e:
            print("MAIN ERROR:", e)

        await asyncio.sleep(SLEEP_S)

if __name__ == "__main__":
    asyncio.run(main())