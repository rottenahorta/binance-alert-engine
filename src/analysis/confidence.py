"""Confidence scoring and validator functions for alerts"""
from datetime import datetime, timedelta
from typing import Dict, Optional
import logging

logger = logging.getLogger(__name__)


def analyze_oi_confidence(
    oi_change_pct: float, 
    current_volume: float, 
    avg_volume_24h: float, 
    cvd_conviction: float = None, 
    price_change_24h: float = 0, 
    premium: float = 0
) -> dict:
    """Analyze OI change with volume correlation to determine confidence and scenario."""
    
    if avg_volume_24h is None or avg_volume_24h == 0 or current_volume == 0:
        return {
            "confidence": None,
            "confidence_stars": "",
            "scenario": "Insufficient volume history for confidence analysis",
            "volume_ratio": None,
            "conviction_note": ""
        }
    
    volume_ratio = current_volume / avg_volume_24h
    
    if oi_change_pct > 3:
        if volume_ratio > 3.0 and cvd_conviction is not None and cvd_conviction >= 5:
            result = {
                "confidence": "HIGH",
                "confidence_stars": "⭐⭐⭐",
                "scenario": "New positions opening - genuine accumulation with strong conviction",
                "volume_ratio": volume_ratio,
                "conviction_note": ""
            }
        elif volume_ratio > 2.0 and cvd_conviction is not None and cvd_conviction > 15 and -3.0 < price_change_24h < 10.0:
            result = {
                "confidence": "HIGH",
                "confidence_stars": "⭐⭐⭐",
                "scenario": "New positions opening - genuine accumulation with strong conviction",
                "volume_ratio": volume_ratio,
                "conviction_note": ""
            }
        elif volume_ratio > 1.5:
            result = {
                "confidence": "MEDIUM",
                "confidence_stars": "⭐⭐",
                "scenario": "New positions opening - moderate conviction activity",
                "volume_ratio": volume_ratio,
                "conviction_note": ""
            }
        else:
            result = {
                "confidence": "LOW",
                "confidence_stars": "⭐",
                "scenario": "Position transfers - whale shuffling with low volume (suspicious)",
                "volume_ratio": volume_ratio,
                "conviction_note": ""
            }
    elif oi_change_pct < -3:
        if volume_ratio > 2.0 and cvd_conviction is not None and cvd_conviction > 15:
            result = {
                "confidence": "HIGH",
                "confidence_stars": "⭐⭐⭐",
                "scenario": "Positions closing - liquidations or profit-taking with high volume",
                "volume_ratio": volume_ratio,
                "conviction_note": ""
            }
        elif volume_ratio > 1.4 and cvd_conviction is not None and cvd_conviction > 15:
            result = {
                "confidence": "MEDIUM",
                "confidence_stars": "⭐⭐",
                "scenario": "Positions closing - moderate liquidation/exit activity",
                "volume_ratio": volume_ratio,
                "conviction_note": ""
            }
        else:
            result = {
                "confidence": "LOW",
                "confidence_stars": "⭐",
                "scenario": "Position transfers - low volume OI decrease (unusual pattern)",
                "volume_ratio": volume_ratio,
                "conviction_note": ""
            }
    else:
        result = {
            "confidence": "LOW",
            "confidence_stars": "⭐",
            "scenario": "Normal market activity - standard trading patterns",
            "volume_ratio": volume_ratio,
            "conviction_note": ""
        }
    
    # Apply volume-based confidence degradation
    if volume_ratio <= 1.0:
        if result["confidence"] == "HIGH":
            result["confidence"] = "MEDIUM"
            result["confidence_stars"] = "⭐⭐"
        elif result["confidence"] == "MEDIUM":
            result["confidence"] = "LOW"
            result["confidence_stars"] = "⭐"
        
        if result["confidence"] != "HIGH":
            result["scenario"] += " (weak volume: ≤1.0x avg). Confidence degraded."
    
    # Apply conviction-based adjustments
    conviction_note = ""
    original_confidence = result["confidence"]
    
    if cvd_conviction is not None:
        if cvd_conviction < 1.5:
            conviction_note = f"⚠️ Conviction degraded: {original_confidence}→LOW (near 0% CVD = no directional flow)"
            result["scenario"] += " ⚠️ (near 0% conviction - directionless chop)"
            if result["confidence"] in ["HIGH", "MEDIUM"]:
                result["confidence"] = "LOW"
                result["confidence_stars"] = "⭐"
        
        elif 2 <= cvd_conviction <= 15 and result["confidence"] == "LOW":
            if cvd_conviction < 12 and price_change_24h < -5:
                pass  # Keep as LOW
            elif volume_ratio < 0.95:
                pass  # Keep as LOW
            elif premium < -4:
                pass  # Keep as LOW
            else:
                result["confidence"] = "MEDIUM"
                result["confidence_stars"] = "⭐⭐"
                conviction_note = f"📊 Conviction adjusted: {original_confidence}→MEDIUM (stealth {cvd_conviction:.0f}%)"
    
    result["conviction_note"] = conviction_note
    return result


def get_priority_emoji(confidence: str) -> str:
    """Get priority emoji based on confidence level"""
    if confidence == "HIGH":
        return "🔥"
    elif confidence == "MEDIUM":
        return "⚠️"
    else:
        return "📢"