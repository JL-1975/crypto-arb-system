import asyncio
import time
import csv
import ccxt.async_support as ccxt

SYMBOLS = ["SOL/USDT", "XRP/USDT", "ETH/USDT"]
TRADE_USDT = 100
FEE = 0.001
SLEEP = 2

balances = {
    "binance": {"USDT": 1000.0, "SOL": 1.0, "XRP": 100.0, "ETH": 0.5},
    "mexc":    {"USDT": 1000.0, "SOL": 1.0, "XRP": 100.0, "ETH": 0.5},
}

def log_trade(row):
    with open("arb_log.csv", "a", newline="") as f:
        csv.writer(f).writerow(row)

async def main():
    binance = ccxt.binance({"enableRateLimit": True})
    mexc = ccxt.mexc({"enableRateLimit": True})

    await binance.load_markets()
    await mexc.load_markets()

    print("FORCED PAPER BOT STARTED – TRADING EVERY CYCLE")

    while True:
        for symbol in SYMBOLS:
            base = symbol.split("/")[0]

            b, m = await asyncio.gather(
                binance.fetch_ticker(symbol),
                mexc.fetch_ticker(symbol),
            )

            # vždy obchoduj BINANCE -> MEXC
            buy_price = b["ask"]
            sell_price = m["bid"]

            if buy_price and sell_price:
                amount = TRADE_USDT / buy_price
                cost = amount * buy_price * (1 + FEE)
                revenue = amount * sell_price * (1 - FEE)
                pnl = revenue - cost

                balances["binance"]["USDT"] -= cost
                balances["binance"][base] += amount

                balances["mexc"][base] -= amount
                balances["mexc"]["USDT"] += revenue

                log_trade([
                    int(time.time()),
                    symbol,
                    "binance",
                    "mexc",
                    round(pnl, 4),
                ])

                print(f"PAPER TRADE {symbol} | pnl={pnl:.4f} USDT")

        await asyncio.sleep(SLEEP)

if __name__ == "__main__":
    asyncio.run(main())