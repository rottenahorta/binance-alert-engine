"""Late Entry Detection Filter

Risk management strategy that tracks conviction escalation over time.
When conviction spikes significantly above recent levels, it may indicate
late-stage momentum where the move is already extended.

Uses the framework's CVD conviction feature with configurable thresholds.
"""

from datetime import datetime, timedelta

def detect_late_entry(symbol: str, current_conviction: float, 
                      conviction_history: dict, window_hours: int = 2) -> dict:
    """Detect late entry risk based on conviction escalation.
    
    If current conviction is significantly higher than the recent baseline,
    the move may be extended and new entries carry elevated risk.
    
    Args:
        symbol: Trading pair
        current_conviction: Current CVD conviction % (framework feature)
        conviction_history: Historical conviction tracking
        window_hours: Lookback window (default: 2 hours)
    
    Returns:
        dict with 'is_late_entry' (bool), 'conviction_ratio' (float), 'risk_level' (str)
    """
    # Configurable: 2x conviction increase flags late entry risk
    LATE_ENTRY_MULTIPLIER = 2.0
    
    if symbol not in conviction_history:
        # No history yet, store current conviction
        conviction_history[symbol] = {
            'conviction': current_conviction,
            'timestamp': datetime.now()
        }
        return {'is_late_entry': False, 'conviction_ratio': 1.0}
    
    # Get previous conviction from history
    prev_data = conviction_history[symbol]
    prev_conviction = prev_data['conviction'] if isinstance(prev_data, dict) else prev_data
    prev_timestamp = prev_data['timestamp'] if isinstance(prev_data, dict) else datetime.now()
    
    # Check if within time window
    time_diff_hours = (datetime.now() - prev_timestamp).total_seconds() / 3600
    
    if time_diff_hours > window_hours:
        # Outside window, reset history
        conviction_history[symbol] = {
            'conviction': current_conviction,
            'timestamp': datetime.now()
        }
        return {'is_late_entry': False, 'conviction_ratio': 1.0}
    
    # Calculate conviction ratio
    if prev_conviction > 0:
        conviction_ratio = current_conviction / prev_conviction
    else:
        conviction_ratio = 1.0
    
    # Risk tier classification
    is_late_entry = conviction_ratio >= LATE_ENTRY_MULTIPLIER
    
    if conviction_ratio >= 3.0:
        risk_level = "EXTREME"  # 3x+ conviction spike
    elif conviction_ratio >= LATE_ENTRY_MULTIPLIER:
        risk_level = "HIGH"  # 2-3x conviction spike
    elif conviction_ratio >= 1.5:
        risk_level = "MODERATE"
    else:
        risk_level = "LOW"
    
    # Update history
    conviction_history[symbol] = {
        'conviction': current_conviction,
        'timestamp': datetime.now()
    }
    
    return {
        'is_late_entry': is_late_entry,
        'conviction_ratio': conviction_ratio,
        'risk_level': risk_level,
        'prev_conviction': prev_conviction,
        'current_conviction': current_conviction,
        'time_diff_hours': time_diff_hours
    }


def apply_late_entry_risk_adjustment(base_confidence: str, late_entry_result: dict) -> str:
    """Adjust confidence tier based on late entry risk.
    
    Rules:
    - HIGH risk: Downgrade confidence by 1 tier
    - EXTREME risk: Downgrade confidence by 2 tiers
    
    Args:
        base_confidence: Base confidence level ('HIGH', 'MEDIUM', 'LOW')
        late_entry_result: Result from detect_late_entry()
    
    Returns:
        Adjusted confidence level
    """
    if not late_entry_result['is_late_entry']:
        return base_confidence
    
    risk_level = late_entry_result['risk_level']
    
    # Downgrade rules by tier
    if risk_level == "EXTREME":
        # Downgrade by 2 tiers
        if base_confidence == 'HIGH':
            return 'LOW'
        elif base_confidence == 'MEDIUM':
            return 'LOW'
        else:
            return 'LOW'
    
    elif risk_level == "HIGH":
        # Downgrade by 1 tier
        if base_confidence == 'HIGH':
            return 'MEDIUM'
        elif base_confidence == 'MEDIUM':
            return 'LOW'
        else:
            return 'LOW'
    
    return base_confidence


# Example usage
"""
# Get objective CVD conviction from framework
cvd_metrics = framework.get_cvd_metrics(symbol)
conviction_pct = cvd_metrics['conviction_pct']  # 0-100% scale

# Apply personal late entry interpretation
late_entry_result = detect_late_entry(symbol, conviction_pct, conviction_history)

if late_entry_result['is_late_entry']:
    print(f"Late entry detected: {late_entry_result['conviction_ratio']:.1f}x conviction increase")
    print(f"Risk level: {late_entry_result['risk_level']}")
    
    # Apply personal confidence adjustment
    adjusted_confidence = apply_late_entry_risk_adjustment('HIGH', late_entry_result)
    print(f"Confidence downgraded: HIGH → {adjusted_confidence}")
"""
