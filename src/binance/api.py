"""Binance API client functions - fetch price, OI, funding, order books"""
import asyncio
import logging
import aiohttp
from datetime import datetime
from typing import Optional
from config import BINANCE_FUTURES_BASE_URL, REQUEST_DELAY_SECONDS, ORDERBOOK_DEPTH_PCT

logger = logging.getLogger(__name__)

# Binance API endpoints
BINANCE_FUTURES_BASE = BINANCE_FUTURES_BASE_URL
BINANCE_SPOT_BASE = "https://api.binance.com"

# Rate limiting (for all REST API endpoints)
_last_request_time = 0.0
_request_lock: Optional[asyncio.Lock] = None 
REQUEST_DELAY = REQUEST_DELAY_SECONDS  # Use config value

# Order book depth for liquidity analysis (use config value)
# ORDERBOOK_DEPTH_PCT is imported from config above


async def rate_limit():
    """Enforce rate limit: ensures at least REQUEST_DELAY between requests"""
    global _last_request_time, _request_lock
    if _request_lock is None:
        _request_lock = asyncio.Lock()
    async with _request_lock:
        elapsed = asyncio.get_running_loop().time() - _last_request_time
        if elapsed < REQUEST_DELAY:
            await asyncio.sleep(REQUEST_DELAY - elapsed)
        _last_request_time = asyncio.get_running_loop().time()


async def get_binance_symbols(session: aiohttp.ClientSession) -> list:
    """Get all USDT perpetual symbols from Binance"""
    try:
        url = f"{BINANCE_FUTURES_BASE}/fapi/v1/exchangeInfo"
        async with session.get(url, timeout=10) as resp:
            if resp.status == 200:
                data = await resp.json()
                symbols = [
                    s['symbol'] for s in data['symbols']
                    if s['symbol'].endswith('USDT') 
                    and s['status'] == 'TRADING'
                    and s['contractType'] == 'PERPETUAL'
                ]
                logger.info(f"Found {len(symbols)} USDT perpetual symbols on Binance")
                return symbols
            logger.error(f"Binance exchangeInfo error: {resp.status}")
            return []
    except Exception as e:
        logger.error(f"Failed to fetch Binance symbols: {e}")
        return []


async def get_binance_spot_symbols(session: aiohttp.ClientSession) -> set:
    """Get all USDT spot symbols from Binance to identify which perps have spot markets"""
    try:
        url = f"{BINANCE_SPOT_BASE}/api/v3/exchangeInfo"
        async with session.get(url, timeout=10) as resp:
            if resp.status == 200:
                data = await resp.json()
                symbols = set()
                for s in data['symbols']:
                    if s['symbol'].endswith('USDT') and s['status'] == 'TRADING':
                        # Check if SPOT permission exists (can be in permissions list or implied by lack of other types)
                        permissions = s.get('permissions', [])
                        if 'SPOT' in permissions or not permissions:  # Empty permissions implies spot
                            symbols.add(s['symbol'])
                logger.info(f"Found {len(symbols)} USDT spot symbols on Binance")
                return symbols
            logger.error(f"Binance spot exchangeInfo error: {resp.status}")
            return set()
    except Exception as e:
        logger.error(f"Failed to fetch Binance spot symbols: {e}")
        return set()


async def get_binance_ticker(session: aiohttp.ClientSession, symbol: str) -> dict:
    """Get price data for a symbol"""
    try:
        await rate_limit()
        url = f"{BINANCE_FUTURES_BASE}/fapi/v1/ticker/24hr"
        params = {"symbol": symbol}
        async with session.get(url, params=params, timeout=10) as resp:
            if resp.status == 200:
                data = await resp.json()
                return {
                    "symbol": symbol,
                    "price": float(data['lastPrice']),
                    "price_change_pct": float(data['priceChangePercent']),
                    "volume": float(data['volume']),
                    "quote_volume": float(data['quoteVolume']),
                }
            logger.info(f"Ticker HTTP {resp.status} for {symbol}")
            return None
    except Exception as e:
        logger.info(f"Ticker exception for {symbol}: {e}")
        return None


async def get_binance_funding_rate(session: aiohttp.ClientSession, symbol: str) -> dict:
    """Get current and next funding rate for a symbol, plus spot index price"""
    try:
        await rate_limit()
        url = f"{BINANCE_FUTURES_BASE}/fapi/v1/premiumIndex"
        params = {"symbol": symbol}
        async with session.get(url, params=params, timeout=10) as resp:
            if resp.status == 200:
                data = await resp.json()
                funding_rate = float(data['lastFundingRate']) * 100  # Convert to percentage
                next_funding_time = datetime.fromtimestamp(data['nextFundingTime'] / 1000)
                mark_price = float(data['markPrice'])
                index_price = float(data['indexPrice'])  # Spot index price
                
                # Calculate perpetual premium: (mark - index) / index * 100
                premium = ((mark_price - index_price) / index_price) * 100 if index_price > 0 else 0
                
                return {
                    "symbol": symbol,
                    "funding_rate": funding_rate,
                    "next_funding_time": next_funding_time,
                    "mark_price": mark_price,
                    "index_price": index_price,
                    "premium": premium,
                }
            logger.info(f"Funding HTTP {resp.status} for {symbol}")
            return None
    except Exception as e:
        logger.info(f"Funding exception for {symbol}: {e}")
        return None


async def get_binance_open_interest(session: aiohttp.ClientSession, symbol: str) -> dict:
    """Get open interest for a symbol"""
    max_retries = 3
    for attempt in range(max_retries):
        try:
            await rate_limit()
            url = f"{BINANCE_FUTURES_BASE}/fapi/v1/openInterest"
            params = {"symbol": symbol}
            async with session.get(url, params=params, timeout=10) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return {
                        "symbol": symbol,
                        "open_interest": float(data['openInterest']),
                        "timestamp": datetime.fromtimestamp(data['time'] / 1000),
                    }
                elif resp.status == 418 and attempt < max_retries - 1:
                    # Rate limited, wait and retry
                    await asyncio.sleep(1.0)
                    continue
                logger.warning(f"OI HTTP {resp.status} for {symbol}")
                return None
        except (asyncio.TimeoutError, TimeoutError) as e:
            if attempt < max_retries - 1:
                # Timeout - exponential backoff and retry
                backoff = 0.5 * (2 ** attempt)  # 0.5s, 1s, 2s
                logger.info(f"OI timeout for {symbol}, retrying in {backoff}s (attempt {attempt + 1}/{max_retries})")
                await asyncio.sleep(backoff)
                continue
            logger.warning(f"OI timeout for {symbol}: TimeoutError after {max_retries} retries")
            return None
        except Exception as e:
            logger.warning(f"OI exception for {symbol}: {type(e).__name__} - {str(e)}")
            return None
    return None

async def get_orderbook_imbalance(session: aiohttp.ClientSession, symbol: str, price: float, is_futures: bool = True) -> dict:
    """Calculate order book imbalance (bid/ask ratio) within ORDERBOOK_DEPTH_PCT of price"""
    try:
        await rate_limit()
        
        if is_futures:
            url = f"{BINANCE_FUTURES_BASE}/fapi/v1/depth"
        else:
            url = f"{BINANCE_SPOT_BASE}/api/v3/depth"
        
        params = {"symbol": symbol, "limit": 1000}  # Get top 1000 levels
        
        async with session.get(url, params=params, timeout=10) as resp:
            if resp.status == 200:
                data = await resp.json()
                
                # Calculate price range (±5% from current price)
                price_upper = price * (1 + ORDERBOOK_DEPTH_PCT / 100)
                price_lower = price * (1 - ORDERBOOK_DEPTH_PCT / 100)
                
                # Sum bids and asks within range
                total_bid_volume = 0
                total_ask_volume = 0
                
                # USD size filter for snapshots: >$1K spot, >$3K perp
                snapshot_usd_threshold = 1000.0 if not is_futures else 3000.0
                
                # Filtered lists for liquidity tracking (only orders above threshold)
                filtered_bids = []
                filtered_asks = []
                
                for bid_price_str, bid_qty_str in data['bids']:
                    bid_price = float(bid_price_str)
                    bid_qty = float(bid_qty_str)
                    bid_size_usd = bid_price * bid_qty
                    
                    if bid_price >= price_lower:
                        total_bid_volume += bid_qty
                    else:
                        break  # Bids are sorted high to low
                    
                    # Add to filtered list only if above snapshot threshold
                    if bid_size_usd >= snapshot_usd_threshold:
                        filtered_bids.append([bid_price_str, bid_qty_str])
                
                for ask_price_str, ask_qty_str in data['asks']:
                    ask_price = float(ask_price_str)
                    ask_qty = float(ask_qty_str)
                    ask_size_usd = ask_price * ask_qty
                    
                    if ask_price <= price_upper:
                        total_ask_volume += ask_qty
                    else:
                        break  # Asks are sorted low to high
                    
                    # Add to filtered list only if above snapshot threshold
                    if ask_size_usd >= snapshot_usd_threshold:
                        filtered_asks.append([ask_price_str, ask_qty_str])
                
                # Calculate imbalance ratio: positive = more bids (bullish), negative = more asks (bearish)
                if total_ask_volume > 0:
                    imbalance = total_bid_volume / total_ask_volume
                else:
                    imbalance = 10.0 if total_bid_volume > 0 else 1.0  # Extreme imbalance or neutral
                
                return {
                    "imbalance": imbalance,
                    "bid_volume": total_bid_volume,
                    "ask_volume": total_ask_volume,
                    "market_type": "perp" if is_futures else "spot",
                    "bids": filtered_bids[:50],  # Top 50 bid levels above threshold for liquidity tracking
                    "asks": filtered_asks[:50]   # Top 50 ask levels above threshold for liquidity tracking
                }
            
            return None
    except Exception as e:
        logger.warning(f"Order book exception for {symbol} ({'perp' if is_futures else 'spot'}): {e}")
        return None


async def fetch_symbol_data(session: aiohttp.ClientSession, symbol: str) -> dict:
    """Fetch all data for a symbol (price, funding, OI) with retry logic and exponential backoff"""
    max_retries = 5
    for attempt in range(max_retries):
        try:
            ticker_task = get_binance_ticker(session, symbol)
            funding_task = get_binance_funding_rate(session, symbol)
            oi_task = get_binance_open_interest(session, symbol)
            
            ticker, funding, oi = await asyncio.gather(ticker_task, funding_task, oi_task)
            
            if not all([ticker, funding, oi]):
                if attempt < max_retries - 1:
                    # Exponential backoff: 0.5s, 1s, 2s, 4s
                    backoff = 0.5 * (2 ** attempt)
                    await asyncio.sleep(backoff)
                    continue
                logger.warning(f"Incomplete data for {symbol}: ticker={ticker is not None}, funding={funding is not None}, oi={oi is not None}")
                return None
            
            return {
                "symbol": symbol,
                "timestamp": datetime.now(),
                "price": ticker['price'],
                "price_change_pct": ticker['price_change_pct'],
                "volume": ticker['volume'],
                "quote_volume": ticker['quote_volume'],
                "funding_rate": funding['funding_rate'],
                "next_funding_time": funding['next_funding_time'],
                "mark_price": funding['mark_price'],
                "index_price": funding['index_price'],
                "premium": funding['premium'],
                "open_interest": oi['open_interest'],
            }
        except Exception as e:
            if attempt < max_retries - 1:
                # Exponential backoff: 0.5s, 1s, 2s, 4s
                backoff = 0.5 * (2 ** attempt)
                await asyncio.sleep(backoff)
                continue
            logger.debug(f"Failed to fetch {symbol} after {max_retries} retries: {e}")
            return None
    
    return None


async def get_sentiment_ratios(session: aiohttp.ClientSession, symbol: str) -> dict:
    """Fetch top trader and global long/short ratios from Binance
    
    Args:
        session: aiohttp session
        symbol: Trading pair (e.g., 'BTCUSDT')
    
    Returns:
        Dict with keys: top_trader_ratio, global_ratio, timestamp
        Returns None if fetch fails
    """
    try:
        # Top trader ratio (accounts)
        url_top = f"{BINANCE_FUTURES_BASE}/futures/data/topLongShortAccountRatio"
        params = {'symbol': symbol, 'period': '5m', 'limit': 1}
        
        async with session.get(url_top, params=params, timeout=10) as resp:
            if resp.status == 200:
                data_top = await resp.json()
                if data_top and len(data_top) > 0:
                    top_ratio = float(data_top[0]['longShortRatio'])
                else:
                    return None
            else:
                logger.warning(f"Failed to fetch top trader ratio for {symbol}: HTTP {resp.status}")
                return None
        
        # Global ratio (accounts)
        url_global = f"{BINANCE_FUTURES_BASE}/futures/data/globalLongShortAccountRatio"
        
        async with session.get(url_global, params=params, timeout=10) as resp:
            if resp.status == 200:
                data_global = await resp.json()
                if data_global and len(data_global) > 0:
                    global_ratio = float(data_global[0]['longShortRatio'])
                else:
                    return None
            else:
                logger.warning(f"Failed to fetch global ratio for {symbol}: HTTP {resp.status}")
                return None
        
        return {
            'top_trader_ratio': top_ratio,
            'global_ratio': global_ratio,
            'timestamp': datetime.now()
        }
        
    except Exception as e:
        logger.error(f"Error fetching sentiment ratios for {symbol}: {e}")
        return None
