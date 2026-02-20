"""
Alert Engine — Core Signal Detection & Enrichment

Evaluates real-time market snapshots against configurable alert
conditions.  Each detector consumes objective market features (OI, CVD,
whale trades, order-book state) computed by the data pipeline and emits
structured ``AlertSignal`` payloads that the delivery layer routes to
any sink (Telegram, webhook, database, backtest harness).

Every signal is enriched with the full context stack before emission:
    • CVD cross-market analysis (perp + spot)
    • Microstructure summary  (layering, fleeting liquidity, VPIN, …)
    • Sentiment divergence     (top-trader vs retail positioning)
    • Absorption / liquidity   (absorbed & pulled wall tracking)
    • Cross-market divergence  (trap detection with severity tiers)
    • Liquidation cascade data (recent cascade metadata)
    • Historical backtest stats (win rate, avg R)
    • Whale intelligence       (execution style, timing, repetitive)

Registered detectors
────────────────────
    1. oi_divergence_15m       — 15-min OI / price divergence (ACCUMULATION / DISTRIBUTION)
    2. liquidation_cascade     — Contrarian signal from concentrated liquidation cascades
    3. whale_intelligence      — Standalone whale flow scoring (smart vs dumb money)

Adding a new detector
─────────────────────
    1. Write ``(snapshot) -> Optional[AlertSignal]``
    2. Append to ``PRIMARY_DETECTORS`` or ``FALLBACK_DETECTORS``.
    3. The engine handles cooldowns, analytics recording, and fan-out.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from src.core import cache
from src.analysis.confidence import analyze_oi_confidence, get_priority_emoji
from src.analysis.snapshot import (
    get_15min_oi,
    get_15min_price,
    get_24h_avg_volume,
    get_cvd_metrics,
    calculate_oi_momentum,
)
from src.analysis.stop_loss import calculate_atr_stop_loss
from src.analysis.whale_intelligence import calculate_whale_intelligence_score
from src.analysis.microstructure import get_microstructure_context
from src.analysis.cross_market import check_cross_market_divergence
from src.analysis.sentiment import get_sentiment_divergence_message
from src.analysis.backtest_stats import get_similar_alert_stats
from src.monitoring.liquidity import get_absorption_context
from src.analysis.liquidation import (
    detect_cascade as liq_detect_cascade,
    get_liquidation_context,
    get_liquidation_metadata,
)
from src.alerts.delivery import send_alert
from config import ALERT_COOLDOWN_MINUTES_15M, TARGET_RR_MULTIPLIER

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Domain types
# ---------------------------------------------------------------------------

class Confidence(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class DivergenceType(str, Enum):
    ACCUMULATION = "ACCUMULATION"
    DISTRIBUTION = "DISTRIBUTION"


@dataclass
class AlertSignal:
    """Normalised alert payload emitted by every detector.

    The delivery layer reads ``message`` for Telegram and ``metadata``
    for analytics / webhook forwarding.  Keep this structure stable —
    downstream consumers depend on it.
    """

    alert_type: str
    symbol: str
    price: float
    message: str
    confidence: Confidence = Confidence.LOW
    direction: Optional[str] = None          # 'long' | 'short'
    stop_loss: Optional[float] = None
    divergence_type: Optional[str] = None    # ACCUMULATION | DISTRIBUTION
    track_performance: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Flatten for backward-compat with delivery / analytics layers."""
        base = asdict(self)
        base.update(base.pop("metadata", {}))
        base["confidence"] = (
            self.confidence.value
            if isinstance(self.confidence, Confidence)
            else self.confidence
        )
        return base


# ---------------------------------------------------------------------------
# Cooldown manager — one per (symbol, alert_type)
# ---------------------------------------------------------------------------

class CooldownManager:
    """Thread-safe cooldown tracker keyed by ``(symbol, alert_type)``."""

    def __init__(self) -> None:
        self._last_fired: Dict[tuple, datetime] = {}

    def is_ready(self, symbol: str, alert_type: str, cooldown_seconds: float) -> bool:
        key = (symbol, alert_type)
        last = self._last_fired.get(key)
        if last is None:
            return True
        return (datetime.now() - last).total_seconds() >= cooldown_seconds

    def mark(self, symbol: str, alert_type: str) -> None:
        self._last_fired[(symbol, alert_type)] = datetime.now()


_cooldowns = CooldownManager()


# ---------------------------------------------------------------------------
# Shared enrichment helpers
# ---------------------------------------------------------------------------

def _build_cvd_context(symbol: str) -> tuple[Optional[dict], Optional[dict], str, str]:
    """Return ``(perp_cvd, spot_cvd, perp_line, spot_line)`` for *symbol*.

    Lines are pre-formatted strings ready for inclusion in alert msgs.
    Returns empty strings when the corresponding data is unavailable.
    """
    perp = get_cvd_metrics(symbol, market_type='perp')
    spot = (
        get_cvd_metrics(symbol, market_type="spot")
        if symbol in cache.spot_symbols
        else None
    )

    perp_line = ""
    if perp:
        perp_line = (
            f"CVD: ${perp['delta_1m'] / 1000:+.1f}K (1m), "
            f"${perp['delta_5m'] / 1000:+.1f}K (5m), "
            f"${perp.get('delta_15m', 0) / 1000:+.1f}K (15m) "
            f"{perp['flow']}\n"
            f"Directional: {perp['directional_pct']:.0f}% conviction\n"
        )

    spot_line = ""
    if spot:
        spot_line = (
            f"Spot CVD: ${spot['delta_1m'] / 1000:+.1f}K (1m), "
            f"${spot['delta_5m'] / 1000:+.1f}K (5m), "
            f"${spot.get('delta_15m', 0) / 1000:+.1f}K (15m) "
            f"{spot['directional_pct']:.0f}% conviction\n"
        )

    return perp, spot, perp_line, spot_line


def _build_orderbook_line(snapshot: dict, symbol: str) -> str:
    """Render order-book imbalance context line."""
    perp = snapshot.get("imbalance_perp", 1.0)
    spot = snapshot.get("imbalance_spot", 1.0)
    if perp == 1.0:
        return ""
    line = f"Orderbook: Perp {perp:.2f}"
    if symbol in cache.spot_symbols and spot != 1.0:
        line += f" | Spot {spot:.2f}"
    return line + " (bid/ask)\n"


def _resolve_stop_loss(
    symbol: str,
    price: float,
    direction: str,
    atr_multiplier: float = 4.6,
    atr_period: int = 21,
) -> tuple[float, str]:
    """Compute stop-loss price and a formatted display line.

    Falls back to a flat 2 % distance if ATR data is unavailable.
    """
    atr = calculate_atr_stop_loss(
        symbol, price, multiplier=atr_multiplier, period=atr_period,
    )

    if direction == "short":
        if atr:
            stop_price = price + (price - atr["stop_loss"])
            pct = atr["stop_distance_pct"]
            method = atr["method"]
        else:
            stop_price = price * 1.02
            pct = 2.0
            method = "Percentage"
        line = f"🛑 Stop Loss: ${stop_price:.6f} (+{pct:.2f}%, {method})\n"
    else:
        if atr:
            stop_price = atr["stop_loss"]
            pct = atr["stop_distance_pct"]
            method = atr["method"]
        else:
            stop_price = price * 0.98
            pct = 2.0
            method = "Percentage"
        line = f"🛑 Stop Loss: ${stop_price:.6f} (-{pct:.2f}%, {method})\n"

    return stop_price, line





# ---------------------------------------------------------------------------
# Detector 1 — 15-min OI / price divergence
# ---------------------------------------------------------------------------

def detect_oi_divergence_15m(
    snapshot: dict,
) -> Optional[AlertSignal]:
    """Detect accumulation / distribution via 15-minute OI–price divergence.

    Trigger conditions
    ──────────────────
    • OI rose  > 2.85 % while price moved < 5 %  → ACCUMULATION (long)
    • OI fell  > 3.0 %  while price rose  > 5 %  → DISTRIBUTION (short)

    Enrichment stack (after core detection):
        1. CVD — perp & spot flow, conviction %
        2. Microstructure — layering, fleeting, VPIN, clustering …
        3. Sentiment — top-trader vs global positioning
        4. Absorption / liquidity — wall interactions near price
        5. Cross-market CVD — trap / accumulation detection
        6. Liquidation cascade — recent cascade metadata
        7. Historical stats — backtested win rate + avg R
        8. Whale intelligence — execution style, timing, repetition
    """
    symbol = snapshot["symbol"]
    price = snapshot["price"]
    cooldown_sec = ALERT_COOLDOWN_MINUTES_15M * 60

    if not _cooldowns.is_ready(symbol, "divergence_15min", cooldown_sec):
        return None

    # ── 1. OI delta over 15 minutes ──────────────────────────────────────
    oi_15m_ago = get_15min_oi(symbol)
    price_15m_ago = get_15min_price(symbol)
    if not oi_15m_ago or oi_15m_ago <= 0 or not price_15m_ago or price_15m_ago <= 0:
        return None

    oi_change = ((snapshot["open_interest"] - oi_15m_ago) / oi_15m_ago) * 100
    price_change_15m = ((price - price_15m_ago) / price_15m_ago) * 100

    if abs(oi_change) <= 2.85:
        return None

    # ── 2. Classify divergence ────────────────────────────────────────────
    if oi_change > 2.85 and price_change_15m < 5.0:
        div_type = DivergenceType.ACCUMULATION
        scenario = (
            "OI increasing while price flat/declining over 15 min "
            "— positions being accumulated"
        )
        emoji = "📈"
    elif oi_change < -3.0 and price_change_15m > 5.0:
        div_type = DivergenceType.DISTRIBUTION
        scenario = (
            "OI decreasing while price rising over 15 min "
            "— positions being distributed"
        )
        emoji = "📉"
    else:
        return None

    # ── 3. CVD & confidence ───────────────────────────────────────────────
    perp_cvd, spot_cvd, cvd_line, spot_cvd_line = _build_cvd_context(symbol)
    if not perp_cvd:
        logger.warning("CVD unavailable for %s — skipping 15m divergence", symbol)
        return None

    premium = snapshot.get("premium", 0)
    volume = snapshot.get("volume", 0)
    avg_vol = get_24h_avg_volume(symbol)
    conf = analyze_oi_confidence(
        oi_change, volume, avg_vol, perp_cvd['directional_pct'],
        snapshot.get("price_change_pct", 0), premium,
    )
    vol_ratio = conf.get("volume_ratio")
    if not vol_ratio:
        logger.warning("Volume data unavailable for %s — skipping 15m divergence", symbol)
        return None

    confidence = Confidence(conf["confidence"]) if conf["confidence"] else Confidence.LOW
    direction = "long" if div_type == DivergenceType.ACCUMULATION else "short"

    # ── 4. Cross-market divergence (trap detection) ───────────────────────
    trap_line, trap_ratio, trap_action = check_cross_market_divergence(
        symbol, price,
        volume_ratio=vol_ratio,
        alert_type="divergence_15min",
        premium=premium,
    )
    # Apply trap action to confidence / direction
    if trap_action == "INVERT_SHORT":
        direction = "short"
        div_type = DivergenceType.DISTRIBUTION
    elif trap_action == "BLOCK":
        logger.info("%s 15m divergence blocked by cross-market trap", symbol)
        return None
    elif trap_action == "DOWNGRADE_2":
        confidence = Confidence.LOW

    # ── 5. Whale intelligence (observational enrichment) ──────────────────
    whale = calculate_whale_intelligence_score(
        symbol, perp_cvd, spot_cvd, premium,
        data=snapshot,
        whale_trade_history=cache.whale_trade_history,
        symbol_history=cache.symbol_history,
        spot_symbols=cache.spot_symbols,
    )
    whale_line = (whale["message"] + "\n") if whale.get("message") else ""

    # ── 6. Order book, momentum, stop loss ────────────────────────────────────
    ob_line = _build_orderbook_line(snapshot, symbol)
    momentum = calculate_oi_momentum(symbol)
    tf_line = (
        f"📊 Timeframe: {momentum['alignment_text']}\n"
        if momentum.get("alignment_text")
        else ""
    )
    stop_price, sl_line = _resolve_stop_loss(symbol, price, direction)

    # ── 7. Microstructure ─────────────────────────────────────────────────
    micro_line, micro_meta = get_microstructure_context(symbol)

    # ── 8. Sentiment divergence ───────────────────────────────────────────
    sentiment_line = get_sentiment_divergence_message(symbol)

    # ── 9. Absorption / liquidity context ─────────────────────────────────
    absorption_line = get_absorption_context(symbol, price)

    # ── 10. Liquidation cascade ───────────────────────────────────────────
    liq_line = get_liquidation_context(symbol)
    liq_meta = get_liquidation_metadata(symbol)

    # ── 11. Historical backtest stats ─────────────────────────────────────
    conviction_pct = perp_cvd.get("directional_pct", 0)
    alignment_score = momentum.get("alignment_score")
    stats = get_similar_alert_stats(
        alert_type="divergence_15min",
        direction=direction,
        confidence=confidence.value,
        volume_ratio=vol_ratio,
        cvd_conviction=conviction_pct,
        premium=premium,
        timeframe_alignment=alignment_score,
    )
    stats_line = stats.get("message", "")

    # ── Compose message ───────────────────────────────────────────────────
    priority = get_priority_emoji(conf.get("confidence"))
    sym_short = symbol.rstrip("USDT")
    conf_label = f" {conf['confidence_stars']} {conf['confidence']}"
    funding = snapshot.get("funding_rate", 0)
    price_24h = snapshot.get("price_change_pct", 0)

    message = (
        f"{priority} {emoji} <b>15 MIN OI / PRICE DIVERGENCE: #{sym_short}</b>"
        f"{conf_label}\n"
        f"Type: {div_type.value}\n"
        f"{scenario}\n\n"
        # ── Market flow ──
        f"{cvd_line}"
        f"{spot_cvd_line}"
        f"{ob_line}"
        f"{tf_line}"
        # ── Core metrics ──
        f"OI Change (15 m): {oi_change:+.2f}%\n"
        f"Price Change (15 m): {price_change_15m:+.2f}%\n"
        f"Price Change (24 h): {price_24h:+.2f}%\n"
        f"Price: ${price:.6f}\n"
        f"{sl_line}"
        f"Funding: {funding:+.4f}%\n"
        f"Premium: {premium:+.3f}% (mark vs spot)\n\n"
        # ── Enrichment layers ──
        f"{whale_line}"
        f"{trap_line}"
        f"{micro_line}"
        f"{sentiment_line}"
        f"{absorption_line}"
        f"{liq_line}"
        f"{stats_line}"
    )

    # ── Metadata for analytics / storage ──────────────────────────────────
    rep_pat = whale.get("repetitive_pattern", {}) if whale else {}
    meta: Dict[str, Any] = {
        # Core
        "volume_ratio": vol_ratio,
        "timeframe_alignment": alignment_score,
        "price_change_24h": price_24h,
        "oi_change_15m": oi_change,
        # CVD
        "cvd_conviction": conviction_pct,
        "cvd_delta_1m": perp_cvd["delta_1m"],
        "cvd_delta_5m": perp_cvd["delta_5m"],
        "cvd_delta_15m": perp_cvd.get("delta_15m"),
        "cvd_delta_1m_spot": spot_cvd["delta_1m"] if spot_cvd else None,
        "cvd_delta_5m_spot": spot_cvd["delta_5m"] if spot_cvd else None,
        "cvd_delta_15m_spot": spot_cvd.get("delta_15m") if spot_cvd else None,
        # Whale
        "whale_repetitive_detected": rep_pat.get("detected", False),
        "whale_repetition_score": rep_pat.get("repetition_score"),
        # Cross-market
        "cvd_trap_ratio": trap_ratio,
        "cvd_trap_action": trap_action,
        # Backtest
        "backtest_sample_size": stats.get("sample_size", 0),
        "backtest_win_rate": stats.get("win_rate"),
        "kelly_fraction": stats.get("kelly_fraction"),
        "kelly_edge": stats.get("kelly_edge"),
    }
    meta.update(micro_meta)
    meta.update(liq_meta)

    _cooldowns.mark(symbol, "divergence_15min")

    return AlertSignal(
        alert_type="divergence_15min",
        symbol=symbol,
        price=price,
        message=message,
        confidence=confidence,
        direction=direction,
        stop_loss=stop_price,
        divergence_type=div_type.value,
        track_performance=True,
        metadata=meta,
    )


# ---------------------------------------------------------------------------
# Detector 2 — Standalone whale intelligence
# ---------------------------------------------------------------------------

def detect_whale_intelligence(
    snapshot: dict,
) -> Optional[AlertSignal]:
    """Emit a standalone alert when whale flow scores extremely (≥ 80 or ≤ 20).

    This detector fires *only* when no primary detector triggered for the
    same snapshot (registered as a fallback).  It classifies large trades
    as smart-money vs retail using execution timing, cross-market
    coordination, and repetitive order patterns.

    Enrichment: microstructure, sentiment, absorption, liquidation
    cascade, and backtest stats are all appended for full context.
    """
    symbol = snapshot["symbol"]
    price = snapshot["price"]
    cooldown_sec = 30 * 60  # 30-minute cooldown

    if not _cooldowns.is_ready(symbol, "whale_intel", cooldown_sec):
        return None

    perp_cvd = get_cvd_metrics(symbol, market_type='perp')
    spot_cvd = (
        get_cvd_metrics(symbol, market_type="spot")
        if symbol in cache.spot_symbols
        else None
    )
    premium = snapshot.get("premium", 0)

    whale = calculate_whale_intelligence_score(
        symbol, perp_cvd, spot_cvd, premium,
        data=snapshot,
        whale_trade_history=cache.whale_trade_history,
        symbol_history=cache.symbol_history,
        spot_symbols=cache.spot_symbols,
    )
    score = whale.get("score", 50)

    if not (score >= 80 or score <= 20):
        return None

    # ── Unpack sub-scores ─────────────────────────────────────────────────
    classification = whale.get("classification", "UNKNOWN")
    action = whale.get("action", "IGNORE")
    execution = whale.get("execution", {})
    timing = whale.get("timing", {})
    cross_mkt = whale.get("cross_market", {})
    rep_pat = whale.get("repetitive_pattern", {})

    net_dir = execution.get("net_direction", "UNKNOWN")
    net_k = (execution.get("net_amount_usd") or 0) / 1000
    timing_class = timing.get("timing_class", "UNKNOWN")
    arb_pattern = cross_mkt.get("pattern", "NEUTRAL")
    direction = net_dir.lower() if net_dir in ("BUYING", "SELLING") else None

    action_text = classification.replace("_", " ")
    whale_emoji = "🐋" if score >= 80 else "🐟"
    sym_short = symbol.rstrip("USDT")
    price_24h = snapshot.get("price_change_pct", 0)

    # ── Build core message ────────────────────────────────────────────────
    msg = (
        f"{whale_emoji} <b>WHALE INTELLIGENCE: #{sym_short}</b>\n"
        f"Score: <b>{score:.0f}/100</b> ({action_text})\n"
        f"Action: {action} ({net_dir} ${net_k:.0f}K)\n\n"
        f"<b>Analysis Breakdown:</b>\n"
    )

    # Execution style
    total_vol = execution.get("total_volume", 0)
    if total_vol > 0:
        smart_pct = execution.get("smart_volume", 0) / max(total_vol, 1) * 100
        msg += (
            f"🎯 Execution: {smart_pct:.0f}% smart positioning\n"
            f"   Smart: ${execution.get('smart_volume', 0) / 1000:.0f}K | "
            f"Dumb: ${execution.get('dumb_volume', 0) / 1000:.0f}K\n"
        )

    # Timing
    if timing_class not in ("NONE", "UNKNOWN"):
        msg += f"⏱ Timing: {timing_class.replace('_', ' ')}\n"
        if "buy_timing" in timing:
            msg += (
                f"   Buy: {timing['buy_timing']} ({timing.get('buy_score', 0):+d}) | "
                f"Sell: {timing.get('sell_timing', '?')} "
                f"({timing.get('sell_score', 0):+d})\n"
            )

    # Cross-market
    if arb_pattern not in ("NO_SPOT_MARKET", "NO_DATA", "LOW_VOLUME", "NEUTRAL"):
        msg += f"🔄 Cross-Market: {arb_pattern.replace('_', ' ')}\n"

    # Repetitive orders
    if rep_pat.get("detected"):
        pat_type = rep_pat.get("pattern", "UNKNOWN").replace("_", " ")
        msg += (
            f"🔁 Repetitive Orders: {pat_type} "
            f"({rep_pat.get('repetition_score', 0):.0f}%)\n"
        )
        sizes = rep_pat.get("dominant_sizes", [])[:3]
        if sizes:
            msg += f"   Sizes: {', '.join(f'${s / 1000:.0f}K' for s in sizes)}\n"

    # ── Enrichment layers ─────────────────────────────────────────────────
    micro_line, micro_meta = get_microstructure_context(symbol)
    sentiment_line = get_sentiment_divergence_message(symbol)
    absorption_line = get_absorption_context(symbol, price)
    liq_line = get_liquidation_context(symbol)
    liq_meta = get_liquidation_metadata(symbol)

    # Backtest stats (only if we have a direction)
    stats_line = ""
    stats: dict = {}
    if direction:
        stats = get_similar_alert_stats(
            alert_type="whale_intel",
            direction=direction,
            confidence="HIGH" if score >= 80 else "LOW",
        )
        stats_line = stats.get("message", "")

    # Market context footer
    msg += (
        f"\n<b>Market Context:</b>\n"
        f"Price: ${price:.6f} ({price_24h:+.2f}%)\n"
        f"Premium: {premium:+.3f}%\n"
        f"{micro_line}"
        f"{sentiment_line}"
        f"{absorption_line}"
        f"{liq_line}"
    )

    if score >= 80:
        msg += "✅ <b>Classification:</b> High-conviction institutional flow\n"
    else:
        msg += "⚠️ <b>Classification:</b> Low-conviction / retail-dominated flow\n"

    msg += stats_line

    _cooldowns.mark(symbol, "whale_intel")

    # ── Metadata ──────────────────────────────────────────────────────────
    meta: Dict[str, Any] = {
        "whale_score": score,
        "whale_classification": classification,
        "whale_timing_class": timing_class,
        "whale_arb_pattern": arb_pattern,
        "whale_net_amount_usd_k": net_k,
        "whale_repetitive_detected": rep_pat.get("detected", False),
        "whale_repetition_score": rep_pat.get("repetition_score"),
        "price_change_24h": price_24h,
        "backtest_sample_size": stats.get("sample_size", 0),
        "backtest_win_rate": stats.get("win_rate"),
        "kelly_fraction": stats.get("kelly_fraction"),
        "kelly_edge": stats.get("kelly_edge"),
    }
    meta.update(micro_meta)
    meta.update(liq_meta)

    return AlertSignal(
        alert_type="whale_intel",
        symbol=symbol,
        price=price,
        message=msg,
        confidence=Confidence.HIGH if score >= 80 else Confidence.LOW,
        direction=direction,
        track_performance=True,
        metadata=meta,
    )


# ---------------------------------------------------------------------------
# Detector 2.5 — Liquidation cascade (contrarian)
# ---------------------------------------------------------------------------

def detect_liquidation_cascade(
    snapshot: dict,
) -> Optional[AlertSignal]:
    """Emit a contrarian signal when a concentrated liquidation cascade is detected.

    Cascading liquidations often mark local extremes:
        • LONG liquidation cascade  → potential bottom → LONG signal
        • SHORT liquidation cascade → potential top    → SHORT signal

    Uses a tight 30-second clustering window.  Confidence is tiered
    by cascade magnitude ($100 K–$500 K LOW, $500 K–$1,000 K MEDIUM, $1,000 K+ HIGH).
    """
    symbol = snapshot["symbol"]
    price = snapshot["price"]
    cooldown_sec = 15 * 60  # 15-minute cooldown

    if not _cooldowns.is_ready(symbol, "liquidation_cascade", cooldown_sec):
        return None

    cascade = liq_detect_cascade(symbol, threshold_usd=100_000, time_window_seconds=30)
    if not cascade:
        return None

    # ── Direction (contrarian) ────────────────────────────────────────────
    if cascade["signal"] == "POTENTIAL_BOTTOM":
        direction = "long"
        emoji = "🟢"
        scenario = "Long liquidation cascade → fading sellers near potential bottom"
    elif cascade["signal"] == "POTENTIAL_TOP":
        direction = "short"
        emoji = "🔴"
        scenario = "Short liquidation cascade → fading buyers near potential top"
    else:
        return None

    # ── Confidence ────────────────────────────────────────────────────────
    total_usd = cascade["total_usd"]
    if total_usd >= 1_000_000:
        confidence = Confidence.HIGH
    elif total_usd >= 500_000:
        confidence = Confidence.MEDIUM
    else:
        confidence = Confidence.LOW

    # ── Stop loss ─────────────────────────────────────────────────────────
    stop_price, sl_line = _resolve_stop_loss(symbol, price, direction)

    # ── Enrichment layers ─────────────────────────────────────────────────
    micro_line, micro_meta = get_microstructure_context(symbol)
    sentiment_line = get_sentiment_divergence_message(symbol)
    absorption_line = get_absorption_context(symbol, price)

    stats = get_similar_alert_stats(
        alert_type="liquidation_cascade",
        direction=direction,
        confidence=confidence.value,
    )
    stats_line = stats.get("message", "")

    # ── Build message ─────────────────────────────────────────────────────
    total_k = total_usd / 1000
    sym_short = symbol.rstrip("USDT")
    price_24h = snapshot.get("price_change_pct", 0)
    premium = snapshot.get("premium", 0)
    funding = snapshot.get("funding_rate", 0)
    stars = "⭐" * (3 if confidence == Confidence.HIGH else 2 if confidence == Confidence.MEDIUM else 1)

    msg = (
        f"⚡ {emoji} <b>LIQUIDATION CASCADE: #{sym_short}</b>"
        f" {stars} {confidence.value}\n"
        f"Type: {cascade['cascade_type']}\n"
        f"{scenario}\n\n"
        f"<b>Cascade Details:</b>\n"
        f"Liquidations: {cascade['count']} events, ${total_k:.0f}K total\n"
        f"Signal: {cascade['signal'].replace('_', ' ')}\n\n"
        f"Price: ${price:.6f} ({price_24h:+.2f}%)\n"
        f"{sl_line}"
        f"Funding: {funding:+.4f}%\n"
        f"Premium: {premium:+.3f}%\n\n"
        f"{micro_line}"
        f"{sentiment_line}"
        f"{absorption_line}"
        f"{stats_line}"
    )

    _cooldowns.mark(symbol, "liquidation_cascade")

    # ── Metadata ──────────────────────────────────────────────────────────
    liq_meta = get_liquidation_metadata(symbol)
    meta: Dict[str, Any] = {
        "price_change_24h": price_24h,
        "cascade_signal": cascade["signal"],
        "backtest_sample_size": stats.get("sample_size", 0),
        "backtest_win_rate": stats.get("win_rate"),
        "kelly_fraction": stats.get("kelly_fraction"),
        "kelly_edge": stats.get("kelly_edge"),
    }
    meta.update(micro_meta)
    meta.update(liq_meta)

    return AlertSignal(
        alert_type="liquidation_cascade",
        symbol=symbol,
        price=price,
        message=msg,
        confidence=confidence,
        direction=direction,
        stop_loss=stop_price,
        track_performance=True,
        metadata=meta,
    )


# ---------------------------------------------------------------------------
# Detector registry
# ---------------------------------------------------------------------------

# Type alias — every detector has this call signature.
DetectorFn = Callable[[dict], Optional[AlertSignal]]

# Detectors evaluated on every snapshot (order = priority).
PRIMARY_DETECTORS: List[DetectorFn] = [
    detect_oi_divergence_15m,
]

# Fallback detectors — run only when no primary detector fired.
FALLBACK_DETECTORS: List[DetectorFn] = [
    detect_liquidation_cascade,
    detect_whale_intelligence,
]


# ---------------------------------------------------------------------------
# Engine entry-point
# ---------------------------------------------------------------------------

# Module-level references — set once via ``initialize_alert_engine``.
_bot = None
_collection_users = None


def initialize_alert_engine(bot_instance, users_collection) -> None:
    """Wire the engine to Telegram bot and MongoDB user collection."""
    global _bot, _collection_users
    _bot = bot_instance
    _collection_users = users_collection
    logger.info("Alert engine initialised (clean)")


async def check_alerts(
    snapshot: dict,
) -> None:
    """Main entry-point — evaluate all detectors against *snapshot*.

    Called once per symbol per monitoring cycle (~63 s).

    Flow
    ────
    1. Skip if no history for symbol yet (first snapshot).
    2. Run primary detectors; collect signals.
    3. If no primary signal, run fallback detectors.
    4. Persist current snapshot.
    5. For each signal → record analytics → fan-out to subscribers.
    """
    symbol = snapshot["symbol"]
    now = datetime.now()

    if not cache.symbol_history.get(symbol):
        cache.save_symbol_snapshot(snapshot, symbol)
        return

    # ── Run primary detectors ─────────────────────────────────────────────
    signals: List[AlertSignal] = []
    for detect in PRIMARY_DETECTORS:
        try:
            sig = detect(snapshot)
            if sig is not None:
                signals.append(sig)
        except Exception:
            logger.exception(
                "Detector %s raised for %s", detect.__name__, symbol,
            )

    # ── Fallback detectors (only when primaries are silent) ───────────────
    if not signals:
        for detect in FALLBACK_DETECTORS:
            try:
                sig = detect(snapshot)
                if sig is not None:
                    signals.append(sig)
            except Exception:
                logger.exception(
                    "Fallback %s raised for %s", detect.__name__, symbol,
                )

    # ── Persist snapshot ──────────────────────────────────────────────────
    cache.save_symbol_snapshot(snapshot, symbol)

    if not signals:
        return

    # ── Record analytics + deliver ────────────────────────────────────────
    from src.analytics import performance_analyzer, AlertMetrics

    users = await _collection_users.find({"subscribed": True}).to_list(length=None)

    for sig in signals:
        alert_dict = sig.to_dict()

        # Record in analytics if actionable (has stop + direction).
        if sig.stop_loss and sig.direction:
            alert_id = f"{sig.symbol}_{sig.alert_type}_{now.timestamp()}"
            alert_dict["analytics_alert_id"] = alert_id

            entry = sig.price
            stop_dist = abs(entry - sig.stop_loss)
            target = (
                entry + stop_dist * TARGET_RR_MULTIPLIER
                if sig.direction == "long"
                else entry - stop_dist * TARGET_RR_MULTIPLIER
            )

            metrics = AlertMetrics(
                alert_id=alert_id,
                symbol=sig.symbol,
                alert_type=sig.alert_type,
                timestamp=now,
                entry_price=entry,
                stop_loss=sig.stop_loss,
                target=target,
                direction=sig.direction,
                confidence=sig.confidence.value,
                divergence_type=sig.divergence_type,
                volume_ratio=sig.metadata.get("volume_ratio"),
                timeframe_alignment=sig.metadata.get("timeframe_alignment"),
                premium=snapshot.get("premium"),
                price_change_24h=sig.metadata.get("price_change_24h"),
                oi_change_15m=sig.metadata.get("oi_change_15m"),
                cvd_delta_1m=sig.metadata.get("cvd_delta_1m"),
                cvd_delta_5m=sig.metadata.get("cvd_delta_5m"),
                cvd_delta_15m=sig.metadata.get("cvd_delta_15m"),
                cvd_delta_1m_spot=sig.metadata.get("cvd_delta_1m_spot"),
                cvd_delta_5m_spot=sig.metadata.get("cvd_delta_5m_spot"),
                cvd_delta_15m_spot=sig.metadata.get("cvd_delta_15m_spot"),
                cvd_conviction=sig.metadata.get("cvd_conviction"),
                cvd_trap_ratio=sig.metadata.get("cvd_trap_ratio"),
                whale_repetitive_detected=sig.metadata.get(
                    "whale_repetitive_detected",
                ),
                whale_repetition_score=sig.metadata.get(
                    "whale_repetition_score",
                ),
                microstructure_clustering=sig.metadata.get(
                    "microstructure_clustering",
                ),
                liquidation_cascade_detected=sig.metadata.get(
                    "liquidation_cascade_detected", False,
                ),
                liquidation_cascade_type=sig.metadata.get(
                    "liquidation_cascade_type",
                ),
                liquidation_cascade_count=sig.metadata.get(
                    "liquidation_cascade_count", 0,
                ),
                liquidation_cascade_total_usd=sig.metadata.get(
                    "liquidation_cascade_total_usd", 0,
                ),
                outcome="ACTIVE",
            )
            performance_analyzer.record_alert(metrics)

        # Fan-out to all subscribers.
        stop_loss_data = None
        if sig.stop_loss and sig.direction:
            stop_loss_data = {
                "symbol": sig.symbol,
                "alert_type": sig.alert_type,
                "entry_price": sig.price,
                "stop_loss": sig.stop_loss,
                "direction": sig.direction,
                "confidence": sig.confidence.value,
                "analytics_alert_id": alert_dict.get("analytics_alert_id"),
            }

        for user in users:
            try:
                await send_alert(user["user_id"], sig.message, stop_loss_data)
            except Exception:
                logger.warning(
                    "Failed to deliver %s alert for %s to user %s",
                    sig.alert_type,
                    sig.symbol,
                    user["user_id"],
                    exc_info=True,
                )
