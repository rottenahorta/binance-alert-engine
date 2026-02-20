"""Alert Invalidation Strategies

Detects post-alert conditions that may invalidate a recent signal:

1. **Liquidity Absorption** — Bearish absorption (asks absorbed, top 1%)
   following a LONG divergence alert within 30 minutes suggests sellers
   are defending resistance and the breakout thesis is failing.

2. **Whale Selling Pressure** — 4+ smart-money SELLING whale events
   (score >= 80) within 2 hours after a LONG alert signals institutional
   distribution against the bullish thesis.

3. **Dumb-Money Whale Buying** — A very-low-score (< 10) whale BUYING
   event within 2 hours of a LONG alert suggests late-stage retail
   accumulation, historically correlated with distribution by larger
   participants.

These functions return ``(should_invalidate, message)`` tuples and are
designed to be called from a custom monitoring loop that tracks recent
alerts.  See ``edit_alert_with_invalidation()`` in
``src/alerts/delivery.py`` for the framework's built-in invalidation
mechanism.
"""

import logging
from datetime import datetime

logger = logging.getLogger(__name__)


async def check_liquidity_absorption_invalidation(
    symbol: str,
    absorption_signal: str,
    absorption_percentile: float,
    total_absorbed_usd: float,
    absorbed_side: str,
    recent_alerts_for_invalidation: dict,
    current_time: datetime,
) -> tuple:
    """Check if bearish liquidity absorption should invalidate a recent LONG alert.

    Args:
        symbol: Symbol to check.
        absorption_signal: ``'BEARISH'`` or ``'BULLISH'``.
        absorption_percentile: Percentile rank (0-100).
        total_absorbed_usd: Total liquidity absorbed in USD.
        absorbed_side: ``'asks'`` or ``'bids'``.
        recent_alerts_for_invalidation: Dict tracking recent alerts by symbol.
        current_time: Current timestamp.

    Returns:
        ``(should_invalidate, invalidation_message)``
    """
    if absorption_signal != "BEARISH" or absorbed_side != "asks":
        return (False, "")

    if absorption_percentile < 99.0:
        return (False, "")

    if symbol not in recent_alerts_for_invalidation:
        return (False, "")

    tracked_alert = recent_alerts_for_invalidation[symbol]
    time_diff_minutes = (current_time - tracked_alert["timestamp"]).total_seconds() / 60

    if time_diff_minutes > 30:
        return (False, "")

    if tracked_alert["direction"] != "long":
        return (False, "")

    if tracked_alert["alert_type"] not in ("divergence_1m", "divergence_15min"):
        return (False, "")

    alert_type_display = tracked_alert["alert_type"].replace("_", " ").title()
    minutes_ago = int(time_diff_minutes)

    invalidation_msg = (
        f"⚠️ ALERT INVALIDATED - Liquidity Absorption\n\n"
        f"{symbol} {alert_type_display} LONG from {minutes_ago} min ago\n\n"
        f"🔴 Bearish Absorption Detected:\n"
        f"• ${total_absorbed_usd / 1000:.0f}K asks absorbed (Top {absorption_percentile:.0f}%)\n"
        f"• Sellers defending resistance\n\n"
        f"📝 Analysis: Ask-side absorption — sellers defending resistance level. "
        f"Buying pressure absorbed without sustained breakout.\n\n"
        f"⚡ Suggested action: Review LONG position risk or tighten stops."
    )

    logger.info(
        "%s liquidity absorption invalidation triggered: %s from %dmin ago, $%.0fK asks absorbed",
        symbol, alert_type_display, minutes_ago, total_absorbed_usd / 1000,
    )
    return (True, invalidation_msg)


async def check_whale_selling_pressure_invalidation(
    symbol: str,
    current_whale_score: float,
    current_whale_direction: str,
    recent_alerts_for_invalidation: dict,
    whale_first_alerts: dict,
    current_time: datetime,
) -> tuple:
    """Check if sustained smart-money selling should invalidate a recent LONG alert.

    Requires 4+ whale SELLING events with score >= 80 within the last 2 hours.

    Args:
        symbol: Symbol to check.
        current_whale_score: Whale intelligence score (0-100).
        current_whale_direction: ``'BUYING'`` or ``'SELLING'``.
        recent_alerts_for_invalidation: Dict tracking recent alerts by symbol.
        whale_first_alerts: Dict of whale alert history.
        current_time: Current timestamp.

    Returns:
        ``(should_invalidate, invalidation_message)``
    """
    if current_whale_score < 80 or current_whale_direction != "SELLING":
        return (False, "")

    if symbol not in recent_alerts_for_invalidation:
        return (False, "")

    tracked_alert = recent_alerts_for_invalidation[symbol]
    time_diff_minutes = (current_time - tracked_alert["timestamp"]).total_seconds() / 60

    if time_diff_minutes > 480:
        return (False, "")

    if tracked_alert["direction"] != "long":
        return (False, "")

    # Count whale SELLING alerts with score >= 80 in last 2 hours
    whale_selling_count = 0
    total_whale_volume = 0
    for whale_data in whale_first_alerts.values():
        if whale_data.get("symbol") != symbol:
            continue
        whale_age = (current_time - whale_data.get("timestamp", current_time)).total_seconds() / 60
        if whale_age > 120:
            continue
        if whale_data.get("whale_score", 0) >= 80 and whale_data.get("whale_direction") == "SELLING":
            whale_selling_count += 1
            total_whale_volume += whale_data.get("net_amount_usd_k", 0)

    if whale_selling_count < 4:
        return (False, "")

    alert_type_display = tracked_alert["alert_type"].replace("_", " ").title()
    minutes_ago = int(time_diff_minutes)

    invalidation_msg = (
        f"⚠️ ALERT INVALIDATED - Smart Money Distribution\n\n"
        f"{symbol} {alert_type_display} LONG from {minutes_ago} min ago\n\n"
        f"🐋 Whale Selling Pressure Detected:\n"
        f"• {whale_selling_count} smart money SELLING events (score >=80)\n"
        f"• Total volume: ${total_whale_volume:.0f}K\n"
        f"• Timeframe: Last {int(time_diff_minutes)} minutes\n\n"
        f"📝 Analysis: Sustained institutional SELLING detected. "
        f"Large-size traders exiting, historically correlated with reversal.\n\n"
        f"⚡ Suggested action: Review LONG position risk or tighten stops."
    )

    logger.info(
        "%s whale selling pressure invalidation: %d events, $%.0fK total",
        symbol, whale_selling_count, total_whale_volume,
    )
    return (True, invalidation_msg)


async def check_whale_buying_pressure_invalidation(
    symbol: str,
    current_whale_score: float,
    current_whale_direction: str,
    recent_alerts_for_invalidation: dict,
    current_time: datetime,
) -> tuple:
    """Check if low-score whale buying should invalidate a recent LONG alert.

    Pattern: whale score < 10 + BUYING within 2 hours of a LONG alert
    suggests late-stage retail accumulation.

    Args:
        symbol: Symbol to check.
        current_whale_score: Whale intelligence score (0-100).
        current_whale_direction: ``'BUYING'`` or ``'SELLING'``.
        recent_alerts_for_invalidation: Dict tracking recent alerts by symbol.
        current_time: Current timestamp.

    Returns:
        ``(should_invalidate, invalidation_message)``
    """
    if current_whale_score >= 10 or current_whale_direction != "BUYING":
        return (False, "")

    if symbol not in recent_alerts_for_invalidation:
        return (False, "")

    tracked_alert = recent_alerts_for_invalidation[symbol]
    time_diff_minutes = (current_time - tracked_alert["timestamp"]).total_seconds() / 60

    if time_diff_minutes > 120:
        return (False, "")

    if tracked_alert["direction"] != "long":
        return (False, "")

    alert_type_display = tracked_alert["alert_type"].replace("_", " ").title()
    minutes_ago = int(time_diff_minutes)

    invalidation_msg = (
        f"⚠️ ALERT INVALIDATED - Low-Score Whale Distribution\n\n"
        f"{symbol} {alert_type_display} LONG from {minutes_ago} min ago\n\n"
        f"🐋 Low-Intelligence Whale Buying (score {current_whale_score}/100):\n"
        f"• Timeframe: Last {minutes_ago} minutes\n\n"
        f"📝 Analysis: Low-score whale buying detected. "
        f"Historically correlated with late-stage retail accumulation.\n\n"
        f"⚡ Suggested action: Review LONG position risk or tighten stops."
    )

    logger.info(
        "%s dumb money buying invalidation triggered, score: %d/100, %dmin ago",
        symbol, current_whale_score, minutes_ago,
    )
    return (True, invalidation_msg)
