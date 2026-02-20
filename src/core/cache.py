"""
Centralized Runtime Cache Management

This module manages temporary runtime data (WebSocket streams, CVD trades, tracking dicts).
All modules import cache from here via dependency injection pattern.
NOTE: Persistent state is handled by pickle/SQLite, not this cache module.

Architecture:
- SymbolHistory: 24h price/OI/funding snapshots per symbol (1min cadence)
- Cooldowns: Managed by CooldownManager in alert_engine.py (not stored here)
- WebSocket Caches: Real-time ticker, funding, CVD data (perp + spot)
- Whale/Liquidity: Order book snapshots, whale trades, absorption events, liquidity levels

Pattern: Each module calls init_module_state() with bot/collection instances.
"""

from collections import deque, defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Set, Tuple, Any
import logging
from config import (
    SYMBOL_HISTORY_MAXLEN,
    CVD_TRADES_MAXLEN,
)

logger = logging.getLogger(__name__)

# ====================================================================================
# SHARED HTTP SESSION (reused across monitoring cycles)
# ====================================================================================

http_session: Optional[Any] = None  # aiohttp.ClientSession, created once in monitor_symbols()

# ====================================================================================
# SYMBOL HISTORY (24h snapshots per symbol: price, OI, funding, volume)
# ====================================================================================

symbol_history: Dict[str, deque] = {}  # {symbol: deque([snapshot_dict], maxlen=SYMBOL_HISTORY_MAXLEN)}

def save_symbol_snapshot(data: dict, symbol: str):
    """Save snapshot to symbol_history.
    
    Args:
        data: Symbol snapshot data
        symbol: Trading symbol
    """
    # Initialize deque if not exists
    if symbol not in symbol_history:
        symbol_history[symbol] = deque(maxlen=SYMBOL_HISTORY_MAXLEN)
    
    # Get CVD metrics from cache (need to import snapshot module for get_cvd_metrics)
    from src.analysis.snapshot import get_cvd_metrics
    
    cvd_metrics = get_cvd_metrics(symbol, market_type='perp')
    cvd_metrics_spot = get_cvd_metrics(symbol, market_type='spot') if symbol in spot_symbols else None
    
    # Save complete snapshot with all metrics
    symbol_history[symbol].append({
        'timestamp': datetime.now(),
        'price': data['price'],
        'open_interest': data['open_interest'],
        'funding_rate': data['funding_rate'],
        'premium': data.get('premium', 0),
        'volume': data.get('volume', 0),
        'mark_price': data.get('mark_price', data['price']),
        'index_price': data.get('index_price', data['price']),
        'imbalance_perp': data.get('imbalance_perp', 1.0),
        'imbalance_spot': data.get('imbalance_spot', 1.0),
        'price_change_pct': data.get('price_change_pct', 0),
        # CVD metrics for confidence scoring
        'cvd': cvd_metrics['cvd'] if cvd_metrics else 0,
        'cvd_delta_1m': cvd_metrics['delta_1m'] if cvd_metrics else 0,
        'cvd_delta_5m': cvd_metrics['delta_5m'] if cvd_metrics else 0,
        'cvd_delta_15m': cvd_metrics['delta_15m'] if cvd_metrics else 0,
        'cvd_directional_pct': cvd_metrics['directional_pct'] if cvd_metrics else 0,  # Conviction
        'cvd_flow': cvd_metrics['flow'] if cvd_metrics else 'NEUTRAL',
        # Spot CVD for cross-market analysis
        'cvd_spot': cvd_metrics_spot['cvd'] if cvd_metrics_spot else 0,
        'cvd_spot_delta_5m': cvd_metrics_spot['delta_5m'] if cvd_metrics_spot else 0,
    })
    


# ====================================================================================
# ALERT TRACKING (Sequential patterns, conviction, aggression, FOMO, invalidation)
# ====================================================================================

# Recent alerts for invalidation checking (4-hour window)
recent_alerts_for_invalidation: Dict[str, dict] = {}  # {symbol: latest_alert_data}

# Stop loss tracking (position management)
stop_loss_tracking: Dict[str, dict] = {}  # {archive_msg_id: position_data}

def cleanup_old_alerts():
    """Remove expired alerts and tracking data (>24h old)"""
    cutoff = datetime.now() - timedelta(hours=24)
    
    # Cleanup recent alerts for invalidation (4h window)
    cutoff_invalidation = datetime.now() - timedelta(hours=4)
    expired_recent = [sym for sym, v in recent_alerts_for_invalidation.items() if v['timestamp'] < cutoff_invalidation]
    for sym in expired_recent:
        del recent_alerts_for_invalidation[sym]
    
    # Cleanup stop loss tracking (>24h hit or >36h stale)
    cutoff_hit = datetime.now() - timedelta(hours=24)
    cutoff_stale = datetime.now() - timedelta(hours=36)
    expired_sl = []
    for msg_id, track_data in stop_loss_tracking.items():
        if track_data.get('hit_time') and track_data['hit_time'] < cutoff_hit:
            expired_sl.append(msg_id)
        elif track_data.get('timestamp') and track_data['timestamp'] < cutoff_stale and not track_data.get('hit_time'):
            expired_sl.append(msg_id)
    for msg_id in expired_sl:
        del stop_loss_tracking[msg_id]
    
    total_expired = (len(expired_recent) + len(expired_sl))
    
    if total_expired > 0:
        logger.info(f"Cleaned up {total_expired} expired alert tracking entries")

# ====================================================================================
# WEBSOCKET CACHES (Real-time ticker, funding, CVD data)
# ====================================================================================

ws_ticker_data: Dict[str, dict] = {}  # {symbol: {'price': float, 'volume': float, 'timestamp': datetime}}
ws_funding_data: Dict[str, dict] = {}  # {symbol: {'funding_rate': float, 'timestamp': datetime}}

# Memory profiling baseline (initialized at startup)
memory_baseline: Optional[Dict] = None  # Baseline memory usage for growth tracking

# CVD data (Cumulative Volume Delta) - separate for perp and spot
cvd_data: Dict[str, dict] = {}  # {symbol: {'delta_1m': float, 'delta_5m': float, ...}}
cvd_data_spot: Dict[str, dict] = {}  # {symbol: {'delta_1m': float, 'delta_5m': float, ...}}

# Symbol sets
tracked_symbols: Set[str] = set()  # Active perpetual symbols being monitored
spot_symbols: Set[str] = set()  # Symbols with actual spot markets (for premium calculations)

def cleanup_old_websocket_data():
    """Remove stale WebSocket data (>1h old)"""
    cutoff = datetime.now() - timedelta(hours=1)
    
    # Cleanup ticker data
    stale_tickers = [sym for sym, data in ws_ticker_data.items() 
                     if data.get('timestamp', datetime.min) < cutoff]
    for sym in stale_tickers:
        del ws_ticker_data[sym]
    
    # Cleanup funding data
    stale_funding = [sym for sym, data in ws_funding_data.items() 
                     if data.get('timestamp', datetime.min) < cutoff]
    for sym in stale_funding:
        del ws_funding_data[sym]
    
    if stale_tickers or stale_funding:
        logger.info(f"Cleaned up {len(stale_tickers)} stale tickers, {len(stale_funding)} stale funding data")

# ====================================================================================
# WHALE & LIQUIDITY TRACKING (Order book, whale trades, absorption events)
# ====================================================================================

# Whale trade history (last 12h of >$100k trades per symbol)
whale_trade_history: Dict[str, deque] = {}  # {symbol: deque([trade_dict], maxlen=CVD_TRADES_MAXLEN)}

# Whale first alerts (significant whale intelligence events)
whale_first_alerts: Dict[str, dict] = {}  # {f"{symbol}_{timestamp}": whale_data}

# Order book snapshots (for liquidity absorption detection)
order_book_snapshots: Dict[str, deque] = {}  # {symbol: deque([snapshot_dict], maxlen=720)}

# Liquidity levels (tracked support/resistance from order book walls)
liquidity_levels: Dict[str, List[dict]] = {}  # {symbol: [{'price': float, 'size_usd': float, 'side': 'bid'/'ask'}]}

# Absorption events (liquidity sweeps within 5min of price reaching level)
absorption_events: Dict[str, deque] = {}  # {symbol: deque([event_dict], maxlen=50)}

# Iceberg order tracking (large orders split into smaller chunks)
iceberg_tracking: Dict[str, dict] = {}  # {symbol: {(price, side, market): tracking_data}}

# VPIN data (Volume-Synchronized Probability of Informed Trading)
vpin_data: Dict[str, dict] = {}  # {symbol: {"buckets": [float]}}

# Liquidation tracking
liquidation_buffer: Dict[str, deque] = {}  # {symbol: deque([{timestamp, side, size_usd, price}], maxlen=LIQUIDATION_BUFFER_MAXLEN)}


# Sentiment divergence events (top trader ratio vs global long/short)
sentiment_divergence_events: Dict[str, dict] = {}  # {symbol: {'divergence_type': str, 'top_ratio': float, 'global_ratio': float, 'timestamp': datetime}}
sentiment_divergence_cooldowns: Dict[str, datetime] = {}  # {symbol: last_sentiment_check_time}

def cleanup_old_cvd_data():
    """Remove old CVD trades (>24h) from perpetual and spot markets"""
    cutoff_time = datetime.now() - timedelta(hours=24)
    
    # Clean up perpetual CVD trades
    cvd_cleaned = 0
    for symbol in list(cvd_data.keys()):
        if symbol in cvd_data and cvd_data[symbol].get('trades'):
            trades = cvd_data[symbol]['trades']
            initial_count = len(trades)
            while trades and trades[0]['time'] < cutoff_time:
                trades.popleft()
            cvd_cleaned += (initial_count - len(trades))
    
    # Clean up spot CVD trades
    spot_cvd_cleaned = 0
    for symbol in list(cvd_data_spot.keys()):
        if symbol in cvd_data_spot and cvd_data_spot[symbol].get('trades'):
            trades = cvd_data_spot[symbol]['trades']
            initial_count = len(trades)
            while trades and trades[0]['time'] < cutoff_time:
                trades.popleft()
            spot_cvd_cleaned += (initial_count - len(trades))
    
    if cvd_cleaned > 0 or spot_cvd_cleaned > 0:
        logger.info(f"Cleaned up {cvd_cleaned} perp CVD trades, {spot_cvd_cleaned} spot CVD trades (>24h)")

def cleanup_old_liquidity_data():
    """Remove old whale/liquidity tracking data (>24h old)"""
    cutoff = datetime.now() - timedelta(hours=24)
    
    # Cleanup whale trade history (keep last 12h only)
    cutoff_whale = datetime.now() - timedelta(hours=12)
    for symbol, trades in whale_trade_history.items():
        # Filter out old trades
        whale_trade_history[symbol] = deque(
            [t for t in trades if t.get('timestamp', datetime.min) >= cutoff_whale],
            maxlen=CVD_TRADES_MAXLEN
        )
    
    # Cleanup whale first alerts
    expired_whale = [k for k, v in whale_first_alerts.items() if v['timestamp'] < cutoff]
    for k in expired_whale:
        del whale_first_alerts[k]
    
    # Cleanup sentiment divergence events
    cutoff_sentiment = datetime.now() - timedelta(minutes=5)
    expired_sentiment = [sym for sym, v in sentiment_divergence_events.items() if v['timestamp'] < cutoff_sentiment]
    for sym in expired_sentiment:
        del sentiment_divergence_events[sym]
    
    if expired_whale or expired_sentiment:
        logger.info(f"Cleaned up {len(expired_whale)} expired whale alerts, {len(expired_sentiment)} sentiment events")

# ====================================================================================
# GLOBAL CLEANUP FUNCTION (Called every hour)
# ====================================================================================

def cleanup_old_data():
    """Master cleanup function - removes expired data from all dictionaries"""
    logger.info("Running global cache cleanup...")
    cleanup_old_alerts()
    cleanup_old_websocket_data()
    cleanup_old_cvd_data()
    cleanup_old_liquidity_data()
    logger.info("Global cache cleanup complete")
