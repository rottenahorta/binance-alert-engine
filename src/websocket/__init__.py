"""WebSocket Streams Package

Handles real-time data streams from Binance:
- Ticker data (price, volume, 24h change)
- Mark prices and funding rates
- CVD (Cumulative Volume Delta) from aggregate trades
- Liquidation cascades
"""

from .subscriptions import (
    subscribe_all_tickers,
    subscribe_all_mark_prices,
    subscribe_agg_trades,
    subscribe_spot_agg_trades,
    subscribe_liquidations
)

__all__ = [
    'subscribe_all_tickers',
    'subscribe_all_mark_prices',
    'subscribe_agg_trades',
    'subscribe_spot_agg_trades',
    'subscribe_liquidations'
]
