"""Failed Breakout Pattern Strategy

Detects pump-and-reversal patterns where price surges above a configurable
threshold then reverts below the alert entry price within a time window.

Uses the framework's price data and alert history to identify failed breakouts
that may signal mean-reversion or fade opportunities.
"""

from datetime import datetime, timedelta

def check_failed_breakout(symbol: str, current_price: float, alert_history: dict, 
                          tracking_dict: dict, window_hours: int = 8) -> dict:
    """Detect failed breakout patterns (significant pump followed by reversal).
    
    Args:
        symbol: Trading pair
        current_price: Current market price
        alert_history: Historical alert data
        tracking_dict: Failed breakout tracking state
        window_hours: Tracking window (default: 8 hours)
    
    Returns:
        dict with 'detected' (bool) and 'details' (dict), or None
    """
    # Configurable thresholds
    PUMP_THRESHOLD_PCT = 5.0        # Minimum pump to qualify
    REVERSAL_WINDOW_MINUTES = 60    # Time window for reversal confirmation
    
    # Check if symbol has recent LONG alert
    if symbol not in alert_history:
        return None
    
    alert_data = alert_history[symbol]
    entry_price = alert_data.get('price')
    alert_time = alert_data.get('timestamp')
    alert_direction = alert_data.get('direction')
    
    if alert_direction != 'long' or not entry_price:
        return None
    
    # Calculate max gain% since alert
    highest_price = alert_data.get('highest_price', entry_price)
    if current_price > highest_price:
        highest_price = current_price
        alert_data['highest_price'] = highest_price
    
    max_gain_pct = ((highest_price - entry_price) / entry_price) * 100
    
    # Check for failed breakout pattern
    if max_gain_pct >= PUMP_THRESHOLD_PCT:
        # Price pumped >5% - check if reversed below entry
        if current_price < entry_price:
            # Calculate time since alert
            time_elapsed = (datetime.now() - alert_time).total_seconds() / 60
            
            if time_elapsed <= REVERSAL_WINDOW_MINUTES:
                return {
                    'detected': True,
                    'details': {
                        'max_gain_pct': max_gain_pct,
                        'entry_price': entry_price,
                        'highest_price': highest_price,
                        'current_price': current_price,
                        'time_elapsed_min': time_elapsed,
                        'pattern': f'Pumped {max_gain_pct:.1f}%, reversed below entry in {time_elapsed:.0f}min'
                    }
                }
    
    return None


def cleanup_failed_breakout_tracking(tracking_dict: dict, cutoff_hours: int = 24):
    """Remove tracking entries older than cutoff
    
    Args:
        tracking_dict: Failed breakout state dictionary
        cutoff_hours: Hours after which to expire entries
    """
    current_time = datetime.now()
    cutoff = timedelta(hours=cutoff_hours)
    
    expired = [sym for sym, data in tracking_dict.items() 
               if (current_time - data['timestamp']) > cutoff]
    
    for sym in expired:
        del tracking_dict[sym]
