"""Sentiment analysis and divergence detection"""
import asyncio
import aiohttp
import logging
from datetime import datetime
from typing import Optional, Dict

# Import API function
from src.binance.api import get_sentiment_ratios
from src.core import cache
from src.core.cache import sentiment_divergence_events, sentiment_divergence_cooldowns
from config import ALERT_COOLDOWN_MINUTES

logger = logging.getLogger(__name__)


async def check_sentiment_divergence(symbol: str):
    """Check for top trader vs global sentiment divergence
    
    Two patterns:
    1. Top traders SHORT (ratio < 1) + Global LONG (ratio > 1) = SMART_MONEY_SHORT
    2. Top traders LONG (ratio > 1) + Global SHORT (ratio < 1) = SMART_MONEY_LONG
    """
    current_time = datetime.now()
    last_check = sentiment_divergence_cooldowns.get(symbol)
    if last_check and (current_time - last_check).total_seconds() < ALERT_COOLDOWN_MINUTES * 60:
        return

    # Reuse shared session from monitoring loop when available
    session = cache.http_session or aiohttp.ClientSession()
    own_session = cache.http_session is None
    try:
        ratios = await get_sentiment_ratios(session, symbol)
    finally:
        if own_session:
            await session.close()
    
    if not ratios:
        return
    
    top_ratio = ratios['top_trader_ratio']
    global_ratio = ratios['global_ratio']
    current_time = datetime.now()
    
    # Check for divergence patterns
    divergence_detected = False
    divergence_type = None
    
    if top_ratio < 1 and global_ratio > 1:
        # Top traders net SHORT, retail net LONG
        divergence_detected = True
        divergence_type = 'SMART_MONEY_SHORT'
    elif top_ratio > 1 and global_ratio < 1:
        # Top traders net LONG, retail net SHORT
        divergence_detected = True
        divergence_type = 'SMART_MONEY_LONG'
    
    if divergence_detected:
        # Store for message integration (5min expiry)
        sentiment_divergence_events[symbol] = {
            'timestamp': current_time,
            'divergence_type': divergence_type,
            'top_ratio': top_ratio,
            'global_ratio': global_ratio
        }
        
        logger.info(f"Sentiment divergence detected for {symbol}: {divergence_type}, top={top_ratio:.2f}, global={global_ratio:.2f}")


def get_sentiment_divergence_message(symbol: str) -> str:
    """Get sentiment divergence message if recent event detected (5min window)
    
    Returns empty string if no divergence, otherwise formatted message line.
    
    Args:
        symbol: Symbol to check
    
    Returns:
        Formatted message string or empty string
    """
    if symbol not in sentiment_divergence_events:
        return ""
    
    event = sentiment_divergence_events[symbol]
    age_seconds = (datetime.now() - event['timestamp']).total_seconds()
    
    if age_seconds > 300:  # 5min expiry
        return ""
    
    divergence_type = event['divergence_type']
    top_ratio = event['top_ratio']
    global_ratio = event['global_ratio']
    
    if divergence_type == 'SMART_MONEY_SHORT':
        emoji = "🐻"
        signal = "Smart $ SHORT"
    else:
        emoji = "🐂"
        signal = "Smart $ LONG"
    
    return f"{emoji} Sentiment Divergence: {signal} (Top: {top_ratio:.2f}, Global: {global_ratio:.2f})\n"
