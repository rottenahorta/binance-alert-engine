"""
Market Microstructure Analysis

Aggregates low-level order-flow detectors (layering, fleeting liquidity,
resilience, iceberg orders, trade clustering, price-impact asymmetry,
VPIN) into a single context snapshot and a one-line summary string ready
for inclusion in alert messages.

All detectors are **observational only** — they enrich alerts with
structural context but never modify confidence or direction.

Detectors 8–10 (quote stuffing, spread decomposition, market-maker
presence) are stubbed and will be enabled once the corresponding cache
buffers are wired.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from src.core import cache

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Sub-detectors (1–7)
# ---------------------------------------------------------------------------

def detect_layering(symbol: str) -> Optional[dict]:
    """Detect coordinated multi-level spoofing (3+ PULLED orders, same side, 5 min).

    Layering = fake liquidity placed on one side and removed before
    execution to push price in the opposite direction.
    """
    events = cache.absorption_events.get(symbol)
    if not events:
        return None

    window = datetime.now() - timedelta(seconds=300)
    recent = [e for e in events
              if e.get("event_type") == "PULLED"
              and (e.get("timestamp") or datetime.min) >= window]

    if len(recent) < 3:
        return None

    buckets = {}
    for e in recent:
        key = (e.get("market", "perp"), e.get("side", ""))
        buckets.setdefault(key, []).append(e)

    for (market, side), pulls in buckets.items():
        if len(pulls) < 3:
            continue
        total_usd = sum(e.get("size_usd", 0) for e in pulls)
        dists = [e.get("distance_pct", 0) for e in pulls if e.get("distance_pct")]
        return {
            "market": market,
            "side": side,
            "direction": "BULLISH FAKE" if side == "bid" else "BEARISH FAKE",
            "levels_pulled": len(pulls),
            "total_size_usd": total_usd,
            "distance_range": (min(dists), max(dists)) if dists else (0, 0),
        }
    return None


def calculate_fleeting_liquidity_ratio(
    symbol: str,
    lookback_hours: float = 1,
) -> Optional[dict]:
    """Measure what fraction of placed liquidity is pulled before fill.

    A high fleeting ratio (> 50 %) signals unreliable order-book depth.
    """
    events = cache.absorption_events.get(symbol)
    if not events:
        return None

    cutoff = datetime.now() - timedelta(hours=lookback_hours)
    recent = [e for e in events if (e.get("timestamp") or datetime.min) >= cutoff]
    if len(recent) < 5:
        return None

    def _ratio_for(market: str) -> Optional[dict]:
        sub = [e for e in recent if e.get("market", "perp") == market]
        if not sub:
            return None
        pulled = sum(1 for e in sub if e["event_type"] == "PULLED")
        total = len(sub)
        ratio = pulled / total if total else 0
        return {
            "overall_ratio": ratio,
            "pulled_count": pulled,
            "total_events": total,
            "classification": "UNRELIABLE" if ratio > 0.5 else "NORMAL",
        }

    return {"perp": _ratio_for("perp"), "spot": _ratio_for("spot")}


def calculate_order_book_resilience(symbol: str) -> Optional[dict]:
    """Average recovery time (seconds) after absorption events.

    FRAGILE = avg recovery > 30 s — depth does not replenish quickly.
    """
    events = cache.absorption_events.get(symbol)
    if not events:
        return None

    cutoff = datetime.now() - timedelta(hours=1)
    absorbed = [e for e in events
                if e.get("event_type") == "ABSORBED"
                and (e.get("timestamp") or datetime.min) >= cutoff
                and e.get("recovery_seconds")]

    if len(absorbed) < 3:
        return None

    avg_sec = sum(e["recovery_seconds"] for e in absorbed) / len(absorbed)
    return {
        "avg_recovery_seconds": avg_sec,
        "sample_size": len(absorbed),
        "classification": "FRAGILE" if avg_sec > 30 else "RESILIENT",
    }


def detect_iceberg_orders(symbol: str, lookback_hours: int = 1) -> Optional[dict]:
    """Detect iceberg orders — hidden liquidity that keeps refilling.

    Pattern: repeated BROKEN events at the same (price, side, market)
    level where cumulative fills exceed 3× the initial visible size.
    Iceberg orders continuously replenish after each fill, showing up
    as clusters of BROKEN absorption events at the same price.

    Threshold: refill_count >= 3 AND cumulative_filled > visible_size * 3.
    """
    if symbol not in cache.iceberg_tracking:
        cache.iceberg_tracking[symbol] = {}

    tracking = cache.iceberg_tracking[symbol]
    events = cache.absorption_events.get(symbol)
    if not events:
        return None

    current_time = datetime.now()
    window_start = current_time - timedelta(hours=lookback_hours)

    # Build tracking from BROKEN events (order filled, price continued through)
    for event in events:
        try:
            if event.get('timestamp', datetime.min) < window_start:
                continue
            if event.get('event_type') != 'BROKEN':
                continue

            ev_price = event.get('price')
            side = event.get('side')
            size_usd = event.get('size_usd')
            market = event.get('market', 'perp')
            timestamp = event.get('timestamp')

            if not all([ev_price, side, size_usd, timestamp]):
                logger.warning(
                    "Malformed absorption event for %s: %s (iceberg detection skipped)",
                    symbol, event,
                )
                continue

            key = (ev_price, side, market)
            if key not in tracking:
                tracking[key] = {
                    'price': ev_price,
                    'side': side,
                    'market': market,
                    'visible_size': size_usd,
                    'cumulative_filled': size_usd,
                    'refill_count': 1,
                    'first_seen': timestamp,
                }
            else:
                tracking[key]['cumulative_filled'] += size_usd
                tracking[key]['refill_count'] += 1
        except (KeyError, TypeError) as exc:
            logger.warning("Invalid event in iceberg detection for %s: %s", symbol, exc)
            continue

    # Expire stale entries beyond the lookback window
    stale = [
        k for k, v in tracking.items()
        if (current_time - v['first_seen']).total_seconds() > lookback_hours * 3600
    ]
    for k in stale:
        del tracking[k]

    # Icebergs: 3+ refills AND cumulative > 3× original visible size
    icebergs = [
        info for info in tracking.values()
        if info['refill_count'] >= 3
        and info['cumulative_filled'] > info['visible_size'] * 3
    ]

    if not icebergs:
        return None

    logger.info("%s: %d iceberg order(s) detected in last %dh", symbol, len(icebergs), lookback_hours)
    return {'total_icebergs': len(icebergs), 'levels': icebergs}


def analyze_trade_clustering(symbol: str) -> Optional[dict]:
    """Classify trade arrival as SCATTERED vs HIGHLY CLUSTERED.

    Computes the coefficient of variation on inter-trade intervals;
    CV > 1.5 = bursty (algorithmic) execution.
    """
    cvd = cache.cvd_data.get(symbol)
    if not cvd:
        return None
    trades = cvd.get("trades")
    if not trades or len(trades) < 20:
        return None

    diffs = []
    sorted_trades = sorted(trades, key=lambda t: t.get("time", datetime.min))
    for i in range(1, len(sorted_trades)):
        dt = (sorted_trades[i].get("time", datetime.min) - sorted_trades[i - 1].get("time", datetime.min)).total_seconds()
        if dt > 0:
            diffs.append(dt)

    if len(diffs) < 10:
        return None

    mean = sum(diffs) / len(diffs)
    if mean == 0:
        return None
    variance = sum((d - mean) ** 2 for d in diffs) / len(diffs)
    cv = variance ** 0.5 / mean

    classification = "HIGHLY CLUSTERED" if cv > 1.5 else "SCATTERED"
    return {"cv": cv, "classification": classification, "sample_size": len(diffs)}


def calculate_price_impact_asymmetry(symbol: str) -> Optional[dict]:
    """Compare buy-side vs sell-side price impact.

    A ratio > 1.5 → buys move price more (BUYER_DOMINANT); < 0.67 →
    sells move price more (SELLER_DOMINANT).
    """
    cvd = cache.cvd_data.get(symbol)
    if not cvd:
        return None
    trades = cvd.get("trades")
    if not trades or len(trades) < 30:
        return None

    buy_impacts: list[float] = []
    sell_impacts: list[float] = []

    for trade in trades:
        impact = abs(trade.get("price_impact_pct", 0))
        if impact == 0:
            continue
        if trade.get("is_buyer_maker"):
            sell_impacts.append(impact)
        else:
            buy_impacts.append(impact)

    if not buy_impacts or not sell_impacts:
        return None

    avg_buy = sum(buy_impacts) / len(buy_impacts)
    avg_sell = sum(sell_impacts) / len(sell_impacts)
    ratio = avg_buy / avg_sell if avg_sell else 0.0

    if ratio > 1.5:
        cls = "BUYER_DOMINANT"
    elif ratio < 0.67:
        cls = "SELLER_DOMINANT"
    else:
        cls = "BALANCED"

    return {"asymmetry_ratio": ratio, "classification": cls}


def calculate_vpin(
    symbol: str,
    bucket_size_usd: float = 500_000,
) -> Optional[dict]:
    """Volume-synchronised Probability of Informed Trading.

    Partitions recent trades into fixed-USD buckets and measures the
    fraction of directional volume.  VPIN > 0.7 → TOXIC (informed
    traders dominating flow).
    """
    cvd = cache.cvd_data.get(symbol)
    if not cvd:
        return None
    trades = cvd.get("trades")
    if not trades or len(trades) < 50:
        return None

    vpin_store = cache.vpin_data.setdefault(symbol, {"buckets": []})

    bucket_buy = 0.0
    bucket_sell = 0.0
    bucket_total = 0.0

    for trade in trades:
        usd = trade.get("quantity", 0) * trade.get("price", 0)
        if trade.get("is_buyer_maker"):
            bucket_sell += usd
        else:
            bucket_buy += usd
        bucket_total += usd

        if bucket_total >= bucket_size_usd:
            direction_pct = abs(bucket_buy - bucket_sell) / bucket_total if bucket_total else 0
            vpin_store["buckets"].append(direction_pct)
            bucket_buy = bucket_sell = bucket_total = 0.0

    # Keep trailing window
    vpin_store["buckets"] = vpin_store["buckets"][-50:]

    buckets = vpin_store["buckets"]
    if len(buckets) < 5:
        return None

    vpin_val = sum(buckets) / len(buckets)
    if vpin_val > 0.7:
        cls = "TOXIC"
    elif vpin_val > 0.5:
        cls = "ELEVATED"
    else:
        cls = "NORMAL"

    return {"vpin": vpin_val, "classification": cls, "bucket_count": len(buckets)}


# ---------------------------------------------------------------------------
# Aggregate API
# ---------------------------------------------------------------------------

def analyze_microstructure(symbol: str) -> Dict[str, Any]:
    """Run all available sub-detectors and return a merged context dict.

    Keys match the original ``analyze_microstructure_context()`` schema
    so downstream consumers (analytics, backtest) need no changes.
    """
    ctx: Dict[str, Any] = {}
    try:
        ctx["layering"] = detect_layering(symbol)
        ctx["fleeting_liquidity"] = calculate_fleeting_liquidity_ratio(symbol)
        ctx["resilience"] = calculate_order_book_resilience(symbol)
        ctx["icebergs"] = detect_iceberg_orders(symbol)
        ctx["trade_clustering"] = analyze_trade_clustering(symbol)
        ctx["price_impact_asymmetry"] = calculate_price_impact_asymmetry(symbol)
        ctx["vpin"] = calculate_vpin(symbol)
    except Exception:
        logger.exception("Microstructure analysis failed for %s", symbol)
    return ctx


def get_microstructure_context(symbol: str) -> tuple[str, Dict[str, Any]]:
    """Analyse microstructure once and return both a summary line and flat metadata.

    Returns:
        ``(summary_line, metadata_dict)``
        *summary_line* is empty when nothing notable is detected.
        *metadata_dict* contains flat fields suitable for ``AlertSignal.metadata``.
    """
    try:
        ms = analyze_microstructure(symbol)
    except Exception:
        logger.exception("Microstructure analysis failed for %s", symbol)
        return "", {}

    # ── Build summary line ────────────────────────────────────────────────
    parts: list[str] = []

    if ms.get("layering"):
        ly = ms["layering"]
        parts.append(
            f"Layering {ly['levels_pulled']}{ly['side'][0].upper()} "
            f"${ly['total_size_usd'] / 1000:.0f}K"
        )

    fl = ms.get("fleeting_liquidity") or {}
    perp_fl = fl.get("perp")
    if perp_fl and perp_fl.get("classification") == "UNRELIABLE":
        parts.append(f"Fleeting {perp_fl['overall_ratio'] * 100:.0f}%")

    res = ms.get("resilience")
    if res and res.get("classification") == "FRAGILE":
        parts.append(f"Fragile {res['avg_recovery_seconds']:.0f}s")

    ice = ms.get("icebergs")
    if ice:
        parts.append(f"Icebergs {ice['total_icebergs']}")

    cl = ms.get("trade_clustering")
    if cl and cl.get("classification") == "HIGHLY CLUSTERED":
        parts.append("AlgoCluster")

    imp = ms.get("price_impact_asymmetry")
    if imp and imp.get("classification") != "BALANCED":
        parts.append(
            f"Impact {imp['asymmetry_ratio']:.1f}x "
            f"{imp['classification'][:4]}"
        )

    vp = ms.get("vpin")
    if vp and vp.get("classification") in ("TOXIC", "ELEVATED"):
        parts.append(f"VPIN {vp['vpin']:.2f} {vp['classification']}")

    summary_line = ""
    if parts:
        summary_line = "\U0001f52c " + " | ".join(parts) + "\n"

    # ── Build flat metadata ───────────────────────────────────────────────
    metadata: Dict[str, Any] = {
        "microstructure_clustering": cl.get("classification") if cl else None,
        "vpin_value": vp.get("vpin") if vp else None,
        "vpin_classification": vp.get("classification") if vp else None,
        "price_impact_asymmetry": imp.get("asymmetry_ratio") if imp else None,
        "layering_detected": ms.get("layering") is not None,
        "iceberg_count": (ms.get("icebergs") or {}).get("total_icebergs", 0),
    }

    return summary_line, metadata
