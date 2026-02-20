"""Liquidity absorption and market microstructure analysis"""
import logging
from datetime import datetime, timedelta
from collections import deque
from typing import Dict, Optional
from src.core import cache

logger = logging.getLogger(__name__)

# Reference cache state
liquidity_levels = cache.liquidity_levels
absorption_events = cache.absorption_events
order_book_snapshots = cache.order_book_snapshots
symbol_history = cache.symbol_history


def calculate_liquidity_threshold(symbol_check: str) -> float:
    """Calculate dynamic notable liquidity threshold per symbol (90th percentile of order sizes)
    
    Returns USD value threshold - orders above this are tracked as "notable"
    """
    if symbol_check not in order_book_snapshots or len(order_book_snapshots[symbol_check]) < 3:
        # Not enough data, use conservative default
        return 20000.0  # $20K default
    
    # Get all order sizes from recent snapshots (last 1 hour)
    order_sizes_usd = []
    for snapshot in order_book_snapshots[symbol_check]:
        bids = snapshot.get('bids', [])
        asks = snapshot.get('asks', [])
        
        for price_str, qty_str in bids + asks:
            try:
                price = float(price_str)
                qty = float(qty_str)
                size_usd = price * qty
                order_sizes_usd.append(size_usd)
            except (ValueError, TypeError):
                continue
    
    if not order_sizes_usd or len(order_sizes_usd) < 50:
        return 20000.0
    
    # 90th percentile = notable threshold (capture top 10% of orders)
    sorted_sizes = sorted(order_sizes_usd)
    percentile_90_idx = int(len(sorted_sizes) * 0.90)
    threshold = sorted_sizes[percentile_90_idx]
    
    # Floor at $5K, ceiling at $2,000K
    return max(5000.0, min(2000000.0, threshold))


def calculate_price_proximity_threshold(symbol_check: str, current_price: float) -> float:
    """Calculate dynamic price proximity threshold (1.5x ATR)
    
    Returns percentage distance from current price to consider "near"
    """
    # Calculate 14-period ATR from recent 1min data
    if symbol_check not in symbol_history or len(symbol_history[symbol_check]) < 15:
        return 0.8  # Default 0.8% if not enough data
    
    snapshots = list(symbol_history[symbol_check])[-15:]
    prices = [s.get('price', 0) for s in snapshots if s.get('price', 0) > 0]
    
    if len(prices) < 15:
        return 0.8
    
    # Calculate true ranges
    true_ranges = []
    for i in range(1, len(prices)):
            high = prices[i]
            low = prices[i]
            prev_close = prices[i-1]
            
            tr = max(
                high - low,
                abs(high - prev_close),
                abs(low - prev_close)
            )
            true_ranges.append(tr)
    
    if not true_ranges:
        return 0.8
    
    atr = sum(true_ranges) / len(true_ranges)
    atr_pct = (atr / current_price) * 100 if current_price > 0 else 0.8
    
    # Return 1.5x ATR (with floor at 0.3%, ceiling at 5.0%)
    proximity_threshold = atr_pct * 1.5
    return max(0.3, min(5.0, proximity_threshold))


def track_liquidity_absorption(symbol_check: str, current_price: float, order_book_data: dict, market_type: str = 'perp'):
    """Track order book levels and classify absorption patterns (OBSERVATIONAL)
    
    States:
    - ACTIVE: Level exists and hasn't been tested
    - ABSORBED: Volume hit level, order stayed (real support/resistance)
    - PULLED: Order disappeared before testing (spoofing)
    - BROKEN: Volume hit level, order filled, price continued (breakthrough)
    
    Args:
        symbol_check: Symbol to track
        current_price: Current price
        order_book_data: Order book with bids/asks
        market_type: 'perp' or 'spot'
    
    Does NOT affect alert confidence or skip logic - purely observational
    """
    if symbol_check not in liquidity_levels:
        liquidity_levels[symbol_check] = deque(maxlen=50)
    if symbol_check not in absorption_events:
        absorption_events[symbol_check] = deque(maxlen=100)
    
    current_time = datetime.now()
    liquidity_threshold = calculate_liquidity_threshold(symbol_check)
    proximity_threshold_pct = calculate_price_proximity_threshold(symbol_check, current_price)
    
    # Extract current order book levels
    bids = order_book_data.get('bids', [])
    asks = order_book_data.get('asks', [])
    
    current_levels = {}  # {price: {side, size_usd, ...}}
    
    for price_str, qty_str in bids:
        try:
            price = float(price_str)
            qty = float(qty_str)
            size_usd = price * qty
            
            # Only track notable levels near current price
            distance_pct = abs((price - current_price) / current_price * 100)
            if size_usd >= liquidity_threshold and distance_pct <= proximity_threshold_pct:
                current_levels[price] = {
                    'side': 'bid',
                    'size_usd': size_usd,
                    'qty': qty,
                    'market': market_type
                }
        except (ValueError, TypeError):
            continue
    
    for price_str, qty_str in asks:
        try:
            price = float(price_str)
            qty = float(qty_str)
            size_usd = price * qty
            
            distance_pct = abs((price - current_price) / current_price * 100)
            if size_usd >= liquidity_threshold and distance_pct <= proximity_threshold_pct:
                current_levels[price] = {
                    'side': 'ask',
                    'size_usd': size_usd,
                    'qty': qty,
                    'market': market_type
                }
        except (ValueError, TypeError):
            continue
    
    # Update existing levels and detect state changes
    existing_levels = list(liquidity_levels[symbol_check])
    updated_levels = []
    
    for level in existing_levels:
        level_price = level['price']
        level_side = level['side']
        level_state = level['state']
        level_market = level.get('market', 'perp')
        
        # Check if level still exists in order book
        still_exists = (level_price in current_levels and 
                       current_levels[level_price]['side'] == level_side and
                       current_levels[level_price].get('market', 'perp') == level_market)
        
        # Check if price tested this level
        tested = False
        if level_side == 'bid':
            tested = current_price <= level_price * 1.001
        else:  # ask
            tested = current_price >= level_price * 0.999
        
        if level_state == 'ACTIVE':
            if tested and still_exists:
                # ABSORBED
                level['state'] = 'ABSORBED'
                level['tested_volume_usd'] = level.get('tested_volume_usd', 0) + 10000
                level['last_updated'] = current_time
                
                absorption_events[symbol_check].append({
                    'timestamp': current_time,
                    'event_type': 'ABSORBED',
                    'price': level_price,
                    'side': level_side,
                    'market': level_market,
                    'size_usd': level['size_usd'],
                    'distance_pct': abs((level_price - current_price) / current_price * 100)
                })
                
                logger.info(f"{symbol_check}: Liquidity ABSORBED at ${level_price:.6f} ({level_side}, ${level['size_usd']:,.0f})")
                updated_levels.append(level)
                
            elif tested and not still_exists:
                # BROKEN
                level['state'] = 'BROKEN'
                level['last_updated'] = current_time
                
                absorption_events[symbol_check].append({
                    'timestamp': current_time,
                    'event_type': 'BROKEN',
                    'price': level_price,
                    'side': level_side,
                    'market': level_market,
                    'size_usd': level['size_usd'],
                    'distance_pct': 0
                })
                
                #logger.info(f"{symbol_check}: Liquidity BROKEN at ${level_price:.6f} ({level_side}, ${level['size_usd']:,.0f})")
                updated_levels.append(level)
            elif not tested and not still_exists:
                # PULLED
                level['state'] = 'PULLED'
                level['last_updated'] = current_time
                
                absorption_events[symbol_check].append({
                    'timestamp': current_time,
                    'event_type': 'PULLED',
                    'price': level_price,
                    'side': level_side,
                    'market': level_market,
                    'size_usd': level['size_usd'],
                    'distance_pct': abs((level_price - current_price) / current_price * 100)
                })
                
                #logger.info(f"{symbol_check}: Liquidity PULLED at ${level_price:.6f} ({level_side}, ${level['size_usd']:,.0f})")
                updated_levels.append(level)
                
            elif still_exists:
                # Still active
                current_size = current_levels[level_price]['size_usd']
                if abs(current_size - level['size_usd']) / level['size_usd'] > 0.2:
                    level['size_usd'] = current_size
                    level['last_updated'] = current_time
                updated_levels.append(level)
        
        elif level_state in ['ABSORBED', 'PULLED', 'BROKEN']:
            # Keep completed events for 5 minutes
            age_minutes = (current_time - level['last_updated']).total_seconds() / 60
            if age_minutes < 5:
                updated_levels.append(level)
    
    # Add new levels
    existing_prices_markets = {(level['price'], level.get('market', 'perp')) for level in updated_levels if level['state'] == 'ACTIVE'}
    for price, level_data in current_levels.items():
        if (price, level_data.get('market', 'perp')) not in existing_prices_markets:
            new_level = {
                'price': price,
                'side': level_data['side'],
                'market': level_data.get('market', 'perp'),
                'size_usd': level_data['size_usd'],
                'state': 'ACTIVE',
                'tested_volume_usd': 0,
                'first_seen': current_time,
                'last_updated': current_time
            }
            updated_levels.append(new_level)
    
    # Update tracked levels
    liquidity_levels[symbol_check].clear()
    for level in updated_levels:
        liquidity_levels[symbol_check].append(level)


def get_absorption_context(symbol_check: str, current_price: float) -> str:
    """Generate observational absorption context line for alerts
    
    Returns formatted string with absorption patterns near current price
    """
    if symbol_check not in liquidity_levels or not liquidity_levels[symbol_check]:
        return ""
    
    proximity_threshold = 5.0
    
    perp_absorbed_bids = []
    perp_absorbed_asks = []
    perp_pulled_bids = []
    perp_pulled_asks = []
    spot_absorbed_bids = []
    spot_absorbed_asks = []
    spot_pulled_bids = []
    spot_pulled_asks = []
    
    for level in liquidity_levels[symbol_check]:
        distance_pct = ((level['price'] - current_price) / current_price * 100)
        if abs(distance_pct) > proximity_threshold:
            continue
        
        state = level['state']
        side = level['side']
        market = level.get('market', 'perp')
        
        if state == 'ABSORBED':
            if market == 'perp':
                if side == 'bid':
                    perp_absorbed_bids.append((level['price'], level['size_usd'], distance_pct))
                else:
                    perp_absorbed_asks.append((level['price'], level['size_usd'], distance_pct))
            else:
                if side == 'bid':
                    spot_absorbed_bids.append((level['price'], level['size_usd'], distance_pct))
                else:
                    spot_absorbed_asks.append((level['price'], level['size_usd'], distance_pct))
        elif state == 'PULLED':
            if market == 'perp':
                if side == 'bid':
                    perp_pulled_bids.append((level['price'], level['size_usd'], distance_pct))
                else:
                    perp_pulled_asks.append((level['price'], level['size_usd'], distance_pct))
            else:
                if side == 'bid':
                    spot_pulled_bids.append((level['price'], level['size_usd'], distance_pct))
                else:
                    spot_pulled_asks.append((level['price'], level['size_usd'], distance_pct))
    
    perp_parts = []
    spot_parts = []
    
    if perp_absorbed_bids:
        count = len(perp_absorbed_bids)
        total_size = sum(s for _, s, _ in perp_absorbed_bids)
        avg_dist = sum(abs(d) for _, _, d in perp_absorbed_bids) / count
        perp_parts.append(f"{count} bids absorbed ${total_size/1000:.0f}K ({avg_dist:.1f}% below)")
    
    if perp_absorbed_asks:
        count = len(perp_absorbed_asks)
        total_size = sum(s for _, s, _ in perp_absorbed_asks)
        avg_dist = sum(abs(d) for _, _, d in perp_absorbed_asks) / count
        perp_parts.append(f"{count} asks absorbed ${total_size/1000:.0f}K ({avg_dist:.1f}% above)")
    
    if perp_pulled_bids:
        count = len(perp_pulled_bids)
        avg_dist = sum(abs(d) for _, _, d in perp_pulled_bids) / count
        perp_parts.append(f"{count} bids pulled ({avg_dist:.1f}% below)")
    
    if perp_pulled_asks:
        count = len(perp_pulled_asks)
        avg_dist = sum(abs(d) for _, _, d in perp_pulled_asks) / count
        perp_parts.append(f"{count} asks pulled ({avg_dist:.1f}% above)")
    
    if spot_absorbed_bids:
        count = len(spot_absorbed_bids)
        total_size = sum(s for _, s, _ in spot_absorbed_bids)
        avg_dist = sum(abs(d) for _, _, d in spot_absorbed_bids) / count
        spot_parts.append(f"{count} bids absorbed ${total_size/1000:.0f}K ({avg_dist:.1f}% below)")
    
    if spot_absorbed_asks:
        count = len(spot_absorbed_asks)
        total_size = sum(s for _, s, _ in spot_absorbed_asks)
        avg_dist = sum(abs(d) for _, _, d in spot_absorbed_asks) / count
        spot_parts.append(f"{count} asks absorbed ${total_size/1000:.0f}K ({avg_dist:.1f}% above)")
    
    if not perp_parts and not spot_parts:
        return ""
    
    result = "📊 LIQUIDITY: "
    if perp_parts:
        result += f"Perp [{' | '.join(perp_parts)}]"
    if perp_parts and spot_parts:
        result += " | "
    if spot_parts:
        result += f"Spot [{' | '.join(spot_parts)}]"
    
    return result + "\n"


def detect_extreme_absorption(symbol_check: str, current_price: float) -> dict:
    """Detect absorption of top 1% order sizes (99th percentile)
    
    Returns dict with absorption details if extreme event detected in last 5 minutes
    """
    if symbol_check not in absorption_events or not absorption_events[symbol_check]:
        return None
    
    if symbol_check not in order_book_snapshots or len(order_book_snapshots[symbol_check]) < 5:
        return None
    
    order_sizes_usd = []
    for snapshot in order_book_snapshots[symbol_check]:
        bids = snapshot.get('bids', [])
        asks = snapshot.get('asks', [])
        
        for price_str, qty_str in bids + asks:
            try:
                price = float(price_str)
                qty = float(qty_str)
                size_usd = price * qty
                if size_usd > 0:
                    order_sizes_usd.append(size_usd)
            except (ValueError, TypeError):
                continue
    
    if len(order_sizes_usd) < 100:
        return None
    
    sorted_sizes = sorted(order_sizes_usd)
    percentile_99_idx = int(len(sorted_sizes) * 0.99)
    threshold_99 = sorted_sizes[percentile_99_idx]
    
    current_time = datetime.now()
    window_start = current_time - timedelta(minutes=5)
    
    extreme_absorptions = []
    for event in absorption_events[symbol_check]:
        if event.get('timestamp', datetime.min) >= window_start and event['event_type'] == 'ABSORBED':
            if event['size_usd'] >= threshold_99:
                extreme_absorptions.append(event)
    
    if not extreme_absorptions:
        return None
    
    return {
        'count': len(extreme_absorptions),
        'total_size_usd': sum(e['size_usd'] for e in extreme_absorptions),
        'threshold_99': threshold_99,
        'events': extreme_absorptions
    }

