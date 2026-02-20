"""System Monitoring - Memory profiling, auto-save, cleanup

Provides:
- Memory usage calculation for all major data structures
- Hourly memory reporting
- 5-minute auto-save task
- Cleanup of unbounded dictionaries
"""

import asyncio
import logging
from typing import Dict
from pympler import asizeof

logger = logging.getLogger(__name__)

# Import cache module for access to all data structures
from src.core import cache

# Import analytics for performance tracking
from src.analytics import performance_analyzer


def calculate_memory_usage() -> Dict:
    """Calculate memory usage of all major data structures
    
    Returns dict with structure names and their memory usage in MB
    Uses manual calculation for deques (more accurate than asizeof for C-implemented structures)
    """
    memory_stats = {}
    
    # === DEQUE-BASED STRUCTURES (Manual calculation - most accurate) ===
    
    # symbol_history: ~700 bytes per snapshot
    total_1m_snapshots = sum(len(deq) for deq in cache.symbol_history.values())
    memory_stats['symbol_history_1m'] = {
        'mb': (total_1m_snapshots * 700) / 1024 / 1024,
        'count': total_1m_snapshots,
        'symbols': len(cache.symbol_history),
        'method': 'manual_calc'
    }
    
    # CVD trades (perp): ~120 bytes per trade
    total_cvd_trades = sum(
        len(d.get('trades', [])) for d in cache.cvd_data.values() 
        if isinstance(d, dict)
    )
    memory_stats['cvd_data_perp'] = {
        'mb': (total_cvd_trades * 120) / 1024 / 1024,
        'count': total_cvd_trades,
        'symbols': len(cache.cvd_data),
        'method': 'manual_calc'
    }
    
    # CVD trades (spot): ~120 bytes per trade
    total_cvd_spot_trades = sum(
        len(d.get('trades', [])) for d in cache.cvd_data_spot.values() 
        if isinstance(d, dict)
    )
    memory_stats['cvd_data_spot'] = {
        'mb': (total_cvd_spot_trades * 120) / 1024 / 1024,
        'count': total_cvd_spot_trades,
        'symbols': len(cache.cvd_data_spot),
        'method': 'manual_calc'
    }
    
    # === DICTIONARY STRUCTURES (asizeof - works well for dicts) ===
    
    try:
        # Analytics alerts (CRITICAL - grows unbounded)
        analytics_size = asizeof.asizeof(performance_analyzer.alerts) / 1024 / 1024
        memory_stats['analytics_alerts'] = {
            'mb': analytics_size,
            'count': len(performance_analyzer.alerts),
            'active': len([a for a in performance_analyzer.alerts.values() if a.outcome == 'ACTIVE']),
            'method': 'asizeof'
        }
    except Exception as e:
        logger.warning(f"Failed to measure analytics alerts: {e}")
        memory_stats['analytics_alerts'] = {'mb': 0, 'count': 0, 'active': 0, 'method': 'error'}
    
    # Stop loss tracking
    try:
        stop_loss_size = asizeof.asizeof(cache.stop_loss_tracking) / 1024 / 1024
        memory_stats['stop_loss_tracking'] = {
            'mb': stop_loss_size,
            'count': len(cache.stop_loss_tracking),
            'method': 'asizeof'
        }
    except Exception as e:
        memory_stats['stop_loss_tracking'] = {'mb': 0, 'count': 0, 'method': 'error'}
    
    # WebSocket caches (should be small)
    try:
        ws_size = (asizeof.asizeof(cache.ws_ticker_data) + asizeof.asizeof(cache.ws_funding_data)) / 1024 / 1024
        memory_stats['websocket_caches'] = {
            'mb': ws_size,
            'count': len(cache.ws_ticker_data) + len(cache.ws_funding_data),
            'method': 'asizeof'
        }
    except Exception as e:
        memory_stats['websocket_caches'] = {'mb': 0, 'count': 0, 'method': 'error'}
    
    # Session tracking dictionaries
    tracking_dicts = [
        cache.whale_first_alerts,
    ]
    total_tracking_entries = sum(len(d) for d in tracking_dicts)
    try:
        tracking_size = sum(asizeof.asizeof(d) for d in tracking_dicts) / 1024 / 1024
        memory_stats['tracking_dicts'] = {
            'mb': tracking_size,
            'count': total_tracking_entries,
            'method': 'asizeof'
        }
    except Exception as e:
        memory_stats['tracking_dicts'] = {'mb': 0, 'count': 0, 'method': 'error'}
    
    # Calculate total
    total_mb = sum(s['mb'] for s in memory_stats.values())
    memory_stats['TOTAL'] = {'mb': total_mb, 'method': 'sum'}
    
    return memory_stats


async def hourly_memory_report():
    """Log detailed memory statistics every hour"""
    logger.info("[Memory] Hourly report task started")
    await asyncio.sleep(3600)  # Wait 1 hour before first report
    
    while True:
        try:
            logger.info("="*60)
            logger.info("[Memory] HOURLY MEMORY REPORT")
            logger.info("="*60)
            
            stats = calculate_memory_usage()
            
            # Log each structure with details
            logger.info(f"[Memory] symbol_history (1m): {stats['symbol_history_1m']['mb']:.1f} MB ({stats['symbol_history_1m']['count']:,} snapshots across {stats['symbol_history_1m']['symbols']} symbols)")
            logger.info(f"[Memory] cvd_data (perp): {stats['cvd_data_perp']['mb']:.1f} MB ({stats['cvd_data_perp']['count']:,} trades across {stats['cvd_data_perp']['symbols']} symbols)")
            logger.info(f"[Memory] cvd_data (spot): {stats['cvd_data_spot']['mb']:.1f} MB ({stats['cvd_data_spot']['count']:,} trades across {stats['cvd_data_spot']['symbols']} symbols)")
            logger.info(f"[Memory] analytics_alerts: {stats['analytics_alerts']['mb']:.1f} MB ({stats['analytics_alerts']['count']} total, {stats['analytics_alerts']['active']} active) ⚠️")
            logger.info(f"[Memory] stop_loss_tracking: {stats['stop_loss_tracking']['mb']:.1f} MB ({stats['stop_loss_tracking']['count']} positions)")
            logger.info(f"[Memory] websocket_caches: {stats['websocket_caches']['mb']:.1f} MB ({stats['websocket_caches']['count']} entries)")
            logger.info(f"[Memory] tracking_dicts: {stats['tracking_dicts']['mb']:.1f} MB ({stats['tracking_dicts']['count']} entries)")
            logger.info(f"[Memory] TOTAL INTERNAL: {stats['TOTAL']['mb']:.1f} MB")
            
            # Show growth from baseline if available
            if hasattr(cache, 'memory_baseline') and cache.memory_baseline:
                growth_mb = stats['TOTAL']['mb'] - cache.memory_baseline.get('TOTAL', {}).get('mb', 0)
                if abs(growth_mb) > 1:
                    logger.info(f"[Memory] Growth since startup: {growth_mb:+.1f} MB")
                
                # Alert on analytics growth
                analytics_growth = stats['analytics_alerts']['count'] - cache.memory_baseline.get('analytics_alerts', {}).get('count', 0)
                if analytics_growth > 100:
                    logger.warning(f"[Memory] Analytics alerts grew by {analytics_growth} (now {stats['analytics_alerts']['count']}) - UNBOUNDED GROWTH! ⚠️")
            
            logger.info("="*60)
            
            await asyncio.sleep(3600)  # Every 1 hour
            
        except Exception as e:
            logger.error(f"[Memory] Hourly report error: {e}", exc_info=True)
            await asyncio.sleep(600)  # Retry after 10 minutes on error


async def auto_save_task():
    """Save state every 5 minutes regardless of cycle position"""
    logger.info("Auto-save task started (saves every 5 minutes)")
    await asyncio.sleep(300)  # Initial 5 minute delay
    
    while True:
        try:
            logger.info("[Auto-save] Saving state to disk...")
            loop = asyncio.get_running_loop()
            
            from src.storage.persistence import save_history_to_disk, save_stop_loss_tracking, save_whale_alerts_to_disk
            
            await loop.run_in_executor(None, save_history_to_disk)
            await loop.run_in_executor(None, save_stop_loss_tracking)
            await loop.run_in_executor(None, performance_analyzer.save_to_disk)
            await loop.run_in_executor(None, save_whale_alerts_to_disk)
            
            logger.info("[Auto-save] Complete")
            await asyncio.sleep(300)  # 5 minutes
        except Exception as e:
            logger.error(f"Auto-save error: {e}", exc_info=True)
            await asyncio.sleep(60)  # Retry after 1 minute on error
