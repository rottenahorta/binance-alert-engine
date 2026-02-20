"""Background Task Management

Manages long-running background tasks for the trading bot:
- Sentiment divergence monitoring
"""

import asyncio
import logging
from typing import Set

logger = logging.getLogger(__name__)

# ============================================================================
# SENTIMENT DIVERGENCE MONITOR
# ============================================================================

async def sentiment_divergence_background_task(tracked_symbols: Set[str], check_sentiment_divergence_func):
    """Monitor sentiment divergence for all symbols (60 symbols per 2-minute cycle)
    
    Checks 60 symbols at a time with rate limiting to avoid API overload.
    
    Args:
        tracked_symbols: Set of symbols to monitor
        check_sentiment_divergence_func: Coroutine function to check divergence
    """
    symbol_index = 0
    
    while True:
        try:
            if not tracked_symbols:
                await asyncio.sleep(60)
                continue
            
            # Get batch of 60 symbols to check
            symbols_list = list(tracked_symbols)
            batch = []
            for _ in range(60):
                if symbol_index >= len(symbols_list):
                    symbol_index = 0
                batch.append(symbols_list[symbol_index])
                symbol_index += 1
            
            # Check each symbol with 1-second rate limiting
            for symbol in batch:
                try:
                    await check_sentiment_divergence_func(symbol)
                    await asyncio.sleep(1)  # Rate limit to 1 check/second
                except Exception as e:
                    logger.error(f"Sentiment divergence check failed for {symbol}: {e}")
            
            # Wait 2 minutes before next cycle
            await asyncio.sleep(120)
            
        except asyncio.CancelledError:
            logger.info("Sentiment divergence task: Cancelled")
            break
        except Exception as e:
            logger.error(f"Sentiment divergence task error: {e}", exc_info=True)
            await asyncio.sleep(60)



