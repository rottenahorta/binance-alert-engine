"""History and snapshot management for market analysis"""
from datetime import datetime, timedelta
from typing import Optional
import logging

from src.core import cache

logger = logging.getLogger(__name__)


def get_24h_avg_volume(symbol: str) -> Optional[float]:
    """Get average 24h volume from snapshots"""
    if symbol not in cache.symbol_history or len(cache.symbol_history[symbol]) == 0:
        return None
    
    # Filter snapshots from last 24h
    cutoff_time = datetime.now() - timedelta(hours=24)
    recent_snapshots = [
        s for s in cache.symbol_history[symbol]
        if s.get('timestamp') and s['timestamp'] > cutoff_time and s.get('volume', 0) > 0
    ]
    
    if not recent_snapshots or len(recent_snapshots) < 10:  # Require at least 10 samples
        return None
    
    # Calculate average volume
    avg_volume = sum(s['volume'] for s in recent_snapshots) / len(recent_snapshots)
    return avg_volume


def calculate_oi_momentum(symbol: str) -> dict:
    """Calculate OI momentum alignment across 1m, 15m, and 1h timeframes.

    Returns:
        dict with two keys:
        - ``alignment_score``: int, 0-100 (% of timeframes agreeing on direction)
        - ``alignment_text``: str, formatted for alert messages (e.g. "1m 📈 +2.3% | 15m 📉 -1.5% (Align: 67/100)")
    """
    if symbol not in cache.symbol_history or len(cache.symbol_history[symbol]) == 0:
        return {'alignment_score': 0, 'alignment_text': ''}

    snapshots = list(cache.symbol_history[symbol])
    current_oi = snapshots[-1].get('open_interest', 0)
    if current_oi == 0:
        return {'alignment_score': 0, 'alignment_text': ''}

    # Compute momentum across timeframes (used only for agreement scoring)
    momentum_signs = []
    alignment_parts = []

    # 1-minute momentum
    if len(snapshots) >= 2:
        prev_oi = snapshots[-2].get('open_interest', 0)
        if prev_oi > 0:
            momentum_1m = ((current_oi - prev_oi) / prev_oi) * 100
            momentum_signs.append(1 if momentum_1m > 0 else -1 if momentum_1m < 0 else 0)
            icon = '📈' if momentum_1m > 0 else '📉' if momentum_1m < 0 else '➖'
            alignment_parts.append(f"1m {icon} {momentum_1m:+.1f}%")

    # 15-minute momentum
    oi_15m_ago = get_15min_oi(symbol)
    if oi_15m_ago and oi_15m_ago > 0:
        momentum_15m = ((current_oi - oi_15m_ago) / oi_15m_ago) * 100
        momentum_signs.append(1 if momentum_15m > 0 else -1 if momentum_15m < 0 else 0)
        icon = '📈' if momentum_15m > 0 else '📉' if momentum_15m < 0 else '➖'
        alignment_parts.append(f"15m {icon} {momentum_15m:+.1f}%")

    # 1-hour momentum
    if len(snapshots) >= 60:
        oi_1h_ago = snapshots[-60].get('open_interest', 0)
        if oi_1h_ago > 0:
            momentum_1h = ((current_oi - oi_1h_ago) / oi_1h_ago) * 100
            momentum_signs.append(1 if momentum_1h > 0 else -1 if momentum_1h < 0 else 0)
            icon = '📈' if momentum_1h > 0 else '📉' if momentum_1h < 0 else '➖'
            alignment_parts.append(f"1h {icon} {momentum_1h:+.1f}%")

    # Calculate alignment: % of available timeframes agreeing on direction
    if not momentum_signs:
        return {'alignment_score': 0, 'alignment_text': ''}

    bullish = sum(1 for s in momentum_signs if s > 0)
    bearish = sum(1 for s in momentum_signs if s < 0)
    max_agree = max(bullish, bearish)
    alignment_score = int((max_agree / len(momentum_signs)) * 100)
    alignment_text = (
        ' | '.join(alignment_parts)
        + f" (Align: {alignment_score}/100)"
    )

    return {
        'alignment_score': alignment_score,
        'alignment_text': alignment_text,
    }


def get_15min_oi(symbol: str) -> Optional[float]:
    """Get open interest from 15 minutes ago (±2 min window)"""
    
    if symbol not in cache.symbol_history or len(cache.symbol_history[symbol]) == 0:
        return None
    
    cutoff_time = datetime.now() - timedelta(minutes=15)
    # Get snapshots around 15 minutes ago (within ±2 minutes)
    target_snapshots = [
        s for s in cache.symbol_history[symbol]
        if s.get('timestamp') and abs((s['timestamp'] - cutoff_time).total_seconds()) <= 120
    ]
    
    if not target_snapshots:
        return None
    
    # Return OI from closest snapshot to 15min ago
    closest = min(target_snapshots, key=lambda s: abs((s['timestamp'] - cutoff_time).total_seconds()))
    return closest.get('open_interest', closest.get('oi'))


def get_15min_price(symbol: str) -> Optional[float]:
    """Get price from 15 minutes ago (±2 min window)"""
    
    if symbol not in cache.symbol_history or len(cache.symbol_history[symbol]) == 0:
        return None
    
    cutoff_time = datetime.now() - timedelta(minutes=15)
    # Get snapshots around 15 minutes ago (within ±2 minutes)
    target_snapshots = [
        s for s in cache.symbol_history[symbol]
        if s.get('timestamp') and abs((s['timestamp'] - cutoff_time).total_seconds()) <= 120
    ]
    
    if not target_snapshots:
        return None
    
    # Return price from closest snapshot to 15min ago
    closest = min(target_snapshots, key=lambda s: abs((s['timestamp'] - cutoff_time).total_seconds()))
    return closest.get('price')


def get_cvd_metrics(symbol: str, market_type: str = 'perp') -> Optional[dict]:
    """Get CVD metrics for a symbol from the in-memory CVD cache.
    
    Args:
        symbol: Trading pair
        market_type: 'perp' or 'spot' — selects the CVD data source
    
    Returns:
        Dict with cvd, delta_1m, delta_5m, delta_15m, directional_pct, flow, timestamp
    """
    cvd_source = cache.cvd_data if market_type == 'perp' else cache.cvd_data_spot

    if symbol not in cvd_source or 'trades' not in cvd_source[symbol]:
        return None
    
    data = cvd_source[symbol]
    current_cvd = data.get('cvd', 0)
    trades = list(data.get('trades', []))
    
    if not trades:
        return {
            'cvd': current_cvd,
            'delta_1m': 0,
            'delta_5m': 0,
            'delta_15m': 0,
            'directional_pct': 0,
            'flow': 'NEUTRAL',
            'timestamp': None
        }
    
    now = datetime.now()
    
    # Calculate deltas over time windows (requiring valid timestamps)
    delta_1m = sum(t.get('delta', 0) for t in trades if t.get('time') and (now - t['time']).total_seconds() <= 60)
    delta_5m = sum(t.get('delta', 0) for t in trades if t.get('time') and (now - t['time']).total_seconds() <= 300)
    delta_15m = sum(t.get('delta', 0) for t in trades if t.get('time') and (now - t['time']).total_seconds() <= 900)
    
    volume_5m = sum(t.get('quantity', 0) for t in trades if t.get('time') and (now - t['time']).total_seconds() <= 300)
    directional_pct = (abs(delta_5m) / volume_5m * 100) if volume_5m > 0 else 0
    
    # Determine flow direction
    flow = 'BUYER AGGRESSION' if delta_5m > 0 else 'SELLER AGGRESSION' if delta_5m < 0 else 'NEUTRAL'
    
    return {
        'cvd': current_cvd,
        'delta_1m': delta_1m,
        'delta_5m': delta_5m,
        'delta_15m': delta_15m,
        'directional_pct': directional_pct,
        'flow': flow,
        'timestamp': data.get('timestamp', now)
    }
