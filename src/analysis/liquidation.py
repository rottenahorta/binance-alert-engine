"""Liquidation Analysis — Cascade Detection & Context

Detects clustered liquidation events within a short time window.
Cascading liquidations often mark local extremes — this module
provides both observational context (for enriching other alerts)
and standalone cascade detection (for the fallback detector).

Reads directly from ``cache.liquidation_buffer`` which is populated
by the WebSocket liquidation stream (``subscribe_liquidations``).
"""

import logging
from datetime import datetime
from typing import Any, Dict, Optional

from src.core import cache

logger = logging.getLogger(__name__)


def detect_cascade(
    symbol: str,
    threshold_usd: float = 20_000,
    time_window_seconds: int = 30,
) -> Optional[dict]:
    """Detect clustered liquidation events (cascades).

    A cascade requires ≥ 2 liquidation events whose total USD value
    exceeds *threshold_usd* within *time_window_seconds*.

    Args:
        symbol: Trading pair.
        threshold_usd: Minimum total USD to qualify (default $20 K).
        time_window_seconds: Clustering window (default 30 s).

    Returns:
        dict with ``cascade_type``, ``count``, ``total_usd``,
        ``signal``, ``timestamp`` — or *None*.
    """
    buf = cache.liquidation_buffer.get(symbol)
    if not buf or len(buf) == 0:
        return None

    now = datetime.now()
    recent = [
        liq for liq in buf
        if (now - liq["timestamp"]).total_seconds() < time_window_seconds
    ]

    if len(recent) < 2:
        return None

    # SELL side = LONG positions being liquidated, BUY = SHORT liquidated
    long_liqs = [l for l in recent if l["side"] == "SELL"]
    short_liqs = [l for l in recent if l["side"] == "BUY"]

    long_total = sum(l["size_usd"] for l in long_liqs)
    short_total = sum(l["size_usd"] for l in short_liqs)

    if long_total >= threshold_usd:
        return {
            "cascade_type": "LONG_LIQUIDATION",
            "count": len(long_liqs),
            "total_usd": long_total,
            "signal": "POTENTIAL_BOTTOM",
            "timestamp": now,
        }

    if short_total >= threshold_usd:
        return {
            "cascade_type": "SHORT_LIQUIDATION",
            "count": len(short_liqs),
            "total_usd": short_total,
            "signal": "POTENTIAL_TOP",
            "timestamp": now,
        }

    return None


def get_liquidation_context(symbol: str) -> str:
    """Return a formatted line if a liquidation cascade occurred in the last 5 min.

    Used as an enrichment layer appended to other alert types.
    Uses a wider 5-minute window (vs 30 s for the standalone detector)
    to surface recent cascade activity as observational context.
    """
    cascade = detect_cascade(symbol, threshold_usd=20_000, time_window_seconds=300)
    if not cascade:
        return ""
    total_k = cascade["total_usd"] / 1000
    return (
        f"⚡ Liquidation Cascade: {cascade['cascade_type']} "
        f"({cascade['count']} liqs, ${total_k:.0f}K)\n"
    )


def get_liquidation_metadata(symbol: str) -> Dict[str, Any]:
    """Extract flat liquidation fields for ``AlertSignal.metadata``.

    Returns an empty dict when no cascade is active (5-min window).
    """
    cascade = detect_cascade(symbol, threshold_usd=20_000, time_window_seconds=300)
    if not cascade:
        return {}
    return {
        "liquidation_cascade_detected": True,
        "liquidation_cascade_type": cascade["cascade_type"],
        "liquidation_cascade_count": cascade["count"],
        "liquidation_cascade_total_usd": cascade["total_usd"],
    }
