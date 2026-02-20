"""Whale Intelligence System

Analyzes large trades (whale activity) to classify smart vs dumb money.
Provides intelligence score and trading signals based on whale behavior.
"""

import logging
from typing import List, Dict
from datetime import datetime, timedelta
from collections import deque

logger = logging.getLogger(__name__)


def detect_repetitive_whale_orders(
    whale_trade_history: Dict[str, deque],
    symbol_check: str,
    whale_threshold: float,
    lookback_hours: float = 2.0,
    current_time: datetime = None
) -> dict:
    """Detect repetitive/coordinated whale order patterns.
    
    Identical order sizes over extended periods indicate algorithmic/coordinated
    accumulation rather than organic retail flow.

    Args:
        whale_trade_history: Dictionary of symbol -> deque of trades
        symbol_check: Symbol to analyze
        whale_threshold: Minimum USD value to consider a whale trade
        lookback_hours: How far back to analyze (default 2 hours)
        current_time: Current time (for testing, defaults to now)
    
    Returns:
        dict with detected (bool), repetition_score (0-100), dominant_sizes (list)
    """
    if current_time is None:
        current_time = datetime.now()
    
    if symbol_check not in whale_trade_history or len(whale_trade_history[symbol_check]) < 20:
        return {'detected': False, 'repetition_score': 0, 'dominant_sizes': [], 'pattern': 'NO_DATA'}
    
    cutoff_time = current_time - timedelta(hours=lookback_hours)
    recent_trades = [
        t for t in whale_trade_history[symbol_check]
        if t.get('timestamp', current_time) >= cutoff_time and t.get('value_usdt', 0) >= whale_threshold
    ]
    
    if len(recent_trades) < 20:
        return {'detected': False, 'repetition_score': 0, 'dominant_sizes': [], 'pattern': 'INSUFFICIENT_DATA'}
    
    # Group by order size buckets (5% tolerance for "identical")
    size_clusters = {}
    for trade in recent_trades:
        trade_size = trade.get('value_usdt', 0)
        if trade_size == 0:
            continue
        
        # Find existing cluster within 5% tolerance
        matched_cluster = None
        for cluster_size in size_clusters.keys():
            if abs(trade_size - cluster_size) / cluster_size < 0.05:
                matched_cluster = cluster_size
                break
        
        if matched_cluster:
            size_clusters[matched_cluster].append(trade)
        else:
            size_clusters[trade_size] = [trade]
    
    # Find dominant clusters (>10 orders with same size)
    dominant_clusters = [
        {'size': size, 'count': len(trades), 'trades': trades}
        for size, trades in size_clusters.items()
        if len(trades) >= 10
    ]
    
    if not dominant_clusters:
        return {'detected': False, 'repetition_score': 0, 'dominant_sizes': [], 'pattern': 'NO_PATTERN'}
    
    # Calculate repetition score (% of trades in dominant patterns)
    total_trades = len(recent_trades)
    repetitive_trades = sum(cluster['count'] for cluster in dominant_clusters)
    repetition_score = (repetitive_trades / total_trades) * 100
    
    # Extract dominant sizes for logging (keep as raw numbers, format later)
    dominant_sizes = [cluster['size'] for cluster in dominant_clusters]
    
    # Classify pattern
    if repetition_score >= 60:
        pattern = 'HIGHLY_COORDINATED'  # >60% identical orders = algorithmic
    elif repetition_score >= 40:
        pattern = 'COORDINATED'  # 40-60% = likely institutional
    else:
        pattern = 'WEAK_PATTERN'  # <40% = coincidental
    
    return {
        'detected': repetition_score >= 40,
        'repetition_score': repetition_score,
        'dominant_sizes': dominant_sizes,
        'pattern': pattern,
        'cluster_count': len(dominant_clusters),
        'total_trades': total_trades
    }


def calculate_whale_threshold(whale_trade_history: Dict[str, deque], symbol_check: str) -> float:
    """Calculate dynamic whale threshold per symbol (95th percentile of recent trades)
    
    Args:
        whale_trade_history: Dictionary of symbol -> deque of trades
        symbol_check: Symbol to analyze
    
    Returns:
        USD value threshold - trades above this are considered "whale" size
    """
    if symbol_check not in whale_trade_history or len(whale_trade_history[symbol_check]) < 100:
        # Not enough data, use conservative default (top 4% of typical altcoin)
        return 50000.0  # $50K default
    
    # Get all trade sizes from last 12 hours
    trade_sizes_usd = [
        t['quantity'] * t['price']
        for t in whale_trade_history[symbol_check]
    ]
    
    if not trade_sizes_usd:
        return 50000.0
    
    # 95th percentile = whale threshold
    sorted_sizes = sorted(trade_sizes_usd)
    percentile_95_idx = int(len(sorted_sizes) * 0.96)
    threshold = sorted_sizes[percentile_95_idx]
    
    # Floor at $10K (very small for "whale"), ceiling at $500K (even for low-liquidity coins)
    return max(10000.0, min(500000.0, threshold))


def analyze_whale_execution_style(trades_15min: List[dict], whale_threshold: float, current_price: float) -> dict:
    """Classify whale trades by execution style (passive limits vs aggressive markets)
    
    Args:
        trades_15min: Recent trades (last 380 trades recommended)
        whale_threshold: Minimum USD value for whale classification
        current_price: Current market price
    
    Returns:
        dict with smart_whale_volume, dumb_whale_volume, classification
    """
    smart_whale_buys_usd = 0
    dumb_whale_buys_usd = 0
    smart_whale_sells_usd = 0
    dumb_whale_sells_usd = 0
    
    for trade in trades_15min[-380:]:  # Last 380 trades
        trade_size_usd = trade['quantity'] * trade['price']
        if trade_size_usd < whale_threshold:
            continue  # Not a whale trade
        
        # Calculate price impact (simplified: distance from current price)
        price_impact_pct = abs((trade['price'] - current_price) / current_price * 100)
        
        if trade['is_buyer']:  # Whale bought
            if trade['is_buyer_maker']:
                # Buyer was maker (limit buy filled) = passive
                smart_whale_buys_usd += trade_size_usd
            else:
                # Buyer was taker (market buy) = aggressive
                if price_impact_pct > 0.15:  # Moved price >0.15%
                    dumb_whale_buys_usd += trade_size_usd  # Panic/FOMO buy
                else:
                    smart_whale_buys_usd += trade_size_usd  # Market buy but no slippage
        else:  # Whale sold
            if not trade['is_buyer_maker']:
                # Seller was maker (limit sell filled) = passive
                smart_whale_sells_usd += trade_size_usd
            else:
                # Seller was taker (market sell) = aggressive
                if price_impact_pct > 0.15:  # Moved price >0.15%
                    dumb_whale_sells_usd += trade_size_usd  # Panic sell
                else:
                    smart_whale_sells_usd += trade_size_usd  # Market sell but no slippage
    
    total_whale_volume = smart_whale_buys_usd + dumb_whale_buys_usd + smart_whale_sells_usd + dumb_whale_sells_usd
    
    if total_whale_volume < whale_threshold:
        return {'classification': 'NO_WHALE_ACTIVITY', 'score': 50}
    
    # Net smart vs dumb
    smart_volume = smart_whale_buys_usd + smart_whale_sells_usd
    dumb_volume = dumb_whale_buys_usd + dumb_whale_sells_usd
    
    # Net directional
    net_whale_buying = (smart_whale_buys_usd + dumb_whale_buys_usd) - (smart_whale_sells_usd + dumb_whale_sells_usd)
    
    return {
        'classification': 'WHALE_ACTIVITY',
        'smart_buys': smart_whale_buys_usd,
        'dumb_buys': dumb_whale_buys_usd,
        'smart_sells': smart_whale_sells_usd,
        'dumb_sells': dumb_whale_sells_usd,
        'total_volume': total_whale_volume,
        'net_direction': 'BUYING' if net_whale_buying > 0 else 'SELLING',
        'net_amount_usd': abs(net_whale_buying),
        'smart_volume': smart_volume,
        'dumb_volume': dumb_volume
    }


def analyze_whale_timing(
    symbol_check: str,
    whale_execution: dict,
    symbol_history: Dict[str, deque]
) -> dict:
    """Analyze if whale is buying weakness (smart) or chasing strength (dumb)
    
    Fixed: Analyzes buy and sell timing separately, not just net direction.
    Weights score by volume to handle mixed behavior (smart buys + dumb sells).
    
    Args:
        symbol_check: Symbol to analyze
        whale_execution: Output from analyze_whale_execution_style()
        symbol_history: Dictionary of symbol -> deque of price snapshots
    
    Returns:
        dict with timing_class, score_adjustment, buy_timing, sell_timing
    """
    if whale_execution['classification'] == 'NO_WHALE_ACTIVITY':
        return {'timing_class': 'NONE', 'score_adjustment': 0}
    
    # Get price context
    if symbol_check not in symbol_history or len(symbol_history[symbol_check]) < 60:
        return {'timing_class': 'UNKNOWN', 'score_adjustment': 0}
    
    prices = [s['price'] for s in list(symbol_history[symbol_check])[-60:] if s.get('price', 0) > 0]
    if len(prices) < 60:
        return {'timing_class': 'UNKNOWN', 'score_adjustment': 0}
    
    # 5min and 1h price changes
    price_5min_ago = prices[-5]
    price_1h_ago = prices[0]
    current_price = prices[-1]
    
    price_change_5min = ((current_price - price_5min_ago) / price_5min_ago) * 100
    price_change_1h = ((current_price - price_1h_ago) / price_1h_ago) * 100
    
    # Analyze BUYS separately
    buy_score = 0
    buy_class = 'NEUTRAL'
    total_buys = whale_execution['smart_buys'] + whale_execution['dumb_buys']
    
    if total_buys > 0:
        if price_change_5min < -1.5 and price_change_1h < -3:
            # Buying during dip = smart
            buy_score = +25
            buy_class = 'SMART_DIP_BUY'
        elif price_change_5min > 2.5 and price_change_1h > 5:
            # Buying during pump = dumb
            buy_score = -25
            buy_class = 'DUMB_FOMO_BUY'
    
    # Analyze SELLS separately
    sell_score = 0
    sell_class = 'NEUTRAL'
    total_sells = whale_execution['smart_sells'] + whale_execution['dumb_sells']
    
    if total_sells > 0:
        if price_change_5min > 1.5 and price_change_1h > 3:
            # Selling during pump = smart
            sell_score = +25
            sell_class = 'SMART_TOP_SELL'
        elif price_change_5min < -2.5 and price_change_1h < -5:
            # Selling during dump = dumb
            sell_score = -25
            sell_class = 'DUMB_PANIC_SELL'
    
    # Weight by volume
    total_volume = total_buys + total_sells
    if total_volume == 0:
        return {'timing_class': 'UNKNOWN', 'score_adjustment': 0}
    
    weighted_score = (
        (buy_score * total_buys / total_volume) +
        (sell_score * total_sells / total_volume)
    )
    
    # Determine final classification
    if abs(buy_score) > abs(sell_score) and total_buys > total_sells * 1.5:
        # Buy timing dominates (>60% of volume)
        final_class = buy_class
    elif abs(sell_score) > abs(buy_score) and total_sells > total_buys * 1.5:
        # Sell timing dominates (>60% of volume)
        final_class = sell_class
    elif buy_class == sell_class:
        # Both agree
        final_class = buy_class
    else:
        # Mixed signals (e.g., smart buys + dumb sells)
        final_class = f'MIXED ({buy_class}/{sell_class})'
    
    return {
        'timing_class': final_class,
        'score_adjustment': int(weighted_score),
        'buy_timing': buy_class,
        'sell_timing': sell_class,
        'buy_score': buy_score,
        'sell_score': sell_score
    }


def analyze_cross_market_whale(
    symbol_check: str,
    perp_cvd: dict,
    spot_cvd: dict,
    premium: float,
    spot_symbols: set
) -> dict:
    """Check if whale is coordinating perp + spot (smart arb) or just trading perp (dumb)
    
    Args:
        symbol_check: Symbol to analyze
        perp_cvd: Perpetual market CVD data
        spot_cvd: Spot market CVD data
        premium: Perpetual premium (mark - index) / index * 100
        spot_symbols: Set of symbols with spot markets
    
    Returns:
        dict with pattern, score_adjustment
    """
    if symbol_check not in spot_symbols:
        return {'pattern': 'NO_SPOT_MARKET', 'score_adjustment': 0}
    
    if not perp_cvd or not spot_cvd:
        return {'pattern': 'NO_DATA', 'score_adjustment': 0}
    
    perp_delta_5m = perp_cvd.get('delta_5m', 0)
    spot_delta_5m = spot_cvd.get('delta_5m', 0)
    
    if abs(perp_delta_5m) < 10000 or abs(spot_delta_5m) < 10000:
        return {'pattern': 'LOW_VOLUME', 'score_adjustment': 0}
    
    # Pattern 1: Basis arbitrage (smart institutional)
    if premium > 2.0:  # Perp expensive
        if perp_delta_5m < 0 and spot_delta_5m > 0:
            # Shorting expensive perp, buying cheap spot = smart arb
            return {'pattern': 'BASIS_ARBITRAGE', 'score_adjustment': +15}
        elif perp_delta_5m > 0:
            # Buying expensive perp = dumb (overpaying)
            return {'pattern': 'OVERPAYING', 'score_adjustment': -15}
    
    if premium < -2.0:  # Perp cheap
        if perp_delta_5m > 0 and spot_delta_5m < 0:
            # Buying cheap perp, selling expensive spot = smart arb
            return {'pattern': 'DISCOUNT_ACCUMULATION', 'score_adjustment': +15}
        elif perp_delta_5m < 0:
            # Selling cheap perp = dumb (panic dumping at discount)
            return {'pattern': 'PANIC_DUMPING', 'score_adjustment': -15}
    
    return {'pattern': 'NEUTRAL', 'score_adjustment': 0}


def calculate_whale_intelligence_score(
    symbol_check: str,
    perp_cvd: dict,
    spot_cvd: dict,
    premium: float,
    data: dict,
    whale_trade_history: Dict[str, deque],
    symbol_history: Dict[str, deque],
    spot_symbols: set,
    current_time: datetime = None
) -> dict:
    """Master function: Calculate whale intelligence score (0-100)
    
    50 = neutral (no whale activity or mixed signals)
    >70 = smart money (follow)
    <30 = dumb money (fade)
    Args:
        symbol_check: Symbol to analyze
        perp_cvd: Perpetual market CVD data
        spot_cvd: Spot market CVD data
        premium: Perpetual premium percentage
        data: Current market data (needs 'price' key)
        whale_trade_history: Dictionary of symbol -> deque of trades
        symbol_history: Dictionary of symbol -> deque of price snapshots
        spot_symbols: Set of symbols with spot markets
        current_time: Current time (for testing, defaults to now)
    
    Returns:
        dict with score, classification, action, confidence, message, breakdown
    """
    if current_time is None:
        current_time = datetime.now()
    
    # Get whale threshold for this symbol
    whale_threshold = calculate_whale_threshold(whale_trade_history, symbol_check)
    
    if symbol_check not in whale_trade_history or len(whale_trade_history[symbol_check]) < 10:
        return {
            'score': 50,
            'classification': 'NO_DATA',
            'action': 'IGNORE',
            'confidence': 'NONE',
            'message': ''
        }
    
    trades_15min = list(whale_trade_history[symbol_check])[-900:]  # Last 900 trades
    current_price = data['price']
    
    # Dimension 1: Execution style (passive vs aggressive)
    execution = analyze_whale_execution_style(trades_15min, whale_threshold, current_price)
    
    if execution['classification'] == 'NO_WHALE_ACTIVITY':
        return {
            'score': 50,
            'classification': 'NO_WHALE_ACTIVITY',
            'action': 'IGNORE',
            'confidence': 'NONE',
            'message': '',
            'repetitive_pattern': {'detected': False, 'repetition_score': 0}
        }
    
    # Dimension 0: Repetitive order pattern (coordinated accumulation)
    repetitive_pattern = detect_repetitive_whale_orders(
        whale_trade_history, symbol_check, whale_threshold,
        lookback_hours=2.0, current_time=current_time
    )
    
    # Start with neutral score
    score = 50
    breakdown = []
    
    # Factor 1: Smart vs dumb volume ratio
    total_volume = execution['smart_volume'] + execution['dumb_volume']
    if total_volume > 0:
        smart_ratio = execution['smart_volume'] / total_volume
        score += (smart_ratio - 0.5) * 40  # ±20 points based on smart ratio
        breakdown.append(f"execution ({smart_ratio:.0%} smart)")
    
    # Factor 2: Timing (buying dips vs chasing pumps)
    timing = analyze_whale_timing(symbol_check, execution, symbol_history)
    score += timing['score_adjustment']
    if timing['timing_class'] != 'NONE' and timing['timing_class'] != 'UNKNOWN':
        breakdown.append(f"timing ({timing['timing_class']})")
    
    # Factor 3: Cross-market coordination
    cross_market = analyze_cross_market_whale(symbol_check, perp_cvd, spot_cvd, premium, spot_symbols)
    score += cross_market['score_adjustment']
    if cross_market['pattern'] not in ['NO_SPOT_MARKET', 'NO_DATA', 'LOW_VOLUME', 'NEUTRAL']:
        breakdown.append(f"arb ({cross_market['pattern']})")
    
    # Factor 4: Repetitive order pattern (coordinated accumulation)
    # Override DUMB classification if high repetition detected
    if repetitive_pattern['detected']:
        breakdown.append(f"repetitive ({repetitive_pattern['repetition_score']:.0f}%)")
        
        # Override dumb timing if coordinated accumulation pattern detected
        if score < 31 and repetitive_pattern['repetition_score'] >= 60:
            old_score = score
            score = 95  # Push to smart territory
            logger.info(f"Whale {symbol_check}: Repetitive pattern override - score {old_score:.0f}→{score:.0f} (coordinated accumulation detected)")
    
    # Clamp to 0-100
    score = max(0, min(100, score))
    
    # Classify and determine action
    if score >= 70:
        classification = 'SMART_MONEY'
        action = 'FOLLOW'
        confidence = 'HIGH'
    elif score >= 55:
        classification = 'LIKELY_SMART'
        action = 'FOLLOW'
        confidence = 'MEDIUM'
    elif score <= 30:
        classification = 'DUMB_MONEY'
        action = 'FADE'
        confidence = 'HIGH'
    elif score <= 45:
        classification = 'LIKELY_DUMB'
        action = 'FADE'
        confidence = 'MEDIUM'
    else:
        classification = 'NEUTRAL'
        action = 'IGNORE'
        confidence = 'LOW'
    
    # Build message
    net_direction = execution['net_direction']
    net_amount_k = execution['net_amount_usd'] / 1000
    
    if score >= 70 or score <= 30:
        # Only show message for extreme scores
        emoji = "🐋" if score >= 70 else "🐟"
        action_text = classification.replace('_', ' ')
        message = f"{emoji} Whale Flow: {action_text} {net_direction} (score {score:.0f}, ${net_amount_k:.0f}K) - {', '.join(breakdown) if breakdown else 'mixed signals'}"
    else:
        message = ""  # Don't show for neutral scores
    
    return {
        'score': score,
        'classification': classification,
        'action': action,
        'confidence': confidence,
        'message': message,
        'breakdown': breakdown,
        'whale_threshold': whale_threshold,
        'execution': execution,
        'timing': timing,
        'cross_market': cross_market,
        'repetitive_pattern': repetitive_pattern
    }
