"""WebSocket subscription handlers for real-time data streams"""
import asyncio
import websockets
import json
import logging
from collections import deque
from datetime import datetime, timedelta

from src.core import cache
from config import BINANCE_WS_BASE, CVD_TRADES_MAXLEN, LIQUIDATION_BUFFER_MAXLEN

logger = logging.getLogger(__name__)


async def subscribe_all_tickers():
    """Subscribe to all market tickers via WebSocket for real-time price updates"""
    uri = f"{BINANCE_WS_BASE}/stream?streams=!ticker@arr"
    
    while True:
        try:
            async with websockets.connect(uri, ping_interval=20, ping_timeout=60) as ws:
                logger.info("Connected to Binance WebSocket - All Tickers")
                
                while True:
                    msg = await ws.recv()
                    data = json.loads(msg)
                    
                    if 'data' in data:
                        for ticker in data['data']:
                            symbol = ticker['s']
                            if symbol in cache.tracked_symbols:
                                cache.ws_ticker_data[symbol] = {
                                    'price': float(ticker['c']),
                                    'price_change_pct': float(ticker['P']),
                                    'volume': float(ticker['v']),
                                    'quote_volume': float(ticker['q']),
                                    'timestamp': datetime.now()
                                }
        except Exception as e:
            logger.error(f"WebSocket ticker error: {e}, reconnecting in 5s...")
            await asyncio.sleep(5)


async def subscribe_all_mark_prices():
    """Subscribe to all mark prices via WebSocket for real-time funding rate updates"""
    uri = f"{BINANCE_WS_BASE}/stream?streams=!markPrice@arr@1s"
    
    while True:
        try:
            async with websockets.connect(uri, ping_interval=20, ping_timeout=60) as ws:
                logger.info("Connected to Binance WebSocket - Mark Prices")
                
                while True:
                    msg = await ws.recv()
                    data = json.loads(msg)
                    
                    if 'data' in data:
                        for mark_data in data['data']:
                            symbol = mark_data['s']
                            if symbol in cache.tracked_symbols:
                                mark_price = float(mark_data['p'])
                                index_price = float(mark_data['i'])
                                funding_rate = float(mark_data['r']) * 100
                                next_funding_time = datetime.fromtimestamp(mark_data['T'] / 1000)
                                
                                premium = ((mark_price - index_price) / index_price) * 100 if index_price > 0 else 0
                                
                                cache.ws_funding_data[symbol] = {
                                    'funding_rate': funding_rate,
                                    'mark_price': mark_price,
                                    'index_price': index_price,
                                    'premium': premium,
                                    'next_funding_time': next_funding_time,
                                    'timestamp': datetime.now()
                                }
        except Exception as e:
            logger.error(f"WebSocket mark price error: {e}, reconnecting in 5s...")
            await asyncio.sleep(5)


async def subscribe_agg_trades():
    """Subscribe to aggregate trades for all tracked symbols to calculate CVD"""
    # Use combined streams for efficiency (max 200 streams per connection)
    active_tasks = {}  # Track active WebSocket tasks by batch index
    
    while True:
        try:
            tracked_list = list(cache.tracked_symbols)
            if not tracked_list:
                await asyncio.sleep(10)
                continue
            
            # Split into batches of 100 symbols per WebSocket connection
            batch_size = 100
            
            for batch_start in range(0, len(tracked_list), batch_size):
                batch_idx = batch_start // batch_size
                batch = tracked_list[batch_start:batch_start + batch_size]
                
                # Only create new task if not already running
                if batch_idx not in active_tasks or active_tasks[batch_idx].done():
                    task = asyncio.create_task(subscribe_agg_trades_batch(batch))
                    active_tasks[batch_idx] = task
                    logger.info(f"Started CVD batch {batch_idx} with {len(batch)} symbols")
            
            # Clean up completed tasks
            completed = [k for k, v in active_tasks.items() if v.done()]
            for k in completed:
                del active_tasks[k]
            
            # Wait before checking for new symbols
            await asyncio.sleep(30)
            
        except Exception as e:
            logger.error(f"CVD subscription manager error: {e}")
            await asyncio.sleep(5)


async def subscribe_spot_agg_trades():
    """Subscribe to aggregate trades for spot symbols to calculate spot CVD"""
    active_tasks = {}
    
    while True:
        try:
            # Get only spot symbols from tracked symbols
            spot_list = [s for s in cache.tracked_symbols if s in cache.spot_symbols]
            if not spot_list:
                await asyncio.sleep(10)
                continue
            
            # Split into batches of 100 symbols
            batch_size = 100
            
            for batch_start in range(0, len(spot_list), batch_size):
                batch_idx = batch_start // batch_size
                batch = spot_list[batch_start:batch_start + batch_size]
                
                if batch_idx not in active_tasks or active_tasks[batch_idx].done():
                    task = asyncio.create_task(subscribe_spot_agg_trades_batch(batch))
                    active_tasks[batch_idx] = task
                    logger.info(f"Started SPOT CVD batch {batch_idx} with {len(batch)} symbols")
            
            # Clean up completed tasks
            completed = [k for k, v in active_tasks.items() if v.done()]
            for k in completed:
                del active_tasks[k]
            
            await asyncio.sleep(30)
            
        except Exception as e:
            logger.error(f"SPOT CVD subscription manager error: {e}")
            await asyncio.sleep(5)


async def subscribe_agg_trades_batch(symbols: list):
    """Subscribe to aggregate trades for a batch of symbols (perpetual)"""
    streams = [f"{s.lower()}@aggTrade" for s in symbols]
    uri = f"{BINANCE_WS_BASE}/stream?streams={'/'.join(streams)}"
    
    # Initialize CVD for symbols in this batch
    for symbol in symbols:
        if symbol not in cache.cvd_data:
            cache.cvd_data[symbol] = {
                'cvd': 0.0,
                'trades': deque(maxlen=CVD_TRADES_MAXLEN),
                'timestamp': datetime.now()
            }
    
    while True:
        try:
            async with websockets.connect(uri, ping_interval=20, ping_timeout=60, open_timeout=30, close_timeout=10) as ws:
                logger.info(f"Connected to CVD stream for {len(symbols)} symbols")
                
                while True:
                    msg = await ws.recv()
                    data = json.loads(msg)
                    
                    if 'data' in data:
                        trade_data = data['data']
                        symbol = trade_data['s']
                        
                        if symbol in cache.tracked_symbols:
                            quantity = float(trade_data['q'])
                            price = float(trade_data['p'])
                            is_buyer_maker = trade_data['m']  # True = seller aggressive
                            trade_time = datetime.fromtimestamp(trade_data['T'] / 1000)
                            
                            trade_value_usdt = quantity * price
                            
                            # Only track trades above 1600 USDT
                            if trade_value_usdt < 1600:
                                continue
                            
                            delta = -quantity if is_buyer_maker else quantity
                            
                            # Update CVD
                            if symbol in cache.cvd_data:
                                cache.cvd_data[symbol]['cvd'] += delta
                                cache.cvd_data[symbol]['trades'].append({
                                    'delta': delta,
                                    'quantity': quantity,
                                    'price': price,
                                    'time': trade_time,
                                    'value_usdt': trade_value_usdt
                                })
                                cache.cvd_data[symbol]['timestamp'] = datetime.now()
                            
                            # Collect whale trade data
                            if symbol not in cache.whale_trade_history:
                                cache.whale_trade_history[symbol] = deque(maxlen=720)
                            
                            cache.whale_trade_history[symbol].append({
                                'quantity': quantity,
                                'price': price,
                                'is_buyer': not is_buyer_maker,
                                'is_buyer_maker': is_buyer_maker,
                                'value_usdt': trade_value_usdt,
                                'timestamp': trade_time
                            })
                            
        except Exception as e:
            logger.error(f"CVD stream error: {e}, reconnecting in 5s...")
            await asyncio.sleep(5)


async def subscribe_spot_agg_trades_batch(symbols: list):
    """Subscribe to aggregate trades for spot symbols"""
    spot_only = [s for s in symbols if s in cache.spot_symbols]
    if not spot_only:
        return
    
    streams = [f"{s.lower()}@aggTrade" for s in spot_only]
    uri = f"wss://stream.binance.com:9443/stream?streams={'/'.join(streams)}"
    
    # Initialize CVD for spot symbols
    for symbol in spot_only:
        if symbol not in cache.cvd_data_spot:
            cache.cvd_data_spot[symbol] = {
                'cvd': 0.0,
                'trades': deque(maxlen=CVD_TRADES_MAXLEN),
                'timestamp': datetime.now()
            }
    
    while True:
        try:
            async with websockets.connect(uri, ping_interval=20, ping_timeout=60, open_timeout=30, close_timeout=10) as ws:
                logger.info(f"Connected to SPOT CVD stream for {len(spot_only)} symbols")
                
                while True:
                    msg = await ws.recv()
                    data = json.loads(msg)
                    
                    if 'data' in data:
                        trade_data = data['data']
                        symbol = trade_data['s']
                        
                        if symbol in cache.spot_symbols:
                            quantity = float(trade_data['q'])
                            price = float(trade_data['p'])
                            is_buyer_maker = trade_data['m']
                            trade_time = datetime.fromtimestamp(trade_data['T'] / 1000)
                            
                            trade_value_usdt = quantity * price
                            
                            # Only track trades above 1300 USDT
                            if trade_value_usdt < 1300:
                                continue
                            
                            delta = -quantity if is_buyer_maker else quantity
                            
                            if symbol in cache.cvd_data_spot:
                                cache.cvd_data_spot[symbol]['cvd'] += delta
                                cache.cvd_data_spot[symbol]['trades'].append({
                                    'delta': delta,
                                    'quantity': quantity,
                                    'price': price,
                                    'time': trade_time,
                                    'value_usdt': trade_value_usdt
                                })
                                cache.cvd_data_spot[symbol]['timestamp'] = datetime.now()
                            
        except Exception as e:
            logger.error(f"SPOT CVD stream error: {e}, reconnecting in 5s...")
            await asyncio.sleep(5)


async def subscribe_liquidations():
    """Subscribe to liquidation orders stream for cascade detection"""
    uri = f"{BINANCE_WS_BASE}/ws/!forceOrder@arr"
    
    while True:
        try:
            async with websockets.connect(uri, ping_interval=20, ping_timeout=60) as ws:
                logger.info("Connected to Binance WebSocket - Liquidations (!forceOrder@arr)")
                
                while True:
                    msg = await ws.recv()
                    data = json.loads(msg)
                    
                    if 'o' in data:
                        order = data['o']
                        symbol = order['s']
                        
                        if symbol in cache.tracked_symbols:
                            side = order['S']  # "BUY" or "SELL"
                            qty = float(order['q'])
                            price = float(order['p'])
                            size_usd = qty * price
                            
                            # Initialize buffer if needed
                            if symbol not in cache.liquidation_buffer:
                                cache.liquidation_buffer[symbol] = deque(maxlen=LIQUIDATION_BUFFER_MAXLEN)
                            
                            # Store liquidation event
                            cache.liquidation_buffer[symbol].append({
                                'timestamp': datetime.now(),
                                'side': side,
                                'size_usd': size_usd,
                                'price': price
                            })
                            
        except Exception as e:
            logger.error(f"Liquidations WebSocket error: {e}, reconnecting in 5s...")
            await asyncio.sleep(5)




