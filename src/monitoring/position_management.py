"""Position management - check exits, monitor stops, monitor targets"""
import asyncio
import logging
from datetime import datetime
from typing import List, Optional

# Import core modules
from src.core import cache
from src.analytics import performance_analyzer
from src.alerts.delivery import send_alert_webhook
from src.storage.persistence import save_stop_loss_tracking

logger = logging.getLogger(__name__)

# Module-level references
stop_loss_tracking = cache.stop_loss_tracking
symbol_history = cache.symbol_history


async def check_exits_for_strategy():
    """Single entry point for all position exit monitoring.

    Per-cycle responsibilities:

    1. Track max_adverse_excursion (most-adverse price move from entry).
    2. Advance exit levels (50 % / 25 % / 25 %) and update current_stop
       in-place via _evaluate_exit_levels().
    3. Detect stop hits against current_stop (respects breakeven and
       trailing moves) and record analytics + fire webhook.
       - Positions with partial exits → update_outcome_scaled
       - Clean stops (no partials) → update_outcome('LOSS')
    """
    current_time = datetime.now()
    hit_count = 0

    for msg_id, track_data in list(stop_loss_tracking.items()):
        # Skip entries where monitoring has already ended
        if not track_data.get('active'):
            continue

        symbol = track_data['symbol']

        # Get current price
        if symbol not in symbol_history or not symbol_history[symbol]:
            continue

        current_price = symbol_history[symbol][-1].get('price', 0)
        if current_price == 0:
            continue

        # ── 1. Track max adverse excursion ───────────────────────────────
        entry_price = track_data['entry_price']
        if track_data['direction'] == 'long':
            excursion_pct = ((current_price - entry_price) / entry_price) * 100
        else:
            excursion_pct = ((entry_price - current_price) / entry_price) * 100

        if excursion_pct < track_data.get('max_adverse_excursion', 0):
            track_data['max_adverse_excursion'] = excursion_pct

        # ── 3 & 4. Scaling exits + stop detection (skip if already hit) ──
        if track_data.get('hit_time'):
            continue

        stop_hit_result = _evaluate_exit_levels(
            track_data=track_data,
            exit_percentages=[50, 25, 25],
            current_price=current_price,
            current_time=current_time,
        )

        if stop_hit_result:
            logger.info(
                f"🛑 {symbol} stop hit at ${current_price:.6f} "
                f"| weighted P&L: {stop_hit_result['weighted_pnl']:+.2f}%"
            )

            track_data['hit_time'] = current_time
            track_data['hit_price'] = current_price
            track_data['active'] = False
            track_data['weighted_pnl'] = stop_hit_result['weighted_pnl']
            hit_count += 1

            asyncio.create_task(send_alert_webhook({
                'webhook_type': 'stop_hit',
                'archive_message_id': msg_id,
                'symbol': symbol,
                'reason': 'stop_hit_scaled',
                'exit_price': current_price,
            }))

            alert_id = (
                track_data.get('analytics_alert_id')
                or f"{symbol}_{track_data['alert_type']}_{track_data['timestamp'].timestamp()}"
            )
            partial_exits = stop_hit_result['partial_exits']

            if partial_exits:
                # Position was partially scaled — record weighted outcome
                outcome = (
                    'WIN' if stop_hit_result['weighted_pnl'] > 0
                    else 'BREAKEVEN' if stop_hit_result['weighted_pnl'] == 0
                    else 'LOSS'
                )
                performance_analyzer.update_outcome_scaled(
                    alert_id=alert_id,
                    outcome=outcome,
                    exit_price=current_price,
                    exit_reason='stop_loss_scaled',
                    weighted_pnl_pct=stop_hit_result['weighted_pnl'],
                    partial_exits=partial_exits,
                    max_adverse=track_data.get('max_adverse_excursion', 0),
                )
            else:
                # Clean stop (no partials taken) → simple LOSS
                performance_analyzer.update_outcome(
                    alert_id=alert_id,
                    outcome='LOSS',
                    exit_price=current_price,
                    exit_reason='stop_loss',
                    max_adverse=track_data.get('max_adverse_excursion', 0),
                )

    if hit_count > 0:
        logger.info(f"Exit monitoring: {hit_count} stops hit")
        save_stop_loss_tracking()


def _evaluate_exit_levels(
    track_data: dict,
    exit_percentages: List[float],
    current_price: float,
    current_time: datetime
) -> Optional[dict]:
    """Check for position exits at configured R/R levels.
    
    Args:
        track_data: Stop loss tracking data
        exit_percentages: [level1_pct, level2_pct, level3_pct] e.g., [50, 25, 25]
        current_price: Current market price
        current_time: Current datetime
    
    Returns:
        Dict with weighted_pnl and partial_exits if stop hit, None otherwise
    """
    # Get current state
    state = track_data.get('position_state', 'ACTIVE')
    remaining = track_data.get('remaining_size', 1.0)
    exits = track_data.get('partial_exits', [])
    current_stop = track_data.get('current_stop', track_data['stop_loss'])
    highest = track_data.get('highest_price_seen', track_data['entry_price'])
    lowest = track_data.get('lowest_price_seen', track_data['entry_price'])
    
    # Skip if already closed
    if state == 'CLOSED':
        return None
    
    entry = track_data['entry_price']
    original_stop = track_data['stop_loss']
    direction = track_data['direction']
    symbol = track_data['symbol']
    
    # Calculate risk distance
    risk_distance = abs(entry - original_stop)
    if risk_distance == 0:
        return None
    
    # Calculate unrealized R/R
    if direction == 'long':
        price_move = current_price - entry
        unrealized_rr = price_move / risk_distance
        
        # Update highest price seen
        if current_price > highest:
            track_data['highest_price_seen'] = current_price
            highest = current_price
    else:  # short
        price_move = entry - current_price
        unrealized_rr = price_move / risk_distance
        
        # Update lowest price seen
        if current_price < lowest:
            track_data['lowest_price_seen'] = current_price
            lowest = current_price
    
    # Convert exit percentages to decimal
    level1_size = exit_percentages[0] / 100
    level2_size = exit_percentages[1] / 100
    # level3_size is remaining after level1 and level2
    
    # ========== EXIT LEVEL 1: 1:1 R/R ==========
    if unrealized_rr >= 1.0 and state == 'ACTIVE':
        pnl_pct = ((current_price - entry) / entry * 100) if direction == 'long' else ((entry - current_price) / entry * 100)
        
        exit_record = {
            'timestamp': current_time,
            'exit_price': current_price,
            'size': level1_size,
            'pnl_pct': pnl_pct,
            'r_multiple': unrealized_rr,
            'reason': '1:1 R/R'
        }
        
        if not exits:
            exits = []
        exits.append(exit_record)
        
        track_data['position_state'] = 'PARTIAL_EXIT_1'
        track_data['remaining_size'] = 1.0 - level1_size
        track_data['current_stop'] = entry  # Move to breakeven
        track_data['breakeven_moved'] = True
        track_data['partial_exits'] = exits
        
        logger.info(f"✅ {symbol} Exit Level 1: {level1_size*100:.0f}% at 1:1 R/R (${current_price:.6f}, {pnl_pct:+.2f}%)")
    
    # ========== EXIT LEVEL 2: 2:1 R/R ==========
    elif unrealized_rr >= 2.0 and state == 'PARTIAL_EXIT_1':
        trail_to_1r = entry + risk_distance if direction == 'long' else entry - risk_distance
        
        pnl_pct = ((current_price - entry) / entry * 100) if direction == 'long' else ((entry - current_price) / entry * 100)
        
        exit_record = {
            'timestamp': current_time,
            'exit_price': current_price,
            'size': level2_size,
            'pnl_pct': pnl_pct,
            'r_multiple': unrealized_rr,
            'reason': '2:1 R/R'
        }
        
        exits.append(exit_record)
        track_data['position_state'] = 'PARTIAL_EXIT_2'
        track_data['remaining_size'] = 1.0 - level1_size - level2_size
        track_data['current_stop'] = trail_to_1r
        track_data['trailing_activated'] = True
        track_data['partial_exits'] = exits
        
        logger.info(f"✅ {symbol} Exit Level 2: {level2_size*100:.0f}% at 2:1 R/R (${current_price:.6f}, {pnl_pct:+.2f}%)")
    
    # ========== TRAILING STOP ==========
    elif track_data.get('trailing_activated') and unrealized_rr > 2.0:
        if direction == 'long':
            new_trail_stop = highest - risk_distance
            if new_trail_stop > current_stop:
                track_data['current_stop'] = new_trail_stop
                logger.info(f"📈 {symbol} Trailing: ${current_stop:.6f} → ${new_trail_stop:.6f}")
        else:  # short
            new_trail_stop = lowest + risk_distance
            if new_trail_stop < current_stop:
                track_data['current_stop'] = new_trail_stop
                logger.info(f"📉 {symbol} Trailing: ${current_stop:.6f} → ${new_trail_stop:.6f}")
    
    # ========== CHECK STOP HIT ==========
    stop_hit = False
    if direction == 'long' and current_price <= track_data['current_stop']:
        stop_hit = True
    elif direction == 'short' and current_price >= track_data['current_stop']:
        stop_hit = True
    
    if stop_hit:
        # Calculate weighted P&L
        total_weighted_pnl = sum(e['pnl_pct'] * e['size'] for e in exits)
        
        # Add final portion at stop
        if remaining > 0:
            final_pnl_pct = ((current_price - entry) / entry * 100) if direction == 'long' else ((entry - current_price) / entry * 100)
            total_weighted_pnl += final_pnl_pct * remaining
        
        track_data['position_state'] = 'CLOSED'
        track_data['remaining_size'] = 0.0
        
        return {
            'weighted_pnl': total_weighted_pnl,
            'partial_exits': exits,
            'final_pnl': final_pnl_pct if remaining > 0 else None,
            'final_size': remaining
        }
    
    return None


async def monitor_target_hits():
    """Check all active alerts in analytics for target hits"""
    active_alerts = performance_analyzer.get_active_alerts()
    target_count = 0
    
    for alert in active_alerts:
        # Skip if no target defined
        if not alert.target:
            continue
        
        # Get current price
        if alert.symbol not in symbol_history or len(symbol_history[alert.symbol]) == 0:
            continue
        
        current_price = symbol_history[alert.symbol][-1]['price']
        
        # Check if target reached based on direction
        target_hit = False
        if alert.direction == 'long' and current_price >= alert.target:
            target_hit = True
        elif alert.direction == 'short' and current_price <= alert.target:
            target_hit = True
        
        if target_hit:
            # Calculate max favorable excursion
            if alert.direction == 'long':
                mfe = ((current_price - alert.entry_price) / alert.entry_price) * 100
            else:
                mfe = ((alert.entry_price - current_price) / alert.entry_price) * 100
            
            performance_analyzer.update_outcome(
                alert_id=alert.alert_id,
                outcome='WIN',
                exit_price=current_price,
                exit_reason='target',
                max_favorable=mfe
            )
            
            # Stop stop_loss_tracking monitoring for this alert (target reached, no need to check SL)
            for archive_msg_id, track_data in stop_loss_tracking.items():
                if track_data.get('analytics_alert_id') == alert.alert_id:
                    track_data['active'] = False
                    track_data['position_state'] = 'CLOSED'
                    track_data['remaining_size'] = 0.0
                    
                    # Send webhook to auto-trader
                    asyncio.create_task(send_alert_webhook({
                        'webhook_type': 'target_hit',
                        'archive_message_id': archive_msg_id,
                        'symbol': alert.symbol,
                        'reason': 'target_reached',
                        'exit_price': current_price
                    }))
                    
                    logger.debug(f"Disabled stop loss monitoring for {alert.symbol} (target hit)")
                    break
            
            target_count += 1
            logger.info(f"🎯 TARGET HIT: {alert.symbol} at ${current_price:.4f} (+{mfe:.2f}%)")
    
    if target_count > 0:
        logger.info(f"Target monitoring: {target_count} targets hit")
        # Save stop loss tracking after disabling monitoring
        save_stop_loss_tracking()
