"""Bot lifecycle orchestration - graceful shutdown, monitoring loop, symbol management"""
import asyncio
import signal
import platform
import logging
import aiohttp
from datetime import datetime, timedelta
from typing import Dict, Set, List, Optional
from collections import deque

# Import binance API functions
from src.binance.api import get_binance_open_interest, get_orderbook_imbalance
from config import MAX_CONCURRENT_REQUESTS

# Import alert and monitoring functions
from src.alerts.alert_engine import check_alerts
from src.monitoring.position_management import (
    check_exits_for_strategy,
    monitor_target_hits,
)
from src.monitoring.liquidity import track_liquidity_absorption

logger = logging.getLogger(__name__)

# Import cache module for shared data
from src.core import cache

# Import persistence and API functions
from src.storage.persistence import save_history_to_disk, save_stop_loss_tracking, save_whale_alerts_to_disk
from src.binance.api import get_binance_symbols, get_binance_spot_symbols

# Graceful shutdown control
shutdown_requested = False
shutdown_count = 0

# Batch distribution for staggered OI fetching
symbol_batches: Dict[int, List[str]] = {}
last_orderbook_snapshot_time: Dict[str, datetime] = {}
last_symbol_refresh: Optional[datetime] = None


def signal_handler(sig=None, frame=None):
    """Handle SIGINT/SIGTERM gracefully"""
    global shutdown_requested, shutdown_count
    shutdown_count += 1
    
    if shutdown_count >= 2:
        logger.warning("Force shutdown requested (Ctrl+C x2), exiting immediately")
        import sys
        sys.exit(1)
    
    shutdown_requested = True
    logger.info("Shutdown requested (press Ctrl+C again to force)...")
    logger.info("Saving state and stopping bot gracefully...")


def register_signal_handlers():
    """Register OS signal handlers for graceful shutdown"""
    try:
        if platform.system() != 'Windows':
            signal.signal(signal.SIGINT, signal_handler)
            signal.signal(signal.SIGTERM, signal_handler)
            logger.info("Signal handlers registered (SIGINT/SIGTERM)")
        else:
            signal.signal(signal.SIGINT, signal_handler)
            logger.info("Signal handler registered (SIGINT for Windows)")
    except Exception as e:
        logger.warning(f"Could not register signal handlers: {e}")


def initialize_symbol_batches(tracked_list: List[str], batch_count: int = 5):
    """Distribute symbols into batches for staggered OI fetching"""
    global symbol_batches
    
    symbol_batches = {}
    batch_size = len(tracked_list) // batch_count
    
    for batch_idx in range(batch_count):
        start = batch_idx * batch_size
        end = start + batch_size if batch_idx < batch_count - 1 else len(tracked_list)
        symbol_batches[batch_idx] = tracked_list[start:end]
    
    logger.info(f"Symbol batches initialized: {batch_count} batches, ~{batch_size} symbols each")


async def periodic_cleanup():
    """Periodic cleanup tasks - runs every 1 hour"""
    logger.info("Starting periodic cleanup task (runs every 1 hour)")
    
    # Wait 1 hour before first cleanup (let data accumulate)
    await asyncio.sleep(3600)
    
    # Measure memory before first cleanup
    from src.core.monitoring import calculate_memory_usage
    stats_before = calculate_memory_usage()
    logger.info(f"[Memory] Before first cleanup: {stats_before['TOTAL']['mb']:.1f} MB")
    
    while True:
        try:
            logger.info("Running comprehensive cache cleanup...")
            
            # Call master cleanup function (includes CVD, alerts, cooldowns, websocket, liquidity)
            cache.cleanup_old_data()
            
            # Log memory after cleanup
            stats_after = calculate_memory_usage()
            freed_mb = stats_before['TOTAL']['mb'] - stats_after['TOTAL']['mb']
            logger.info(f"[Memory] After cleanup: {stats_after['TOTAL']['mb']:.1f} MB (freed {freed_mb:.1f} MB)")
            
            # Log specific structure changes if significant
            for key in ['analytics_alerts', 'stop_loss_tracking', 'tracking_dicts']:
                before = stats_before.get(key, {}).get('mb', 0)
                after = stats_after.get(key, {}).get('mb', 0)
                diff = before - after
                if abs(diff) > 0.1:
                    logger.info(f"[Memory]   {key}: {before:.1f} → {after:.1f} MB ({diff:+.1f} MB)")
            
            # Update baseline for next comparison
            stats_before = stats_after
            
            logger.info("Periodic cleanup complete")
            
            # Wait 1 hour between cleanups
            await asyncio.sleep(3600)
        
        except Exception as e:
            logger.error(f"Error in periodic cleanup: {e}", exc_info=True)
            await asyncio.sleep(600)  # Retry after 10 minutes on error


async def refresh_symbols_periodically():
    """Refresh symbol list every 8 hours to catch new listings and delistings"""
    global last_symbol_refresh
    
    from config import SYMBOL_REFRESH_HOURS
    
    while True:
        try:
            await asyncio.sleep(SYMBOL_REFRESH_HOURS * 3600)
            
            logger.info("Refreshing symbol list from Binance...")
            
            # Reuse shared session if available, otherwise create a temporary one
            own_session = cache.http_session is None
            session = cache.http_session or aiohttp.ClientSession()
            try:
                # Fetch both perpetual and spot symbols
                perp_task = get_binance_symbols(session)
                spot_task = get_binance_spot_symbols(session)
                symbols, spot_syms = await asyncio.gather(perp_task, spot_task)
                
                if symbols:
                    new_symbols = set(symbols) - cache.tracked_symbols
                    delisted_symbols = cache.tracked_symbols - set(symbols)
                    
                    if new_symbols:
                        logger.info(f"Found {len(new_symbols)} new symbols to track: {list(new_symbols)[:5]}...")
                        cache.tracked_symbols.update(new_symbols)
                        initialize_symbol_batches(list(cache.tracked_symbols), 5)
                    elif delisted_symbols:
                        logger.info(f"Detected {len(delisted_symbols)} delisted symbols: {list(delisted_symbols)}")
                        for symbol in delisted_symbols:
                            cache.tracked_symbols.discard(symbol)
                            # Check if symbol has open position
                            for archive_msg_id, track_data in cache.stop_loss_tracking.items():
                                if track_data.get('symbol') == symbol and track_data.get('position_state') == 'ACTIVE':
                                    logger.warning(f"⚠️ DELISTED SYMBOL WITH OPEN POSITION: {symbol} (archive_id: {archive_msg_id})")
                        initialize_symbol_batches(list(cache.tracked_symbols), 5)
                    else:
                        logger.info(f"No new symbols found, still tracking {len(cache.tracked_symbols)} symbols")
                    
                    last_symbol_refresh = datetime.now()
                else:
                    logger.warning("Failed to refresh symbol list, keeping existing symbols")
                
                # Update spot symbols for premium alert filtering
                if spot_syms:
                    cache.spot_symbols.clear()
                    cache.spot_symbols.update(spot_syms)
                    logger.info(f"Updated spot symbols list: {len(cache.spot_symbols)} symbols with spot markets")
            finally:
                if own_session:
                    await session.close()
                    
        except Exception as e:
            logger.error(f"Error in symbol refresh task: {e}")


async def monitor_symbols():
    """Main monitoring loop - combine WebSocket data with OI polling (63s cycles)"""
    global last_orderbook_snapshot_time, last_symbol_refresh, shutdown_requested
    
    logger.info("Starting symbol monitoring loop (WebSocket + OI polling)")
    logger.info("Waiting 12 seconds for WebSocket streams to receive initial data...")
    await asyncio.sleep(12)
    
    cycle_count = 0
    
    # Create a single HTTP session for all monitoring cycles
    cache.http_session = aiohttp.ClientSession()
    session = cache.http_session
    
    try:
      while True:
        try:
            if shutdown_requested:
                logger.info("Shutdown requested, saving state")
                save_history_to_disk()
                save_stop_loss_tracking()
                save_whale_alerts_to_disk()
                logger.info("State saved, exiting gracefully")
                return
            
            tracked_symbols_list = list(cache.tracked_symbols)
            if not tracked_symbols_list:
                logger.info("No symbols tracked, sleeping 60s")
                await asyncio.sleep(60)
                continue
            
            if cycle_count == 0:
                initialize_symbol_batches(tracked_symbols_list, 5)
            
            logger.info(f"Monitoring {len(tracked_symbols_list)} symbols | WS: {len(cache.ws_ticker_data)} tickers, {len(cache.ws_funding_data)} funding")
            
            start_time = datetime.now()
            orderbook_fetch_count = 0
            
            if cycle_count >= 1 and symbol_batches:
                batch_being_fetched = cycle_count % 5
                batch_size = len(symbol_batches.get(batch_being_fetched, []))
                logger.info(f"[Stagger] Cycle {cycle_count}: Fetching order books for batch {batch_being_fetched} ({batch_size} symbols)")
            
            semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
            
            async def fetch_oi_with_limit(symbol):
                async with semaphore:
                    await asyncio.sleep(0.05)
                    return await get_binance_open_interest(session, symbol)
            
            tasks = [fetch_oi_with_limit(symbol) for symbol in tracked_symbols_list]
            oi_results = await asyncio.gather(*tasks, return_exceptions=True)
            
            success_count = 0
            failed_count = 0
            ws_missing_count = 0
            
            for i, symbol in enumerate(tracked_symbols_list):
                if shutdown_requested:
                    logger.info(f"Shutdown: processed {success_count}/{len(tracked_symbols_list)}")
                    return
                
                oi_data = oi_results[i]
                if isinstance(oi_data, Exception) or not oi_data or symbol not in cache.ws_ticker_data or symbol not in cache.ws_funding_data:
                    if isinstance(oi_data, Exception):
                        failed_count += 1
                    else:
                        ws_missing_count += 1
                    continue
                
                ticker = cache.ws_ticker_data[symbol]
                funding = cache.ws_funding_data[symbol]
                
                if not all(k in ticker for k in ['price', 'price_change_pct']) or not all(k in funding for k in ['funding_rate', 'mark_price']):
                    ws_missing_count += 1
                    continue
                
                if 'open_interest' not in oi_data:
                    failed_count += 1
                    continue
                
                imbalance_perp = 1.0
                imbalance_spot = 1.0
                
                if cycle_count >= 1 and symbol_batches:
                    batch_offset = cycle_count % 5
                    if symbol in symbol_batches.get(batch_offset, []):
                        orderbook_fetch_count += 1
                        async with semaphore:
                            imbalance_perp_data = await get_orderbook_imbalance(session, symbol, ticker['price'], is_futures=True)
                            imbalance_perp = imbalance_perp_data['imbalance'] if imbalance_perp_data else 1.0

                        if symbol in cache.spot_symbols:
                            orderbook_fetch_count += 1
                            async with semaphore:
                                imbalance_spot_data = await get_orderbook_imbalance(session, symbol, ticker['price'], is_futures=False)
                                imbalance_spot = imbalance_spot_data['imbalance'] if imbalance_spot_data else 1.0
                        
                        current_minute = datetime.now().replace(second=0, microsecond=0)
                        last_snapshot = last_orderbook_snapshot_time.get(symbol)
                        if not last_snapshot or (current_minute - last_snapshot).total_seconds() >= 300:
                            if symbol not in cache.order_book_snapshots:
                                cache.order_book_snapshots[symbol] = deque(maxlen=12)
                            
                            snapshot = {'timestamp': current_minute, 'imbalance_perp': imbalance_perp, 'imbalance_spot': imbalance_spot if symbol in cache.spot_symbols else None, 'price': ticker['price']}
                            cache.order_book_snapshots[symbol].append(snapshot)
                            last_orderbook_snapshot_time[symbol] = current_minute
                            
                            if imbalance_perp_data:
                                track_liquidity_absorption(symbol, ticker['price'], imbalance_perp_data, market_type='perp')
            
                combined_data = {
                    "symbol": symbol, "timestamp": datetime.now(), "price": ticker['price'],
                    "price_change_pct": ticker['price_change_pct'], "volume": ticker['volume'],
                    "quote_volume": ticker['quote_volume'], "funding_rate": funding['funding_rate'],
                    "next_funding_time": funding['next_funding_time'], "mark_price": funding['mark_price'],
                    "index_price": funding['index_price'], "premium": funding['premium'],
                    "open_interest": oi_data['open_interest'], "imbalance_perp": imbalance_perp, "imbalance_spot": imbalance_spot,
                }
                await check_alerts(combined_data)
                
                success_count += 1
            
            logger.info(f"Processed {success_count}/{len(tracked_symbols_list)} successfully ({failed_count} OI failed, {ws_missing_count} WS missing)")
            
            elapsed = (datetime.now() - start_time).total_seconds()
            if orderbook_fetch_count > 0:
                logger.info(f"[Stagger] Fetched {orderbook_fetch_count} order books")
            logger.info(f"Cycle complete in {elapsed:.1f}s")
            
            # Check position exits and monitoring
            await check_exits_for_strategy()
            await monitor_target_hits()
            
            cycle_count += 1
            total_elapsed = (datetime.now() - start_time).total_seconds()
            if total_elapsed < 63:
                sleep_time = 63 - total_elapsed
                logger.info(f"Sleeping {sleep_time:.1f}s to maintain 63s cycle")
                await asyncio.sleep(sleep_time)
            else:
                logger.info(f"Cycle took {total_elapsed:.1f}s, proceeding immediately")
            
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt, shutting down gracefully")
            return
        except Exception as e:
            import traceback
            logger.error(f"Monitoring error: {e}")
            logger.error(traceback.format_exc())
            await asyncio.sleep(60)
    finally:
        await cache.http_session.close()
        cache.http_session = None
        logger.info("HTTP session closed")
