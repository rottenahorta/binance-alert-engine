"""Aggression Switch Strategy

Interprets CVD (Cumulative Volume Delta) flow changes as buyer/seller
aggression switches and detects market indecision patterns.

Builds on the framework's raw CVD delta features by classifying
net flow direction and tracking transitions over configurable windows.
"""

from datetime import datetime, timedelta

def interpret_cvd_flow_as_aggression(cvd_delta_5m: float) -> str:
    """Classify CVD flow direction as buyer or seller aggression.
    
    Positive CVD delta indicates net buying pressure (taker buys > taker sells).
    Negative CVD delta indicates net selling pressure.
    
    Args:
        cvd_delta_5m: 5-minute CVD delta from the framework
    
    Returns:
        str: "BUYER AGGRESSION", "SELLER AGGRESSION", or "NEUTRAL"
    """
    if cvd_delta_5m > 0:
        return "BUYER AGGRESSION"
    elif cvd_delta_5m < 0:
        return "SELLER AGGRESSION"
    else:
        return "NEUTRAL"


def detect_aggression_switches(symbol: str, current_aggression: str, 
                               aggression_history: dict, window_minutes: int = 90) -> dict:
    """Detect rapid aggression direction switches within a time window.
    
    Frequent BUYER↔SELLER transitions may indicate indecision and choppy
    market conditions, useful for filtering low-conviction setups.
    
    Args:
        symbol: Trading pair
        current_aggression: Current aggression label
        aggression_history: Historical aggression labels with timestamps
        window_minutes: Lookback window for switch counting (default: 90)
    
    Returns:
        dict with switch count and market condition interpretation
    """
    if symbol not in aggression_history:
        aggression_history[symbol] = []
    
    # Store current aggression with timestamp
    aggression_history[symbol].append({
        'aggression': current_aggression,
        'timestamp': datetime.now()
    })
    
    # Clean old entries (beyond window)
    cutoff = datetime.now() - timedelta(minutes=window_minutes)
    aggression_history[symbol] = [
        entry for entry in aggression_history[symbol]
        if entry['timestamp'] >= cutoff
    ]
    
    # Count switches (BUYER→SELLER or SELLER→BUYER transitions)
    switches = 0
    recent_entries = aggression_history[symbol]
    
    for i in range(1, len(recent_entries)):
        prev_agg = recent_entries[i-1]['aggression']
        curr_agg = recent_entries[i]['aggression']
        
        if prev_agg != curr_agg and prev_agg != "NEUTRAL" and curr_agg != "NEUTRAL":
            switches += 1
    
    # Configurable thresholds for chop detection
    if switches >= 3:
        interpretation = "HIGH_CHOP"  # 3+ switches = choppy, low-conviction environment
    elif switches >= 2:
        interpretation = "MODERATE_INDECISION"
    else:
        interpretation = "TRENDING"
    
    return {
        'switch_count': switches,
        'interpretation': interpretation,
        'window_minutes': window_minutes
    }


def check_fomo_invalidation(symbol: str, current_aggression: str, 
                             conviction_pct: float, aggression_history: dict) -> dict:
    """Check for FOMO invalidation pattern.
    
    Pattern: High BUYER conviction spike followed by a rapid switch to SELLER
    aggression within a short window suggests a FOMO top and invalidates
    the preceding LONG signal.
    
    Args:
        symbol: Trading pair
        current_aggression: Current aggression label
        conviction_pct: CVD conviction percentage (framework feature)
        aggression_history: Aggression history dict
    
    Returns:
        dict with 'should_invalidate' (bool) and 'reason' (str)
    """
    # FOMO detection thresholds (configurable)
    FOMO_CONVICTION_THRESHOLD = 25.0
    INVALIDATION_WINDOW_MINUTES = 15
    
    if symbol not in aggression_history:
        return {'should_invalidate': False}
    
    recent_entries = aggression_history[symbol]
    
    # Check if there was a recent BUYER conviction spike
    for entry in reversed(recent_entries):
        time_since = (datetime.now() - entry['timestamp']).total_seconds() / 60
        
        if time_since > INVALIDATION_WINDOW_MINUTES:
            break
        
        # Found recent BUYER spike with high conviction
        if (entry['aggression'] == "BUYER AGGRESSION" and 
            entry.get('conviction_pct', 0) > FOMO_CONVICTION_THRESHOLD):
            
            # Now check if switched to SELLER
            if current_aggression == "SELLER AGGRESSION":
                return {
                    'should_invalidate': True,
                    'reason': f'FOMO invalidation: BUYER {entry["conviction_pct"]:.1f}% → SELLER switch in {time_since:.0f}min',
                    'original_conviction': entry['conviction_pct'],
                    'time_elapsed_min': time_since
                }
    
    return {'should_invalidate': False}


# Example usage in alert engine
"""
# Get raw CVD data from framework
cvd_metrics = framework.get_cvd_metrics(symbol)
cvd_delta_5m = cvd_metrics['delta_5m']

# Apply aggression interpretation
current_aggression = interpret_cvd_flow_as_aggression(cvd_delta_5m)

# Check for switch pattern
switch_result = detect_aggression_switches(symbol, current_aggression, aggression_history)

if switch_result['interpretation'] == 'HIGH_CHOP':
    # Reduce confidence in choppy markets
    confidence = 'LOW'
"""
