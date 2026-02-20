"""
Historical Backtest Statistics

Queries the in-memory analytics store for completed alerts that share
the same type, direction, confidence, and (optionally) similar context
factors.  Returns win-rate, average R-multiples, Kelly gate decision — all
formatted as a single message block ready for alert inclusion.

Matching tolerances:
    • volume_ratio  ± 0.5×
    • cvd_conviction ± 10 %
    • premium        ± 2 %
    • timeframe_alignment ± 20 pts
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Kelly Criterion
# ---------------------------------------------------------------------------

def calculate_kelly_fraction(win_rate: float, avg_win_r: float, avg_loss_r: float) -> dict:
    """Calculate Kelly Criterion optimal position size from historical performance.

    Args:
        win_rate: Win rate as decimal (0.60 = 60%).
        avg_win_r: Average R-multiple of winners (e.g. 2.3R).
        avg_loss_r: Average R-multiple of losers (already negative, e.g. -0.8R).

    Returns:
        Dict with ``kelly_fraction``, ``edge``, and ``recommendation``.
    """
    if avg_win_r <= 0 or win_rate <= 0 or win_rate >= 1:
        return {
            'kelly_fraction': 0.0,
            'edge': 0.0,
            'recommendation': 'SKIP (no edge)',
        }

    loss_rate = 1 - win_rate
    edge = (win_rate * avg_win_r) - (loss_rate * abs(avg_loss_r))

    if edge <= 0:
        return {
            'kelly_fraction': 0.0,
            'edge': edge,
            'recommendation': 'SKIP (negative edge)',
        }

    kelly_full = edge / avg_win_r
    kelly_capped = min(kelly_full, 1.0)

    if kelly_capped >= 0.40:
        rec = f"Aggressive {kelly_capped*100:.1f}% (high edge)"
    elif kelly_capped >= 0.20:
        rec = f"Standard {kelly_capped*100:.1f}% (moderate edge)"
    elif kelly_capped >= 0.10:
        rec = f"Conservative {kelly_capped*100:.1f}% (low edge)"
    else:
        rec = f"Minimal {kelly_capped*100:.1f}% (marginal edge)"

    return {
        'kelly_fraction': round(kelly_capped, 3),
        'edge': round(edge, 3),
        'recommendation': rec,
    }


# ---------------------------------------------------------------------------
# Historical backtest queries
# ---------------------------------------------------------------------------


def get_similar_alert_stats(
    alert_type: str,
    direction: str,
    confidence: str,
    *,
    volume_ratio: Optional[float] = None,
    cvd_conviction: Optional[float] = None,
    premium: Optional[float] = None,
    timeframe_alignment: Optional[int] = None,
    lookback_hours: int = 336,
) -> dict:
    """Query analytics for similar completed setups and compute statistics.

    Args:
        alert_type:          Alert type key (e.g. ``divergence_15min``).
        direction:           ``'long'`` or ``'short'``.
        confidence:          ``'HIGH'``, ``'MEDIUM'``, or ``'LOW'``.
        volume_ratio:        Match within ± 0.5×.
        cvd_conviction:      Match within ± 10 %.
        premium:             Match within ± 2 %.
        timeframe_alignment: Match within ± 20 pts.
        lookback_hours:      Window to search (default 336 h = 14 days).

    Returns:
        Dict with ``sample_size``, ``win_rate``, ``avg_r``,
        ``kelly_fraction`` (go/no-go gate), ``kelly_edge``, and a
        pre-formatted ``message`` string.
    """
    from src.analytics import performance_analyzer 

    completed = [
        (aid, m)
        for aid, m in performance_analyzer.alerts.items()
        if m.outcome in ("WIN", "LOSS", "BREAKEVEN")
    ]

    cutoff = datetime.now() - timedelta(hours=lookback_hours)
    recent = [(aid, m) for aid, m in completed if m.timestamp >= cutoff]

    # ── Filtering ─────────────────────────────────────────────────────────
    matching: list = []
    for aid, m in recent:
        if m.alert_type != alert_type or m.direction != direction:
            continue
        if confidence and m.confidence != confidence:
            continue
        if volume_ratio is not None:
            if m.volume_ratio is None or abs(m.volume_ratio - volume_ratio) > 0.5:
                continue
        if cvd_conviction is not None:
            if m.cvd_conviction is None or abs(m.cvd_conviction - cvd_conviction) > 10:
                continue
        if premium is not None:
            if m.premium is None or abs(m.premium - premium) > 2.0:
                continue
        if timeframe_alignment is not None:
            if m.timeframe_alignment is None or abs(m.timeframe_alignment - timeframe_alignment) > 20:
                continue
        matching.append((aid, m))

    n = len(matching)

    if n == 0:
        return {
            "sample_size": 0,
            "message": (
                f"\n\U0001f4ca HISTORICAL PERFORMANCE: {alert_type}\n"
                "\u2514\u2500 No similar setups in last 14 days\n"
                "\u2514\u2500 New market conditions detected\n"
            ),
        }

    if n < 5:
        return {
            "sample_size": n,
            "message": (
                "\n\U0001f4ca HISTORICAL PERFORMANCE:\n"
                f"\u2514\u2500 Insufficient data (only {n} similar setups found)\n"
                "\u2514\u2500 This is a relatively unique setup\n"
            ),
        }

    # ── Statistics ────────────────────────────────────────────────────────
    wins = [(a, m) for a, m in matching if m.outcome == "WIN"]
    losses = [(a, m) for a, m in matching if m.outcome == "LOSS"]

    w, lo = len(wins), len(losses)
    total = w + lo
    if total == 0:
        return {"sample_size": n, "message": ""}

    wr = (w / total) * 100
    r_all = [m.r_multiple for _, m in matching if m.r_multiple is not None]
    avg_r = sum(r_all) / len(r_all) if r_all else 0.0
    r_win = [m.r_multiple for _, m in wins if m.r_multiple is not None]
    avg_win_r = sum(r_win) / len(r_win) if r_win else 0.0
    r_loss = [m.r_multiple for _, m in losses if m.r_multiple is not None]
    avg_loss_r = sum(r_loss) / len(r_loss) if r_loss else 0.0

    kelly = calculate_kelly_fraction(wr / 100, avg_win_r, avg_loss_r)

    # ── Format message ────────────────────────────────────────────────────
    warning = " \u26a0\ufe0f Limited sample" if n < 10 else ""
    msg = (
        f"\n\U0001f4ca HISTORICAL PERFORMANCE (Similar Setups):\n"
        f"\u2514\u2500 Last 14 days: {wr:.0f}% win rate ({w}W/{lo}L){warning}\n"
    )

    if r_all:
        msg += (
            f"\u2514\u2500 Avg R/R: {avg_r:.1f}R "
            f"(Winners: {avg_win_r:.1f}R, Losers: {avg_loss_r:.1f}R)\n"
        )
        edge_note = "" if kelly["edge"] > 0 else " — no statistical edge"
        msg += (
            f"\u2514\u2500 Kelly Multiplier: {kelly['recommendation']} "
            f"(Edge: {kelly['edge']:+.2f}R{edge_note})\n"
        )

    return {
        "sample_size": n,
        "win_rate": wr,
        "win_count": w,
        "loss_count": lo,
        "avg_r": avg_r,
        "kelly_fraction": kelly.get("kelly_fraction", 0.0),
        "kelly_edge": kelly.get("edge", 0.0),
        "message": msg,
    }
