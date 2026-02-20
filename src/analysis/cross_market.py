"""
Cross-Market Divergence Detection

Compares perpetual vs spot CVD to detect trap setups and stealth
accumulation.  When perp buyers are aggressive but spot is selling,
leveraged longs are likely being trapped.  The inverse pattern — perp
sellers vs spot accumulators — signals discounted buying.

Severity tiers (long-trap path):
    • INVERT_SHORT — extreme trap with volume/premium confirmation
    • BLOCK         — trap ratio > 25× → block long entirely
    • DOWNGRADE_2   — trap ratio > 14× → double-downgrade confidence
    • WARN          — moderate divergence, informational only

Returns ``(warning_line, trap_ratio, action)`` — ready for direct
inclusion in an alert message.
"""

from __future__ import annotations

import logging
from typing import Optional, Tuple

from src.core import cache
from src.analysis.snapshot import get_cvd_metrics

logger = logging.getLogger(__name__)


def check_cross_market_divergence(
    symbol: str,
    price: float,
    volume_ratio: float = 0.0,
    alert_type: str = "",
    premium: float = 0.0,
) -> Tuple[str, float, Optional[str]]:
    """Detect perp vs spot CVD divergence for trap / accumulation signals.

    Args:
        symbol:       Trading pair (e.g. ``BTCUSDT``).
        price:        Current mark price.
        volume_ratio: Current volume / 24h average.
        alert_type:   Originating alert type (used for squeeze escalation).
        premium:      Perp-vs-spot premium %.

    Returns:
        ``(warning_line, trap_ratio, action)`` where *action* is one of
        ``'INVERT_SHORT'``, ``'BLOCK'``, ``'DOWNGRADE_2'``, ``'WARN'``,
        or ``None``.  *trap_ratio* > 0 = longs trapped, < 0 = accumulation.
    """
    if symbol not in cache.spot_symbols:
        return ("", 0.0, None)

    if price <= 0:
        return ("", 0.0, None)

    perp_cvd = get_cvd_metrics(symbol, market_type='perp')
    spot_cvd = get_cvd_metrics(symbol, market_type='spot')

    if not perp_cvd or not spot_cvd:
        return ("", 0.0, None)

    perp_d5 = perp_cvd.get("delta_5m", 0)
    spot_d5 = spot_cvd.get("delta_5m", 0)

    # Both legs must be material (> $10K USD flow)
    if abs(perp_d5 * price) < 10_000 or abs(spot_d5 * price) < 10_000:
        return ("", 0.0, None)

    # ── Case 1: perp buying + spot selling → TRAP (longs being trapped) ──
    if perp_d5 > 0 and spot_d5 < 0:
        ratio = abs(perp_d5 / spot_d5)
        warning = (
            f"\u26a0\ufe0f CVD DIVERGENCE: Perp buyers (${perp_d5 / 1000:+.0f}K) "
            f"vs Spot sellers (${spot_d5 / 1000:+.0f}K) — TRAP RISK ({ratio:.1f}x)\n"
        )

        if volume_ratio > 4 or premium < -2:
            action = "INVERT_SHORT"
            warning += f"\U0001f6a8 CRITICAL VOLUME ({ratio:.1f}x) — INVERTED TO SHORT\n"
        elif ratio > 40:
            action = "INVERT_SHORT"
            warning += f"\U0001f6a8 CRITICAL TRAP ({ratio:.1f}x) — INVERTED TO SHORT\n"
        elif ratio > 25:
            action = "BLOCK"
            warning += f"\U0001f534 EXTREME TRAP ({ratio:.1f}x) — LONG BLOCKED\n"
        elif ratio > 14:
            action = "DOWNGRADE_2"
        else:
            action = "WARN"

        return (warning, ratio, action)

    # ── Case 2: perp selling + spot buying → ACCUMULATION ────────────────
    if perp_d5 < 0 and spot_d5 > 0:
        ratio = abs(spot_d5 / perp_d5)
        warning = (
            f"\U0001f48e CVD DIVERGENCE: Perp sellers (${perp_d5 / 1000:+.0f}K) "
            f"vs Spot buyers (${spot_d5 / 1000:+.0f}K) — ACCUMULATION ({ratio:.1f}x)\n"
        )
        return (warning, -ratio, None)

    return ("", 0.0, None)
