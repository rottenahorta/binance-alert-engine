"""Alert delivery and position invalidation orchestration"""
import asyncio
import json
import hmac
import hashlib
import logging
import aiohttp
from datetime import datetime
from typing import Optional
from src.storage.persistence import save_stop_loss_tracking
from config import (
    AUTO_TRADER_WEBHOOK_ENABLED,
    AUTO_TRADER_WEBHOOK_URL,
    AUTO_TRADER_WEBHOOK_SECRET,
    ADMIN_ARCHIVE_CHANNEL_ID,
)

logger = logging.getLogger(__name__)

# Import cache for data access (direct import avoids circular via src.core.__init__)
import src.core.cache as cache
from src.analytics import performance_analyzer

# Session state - bot instance is set via initialize_delivery()
bot = None  # Telegram bot instance


def initialize_delivery(bot_instance):
    """Initialize delivery module with bot instance"""
    global bot
    bot = bot_instance
    logger.info("Alert delivery initialized")


stop_loss_tracking = cache.stop_loss_tracking
symbol_history = cache.symbol_history


async def send_alert_webhook(alert_data: dict):
    """Send alert to auto-trader via webhook"""
    if not AUTO_TRADER_WEBHOOK_ENABLED or not AUTO_TRADER_WEBHOOK_SECRET:
        return
    
    try:
        # Prepare payload
        payload = json.dumps(alert_data).encode('utf-8')
        
        # Generate HMAC signature
        signature = hmac.new(
            AUTO_TRADER_WEBHOOK_SECRET.encode('utf-8'),
            payload,
            hashlib.sha256
        ).hexdigest()
        
        # Reuse the shared session when available; fall back to a one-off session
        session = cache.http_session
        own_session = session is None
        if own_session:
            session = aiohttp.ClientSession()
        try:
            async with session.post(
                AUTO_TRADER_WEBHOOK_URL,
                data=payload,
                headers={
                    'Content-Type': 'application/json',
                    'X-Webhook-Signature': signature
                },
                timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                if resp.status == 200:
                    logger.info(f"Webhook sent: {alert_data['symbol']} {alert_data.get('webhook_type', 'unknown webhook type')}")
                else:
                    logger.warning(f"Webhook failed: HTTP {resp.status}")
        finally:
            if own_session:
                await session.close()
    
    except asyncio.TimeoutError:
        logger.warning("Webhook timeout - auto-trader may be offline")
    except Exception as e:
        logger.error(f"Webhook error: {e}")


async def send_alert(chat_id: int, message: str, stop_loss_data: dict = None):
    """Send alert to Telegram and return message_id for tracking
    
    Posts to archive channel first (once per unique alert), then sends to user.
    Archive message links are used for digest tracking.
    
    Args:
        chat_id: Telegram chat ID to send to
        message: Alert message text
        stop_loss_data: Optional dict with {symbol, alert_type, entry_price, stop_loss, direction}
    """
    try:
        # Archive to admin channel FIRST (only if stop_loss_data provided and not already archived)
        archive_msg_id = None
        if stop_loss_data:
            # Check if this alert was already archived (find any tracking entry with same symbol+timestamp)
            current_time = datetime.now()
            already_archived = False
            for track_data in stop_loss_tracking.values():
                if (track_data['symbol'] == stop_loss_data['symbol'] and 
                    track_data['alert_type'] == stop_loss_data['alert_type'] and
                    abs((track_data['timestamp'] - current_time).total_seconds()) < 30):  # Within 30 seconds
                    archive_msg_id = track_data.get('archive_message_id')
                    already_archived = True
                    break
            
            # Archive only if not already done
            if not already_archived:
                try:
                    archive_message = await bot.send_message(
                        chat_id=ADMIN_ARCHIVE_CHANNEL_ID,
                        text=message,
                        parse_mode='HTML'
                    )
                    archive_msg_id = archive_message.message_id
                    logger.info(f"Alert archived to channel, archive_msg_id: {archive_msg_id}")
                    save_stop_loss_tracking()  # Save immediately after archiving
                    
                    # Send webhook to auto-trader
                    archive_link = f"https://t.me/c/{str(ADMIN_ARCHIVE_CHANNEL_ID)[4:]}/{archive_msg_id}"
                    webhook_data = {
                        'webhook_type': 'new_alert',
                        'symbol': stop_loss_data['symbol'],
                        'archive_message_id': archive_msg_id,
                        'alert_type': stop_loss_data['alert_type'],
                        'entry_price': stop_loss_data['entry_price'],
                        'stop_loss': stop_loss_data['stop_loss'],
                        'direction': stop_loss_data['direction'],
                        'confidence': stop_loss_data.get('confidence'),
                        'timestamp': current_time.isoformat(),
                        'archive_link': archive_link,
                        'kelly_fraction': stop_loss_data.get('kelly_fraction', 0.0),  # For go/no-go gate decision
                        'kelly_skipped': stop_loss_data.get('kelly_skipped', False)   # True = skip trade
                    }
                    asyncio.create_task(send_alert_webhook(webhook_data))
                    
                except Exception as archive_error:
                    logger.error(f"Failed to archive alert: {archive_error}")
                    # Continue with user notification even if archiving fails
        
        # Send to user
        sent_message = await bot.send_message(chat_id=chat_id, text=message, parse_mode='HTML')
        message_id = sent_message.message_id
        
        # Initialize stop loss tracking if data provided (ONCE per unique alert, not per user)
        if stop_loss_data and archive_msg_id:
            # Use archive_msg_id as tracking key to ensure one entry per unique alert
            # Only store if not already tracked (handles multiple users receiving same alert)
            if archive_msg_id not in stop_loss_tracking:
                archive_link = f"https://t.me/c/{str(ADMIN_ARCHIVE_CHANNEL_ID)[4:]}/{archive_msg_id}"
                stop_loss_tracking[archive_msg_id] = {
                    'symbol': stop_loss_data['symbol'],
                    'alert_type': stop_loss_data['alert_type'],
                    'timestamp': current_time,
                    'entry_price': stop_loss_data['entry_price'],
                    'stop_loss': stop_loss_data['stop_loss'],
                    'direction': stop_loss_data['direction'],  # 'long' or 'short'
                    'confidence': stop_loss_data.get('confidence'),  # HIGH, MEDIUM, LOW
                    'active': True,
                    'analytics_alert_id': stop_loss_data.get('analytics_alert_id'),
                    'hit_time': None,
                    'max_adverse_excursion': 0.0,
                    'archive_message_id': archive_msg_id,
                    'archive_link': archive_link,
                    'invalidated': False,
                    # Position scaling (3-tier baseline: 50%/25%/25%)
                    'position_state': 'ACTIVE',
                    'remaining_size': 1.0,
                    'partial_exits': [],
                    'current_stop': stop_loss_data['stop_loss'],
                    'highest_price_seen': stop_loss_data['entry_price'],
                    'lowest_price_seen': stop_loss_data['entry_price'],
                    'breakeven_moved': False,
                    'trailing_activated': False,
                    'original_message_text': message,  # Store for invalidation editing
                }
                logger.info(f"Stop loss tracking initialized for {stop_loss_data['symbol']}: Entry ${stop_loss_data['entry_price']:.4f}, SL ${stop_loss_data['stop_loss']:.4f} ({stop_loss_data['direction']})")
        
        return message_id, archive_msg_id
    except Exception as e:
        logger.error(f"Failed to send alert to {chat_id}: {e}")
        return None, None


async def edit_alert_with_invalidation(symbol: str, invalidation_reason: str):
    """Edit the archive channel message and close all active positions for *symbol*.

    Flow:
    1. Scan ``stop_loss_tracking`` for ACTIVE positions matching *symbol*.
    2. For each position:
       a. Calculate weighted P&L (supports partial-exit scaling).
       b. Append an invalidation footer to the archive channel message.
       c. Update analytics (baseline + Kelly).
       d. Fire a webhook so the auto-trader can close its position.
       e. Mark the tracking entry as ``CLOSED``.
    3. Persist tracking state immediately afterward.

    Args:
        symbol: Symbol to invalidate alerts for.
        invalidation_reason: Brief reason text appended to the message.
    """
    if bot is None:
        logger.warning("Cannot invalidate %s: bot not initialized", symbol)
        return

    edited_count = 0
    closed_positions = 0

    # Resolve current price
    current_price: Optional[float] = None
    if symbol in symbol_history and len(symbol_history[symbol]) > 0:
        current_price = symbol_history[symbol][-1].get("price")

    # Collect matching ACTIVE positions
    entries_to_invalidate: list[tuple[str, dict]] = []
    for archive_msg_id, track_data in list(stop_loss_tracking.items()):
        if track_data.get("symbol") != symbol:
            continue
        if track_data.get("position_state") == "CLOSED" or track_data.get("hit_time"):
            continue
        # Only invalidate positions opened within the last 4 hours
        alert_age_hours = (
            (datetime.now() - track_data["timestamp"]).total_seconds() / 3600
            if "timestamp" in track_data
            else 999
        )
        if alert_age_hours > 4:
            continue
        entries_to_invalidate.append((str(archive_msg_id), track_data))

    if not entries_to_invalidate:
        logger.debug("No active positions to invalidate for %s", symbol)
        return

    for archive_msg_id, track_data in entries_to_invalidate:
        # --- 1. Edit the archive channel message (append footer) ---

        original_text = track_data.get("original_message_text")

        pnl_display = ""
        if current_price is not None:
            entry = track_data["entry_price"]
            direction = track_data["direction"]
            pnl_pct = (
                ((current_price - entry) / entry * 100)
                if direction == "long"
                else ((entry - current_price) / entry * 100)
            )
            pnl_display = f"  •  P&L at invalidation: {pnl_pct:+.2f}%"

        invalidation_footer = (
            f"\n\n{'─' * 28}\n"
            f"🚫 <b>INVALIDATED</b> — {invalidation_reason}\n"
            f"⏱ {datetime.now().strftime('%H:%M:%S UTC')}{pnl_display}"
        )

        try:
            if original_text:
                updated_text = original_text + invalidation_footer
            else:
                # Could not retrieve original — send a new message referencing it
                updated_text = (
                    f"🚫 <b>INVALIDATED</b> — {symbol}\n"
                    f"Reason: {invalidation_reason}\n"
                    f"Archive msg #{archive_msg_id}{pnl_display}"
                )

            await bot.edit_message_text(
                chat_id=ADMIN_ARCHIVE_CHANNEL_ID,
                message_id=int(archive_msg_id),
                text=updated_text,
                parse_mode="HTML",
            )
            edited_count += 1
        except Exception as e:
            logger.warning("Failed to edit archive message %s: %s", archive_msg_id, e)

        # --- 2. Close the position ---
        if current_price is None:
            logger.warning(
                "Cannot close position for %s: no current price available", symbol
            )
            continue

        entry = track_data["entry_price"]
        direction = track_data["direction"]

        # Calculate P&L (weighted for scaled positions)
        if track_data.get("partial_exits"):
            total_weighted_pnl = sum(
                ex["pnl_pct"] * ex["size"] for ex in track_data["partial_exits"]
            )
            remaining_size = track_data.get("remaining_size", 1.0)
            if remaining_size > 0:
                final_pnl = (
                    ((current_price - entry) / entry * 100)
                    if direction == "long"
                    else ((entry - current_price) / entry * 100)
                )
                total_weighted_pnl += final_pnl * remaining_size
            pnl_pct = total_weighted_pnl
            is_scaled = True
        else:
            pnl_pct = (
                ((current_price - entry) / entry * 100)
                if direction == "long"
                else ((entry - current_price) / entry * 100)
            )
            is_scaled = False

        # Mark as closed
        track_data["hit_time"] = datetime.now()
        track_data["hit_price"] = current_price
        track_data["position_state"] = "CLOSED"
        track_data["remaining_size"] = 0.0
        track_data["active"] = False
        track_data["invalidated"] = True
        track_data["weighted_pnl"] = pnl_pct if is_scaled else None

        # Send webhook to auto-trader
        asyncio.create_task(
            send_alert_webhook(
                {
                    "webhook_type": "alert_invalidated",
                    "archive_message_id": archive_msg_id,
                    "symbol": symbol,
                    "reason": invalidation_reason,
                    "exit_price": current_price,
                }
            )
        )

        # --- 3. Update analytics ---
        alert_id = track_data.get("analytics_alert_id") or (
            f"{symbol}_{track_data['alert_type']}_{track_data['timestamp'].timestamp()}"
        )
        outcome = "WIN" if pnl_pct > 0 else ("BREAKEVEN" if pnl_pct == 0 else "LOSS")

        if is_scaled:
            performance_analyzer.update_outcome_scaled(
                alert_id=alert_id,
                outcome=outcome,
                exit_price=current_price,
                exit_reason="invalidated",
                weighted_pnl_pct=pnl_pct,
                partial_exits=track_data.get("partial_exits", []),
                max_adverse=track_data.get("max_adverse_excursion", 0),
            )
        else:
            performance_analyzer.update_outcome(
                alert_id=alert_id,
                outcome=outcome,
                exit_price=current_price,
                exit_reason="invalidated",
                max_adverse=track_data.get("max_adverse_excursion", 0),
            )

        closed_positions += 1
        logger.info(
            "🚫 INVALIDATION: Closed %s %s position at $%.6f "
            "(entry $%.6f, P&L: %+.2f%%)",
            symbol,
            direction,
            current_price,
            entry,
            pnl_pct,
        )

    logger.info(
        "Invalidation complete for %s: edited %d messages, closed %d positions",
        symbol,
        edited_count,
        closed_positions,
    )

    # Persist immediately
    if closed_positions > 0:
        save_stop_loss_tracking()
