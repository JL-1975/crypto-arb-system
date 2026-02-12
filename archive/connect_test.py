import asyncio
import ccxt.async_support as ccxt

SYMBOL = "SOL/USDT"
BOOK_LIMIT = 10

async def main():
    binance = ccxt.binance({"enableRateLimit": True})
    mexc = ccxt.mexc({"enableRateLimit": True})

    try:
        await binance.load_markets()
        await mexc.load_markets()

        b_ticker, m_ticker = await asyncio.gather(
            binance.fetch_ticker(SYMBOL),
            mexc.fetch_ticker(SYMBOL),
        )

        b_book, m_book = await asyncio.gather(
            binance.fetch_order_book(SYMBOL, limit=BOOK_LIMIT),
            mexc.fetch_order_book(SYMBOL, limit=BOOK_LIMIT),
        )

        print("BINANCE ticker:", "bid=", b_ticker.get("bid"), "ask=", b_ticker.get("ask"))
        print("MEXC   ticker:", "bid=", m_ticker.get("bid"), "ask=", m_ticker.get("ask"))

        print("BINANCE book top:", "bid=", b_book["bids"][0], "ask=", b_book["asks"][0])
        print("MEXC   book top:", "bid=", m_book["bids"][0], "ask=", m_book["asks"][0])

        print("OK: connection + orderbook works")

    finally:
        await binance.close()
        await mexc.close()

if __name__ == "__main__":
    asyncio.run(main())