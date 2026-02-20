"""Stop loss calculation strategies for different market conditions"""
from typing import Optional

from src.core import cache

def calculate_atr_stop_loss(symbol: str, entry_price: float, multiplier: float = 1.5, period: int = 21) -> Optional[dict]:
    """Calculate stop loss using ATR (Average True Range)"""
    
    if symbol not in cache.symbol_history or len(cache.symbol_history[symbol]) < period:
        return None
    
    recent = list(cache.symbol_history[symbol])[-period:]
    
    true_ranges = []
    for i in range(1, len(recent)):
        current_price = recent[i]['price']
        high = current_price * 1.001
        low = current_price * 0.999
        prev_close = recent[i-1]['price']
        
        tr = max(
            high - low,
            abs(high - prev_close),
            abs(low - prev_close)
        )
        true_ranges.append(tr)
    
    atr = sum(true_ranges) / len(true_ranges)
    stop_loss = entry_price - (atr * multiplier)
    stop_distance_pct = ((entry_price - stop_loss) / entry_price) * 100
    
    return {
        'stop_loss': stop_loss,
        'stop_distance_pct': stop_distance_pct,
        'atr_value': atr,
        'multiplier': multiplier,
        'method': f'{period}-period ATR'
    }



