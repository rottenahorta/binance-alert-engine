import asyncio
import aiohttp
import logging
from motor.motor_asyncio import AsyncIOMotorClient
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from logging.handlers import RotatingFileHandler

# Import configuration
from config import (
    TELEGRAM_BOT_TOKEN,
    MONGO_URL,
    MONGO_DB_NAME,
    MONGO_USERS_COLLECTION,
    ADMIN_CHAT_ID,
    LOG_LEVEL,
    LOG_FILE,
    LOG_MAX_BYTES,
    LOG_BACKUP_COUNT,
)

# Import core modules
from src.core import cache
from src.core.orchestration import (
    register_signal_handlers,
    monitor_symbols,
    refresh_symbols_periodically,
    periodic_cleanup,
    initialize_symbol_batches,
)
from src.core.background_tasks import (
    sentiment_divergence_background_task,
)

# Import analytics
from src.analytics import performance_analyzer

# Import WebSocket streams
from src.websocket.subscriptions import (
    subscribe_all_tickers,
    subscribe_all_mark_prices,
    subscribe_agg_trades,
    subscribe_spot_agg_trades,
    subscribe_liquidations,
)

# Import persistence
from src.storage.persistence import (
    load_history_from_disk,
    load_stop_loss_tracking,
    load_whale_alerts_from_disk,
)

# Import Binance API functions
from src.binance.api import get_binance_symbols, get_binance_spot_symbols

# Import alert engine
from src.alerts.alert_engine import initialize_alert_engine

# Import Telegram bot handlers
from src.telegram_bot import register_handlers

# Configure logging
_log_level = getattr(logging, LOG_LEVEL.upper(), logging.INFO)
logging.basicConfig(
    level=_log_level,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Add rotating file handler
file_handler = RotatingFileHandler(
    LOG_FILE,
    maxBytes=LOG_MAX_BYTES,
    backupCount=LOG_BACKUP_COUNT,
    encoding='utf-8'
)
file_handler.setLevel(_log_level)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logger.addHandler(file_handler)


async def initialize_bot():
    """Initialize bot, database, and all modules"""
    
    logger.info("="*60)
    logger.info("SQ Trading Bot - Initializing")
    logger.info("="*60)
    
    # 1. Initialize MongoDB connection
    logger.info("Connecting to MongoDB...")
    client = AsyncIOMotorClient(MONGO_URL)
    db = client[MONGO_DB_NAME]
    collection_users = db[MONGO_USERS_COLLECTION]
    user_count = await collection_users.count_documents({})
    logger.info(f"MongoDB connected: {user_count} users")
    
    # 2. Initialize Telegram bot
    logger.info("Initializing Telegram bot...")
    storage = MemoryStorage()
    bot = Bot(TELEGRAM_BOT_TOKEN)
    dp = Dispatcher(storage=storage)
    logger.info("Telegram bot initialized")
    
    # 3. Initialize database and load persistent state
    logger.info("Initializing persistence (SQLite WAL)...")
    loop = asyncio.get_running_loop()
    from src.storage.persistence import init_persistence_db
    from src.storage.db_sync import init_database
    await loop.run_in_executor(None, init_persistence_db)
    await loop.run_in_executor(None, init_database)
    
    logger.info("Loading persistent data...")
    await loop.run_in_executor(None, load_history_from_disk)
    await loop.run_in_executor(None, load_stop_loss_tracking)
    await loop.run_in_executor(None, performance_analyzer.load_from_disk)
    await loop.run_in_executor(None, load_whale_alerts_from_disk)
    logger.info("Persistent data loaded")
    
    # 4. Initialize state management
    logger.info("Initializing state management...")
    # State is already initialized via imports, just need to populate tracked_symbols
    async with aiohttp.ClientSession() as session:
        symbols = await get_binance_symbols(session)
        spot_syms = await get_binance_spot_symbols(session)
        
        if symbols:
            cache.tracked_symbols = set(symbols)
            logger.info(f"Tracking {len(cache.tracked_symbols)} USDT perpetual symbols")
        
        if spot_syms:
            cache.spot_symbols = set(spot_syms)
            logger.info(f"Identified {len(cache.spot_symbols)} spot markets")
    
    # 5. Initialize symbol batches for staggered order book fetching
    if cache.tracked_symbols:
        initialize_symbol_batches(sorted(list(cache.tracked_symbols)))
        logger.info("Symbol batches initialized for staggered OI fetching")
    
    # 6. Initialize alert engine
    logger.info("Initializing alert engine...")
    initialize_alert_engine(bot, collection_users)
    
    # 7. Initialize alert delivery
    logger.info("Initializing alert delivery...")
    from src.alerts.delivery import initialize_delivery
    initialize_delivery(bot)
    
    # 8. Register Telegram command handlers
    logger.info("Registering Telegram command handlers...")
    register_handlers(dp, collection_users, ADMIN_CHAT_ID)
    logger.info("Command handlers registered")
    
    logger.info("="*60)
    logger.info("Initialization complete!")
    logger.info("="*60)
    
    return bot, dp


async def main():
    """Main entry point"""
    
    try:
        # Register signal handlers for graceful shutdown
        register_signal_handlers()
        
        # Initialize all modules
        bot, dp = await initialize_bot()
        
        # Initialize memory baseline for profiling
        from src.core.monitoring import calculate_memory_usage
        cache.memory_baseline = calculate_memory_usage()
        logger.info(f"[Memory] Baseline: {cache.memory_baseline['TOTAL']['mb']:.1f} MB across {len(cache.memory_baseline)} structures")
        logger.info(f"[Memory]   symbol_history: {cache.memory_baseline['symbol_history_1m']['mb']:.1f} MB ({cache.memory_baseline['symbol_history_1m']['count']:,} snapshots)")
        logger.info(f"[Memory]   cvd_data: {cache.memory_baseline['cvd_data_perp']['mb']:.1f} MB ({cache.memory_baseline['cvd_data_perp']['count']:,} trades)")
        logger.info(f"[Memory]   analytics: {cache.memory_baseline['analytics_alerts']['mb']:.1f} MB ({cache.memory_baseline['analytics_alerts']['count']} alerts)")
        
        # Start background tasks
        logger.info("Starting background tasks...")
        
        from src.analysis.sentiment import check_sentiment_divergence
        from src.core.monitoring import auto_save_task, hourly_memory_report
        
        # Create background tasks (11 tasks, polling is separate)
        asyncio.create_task(monitor_symbols(), name="monitor_symbols")
        asyncio.create_task(refresh_symbols_periodically(), name="refresh_symbols")
        asyncio.create_task(periodic_cleanup(), name="periodic_cleanup")
        asyncio.create_task(subscribe_all_tickers(), name="ws_tickers")
        asyncio.create_task(subscribe_all_mark_prices(), name="ws_funding")
        asyncio.create_task(subscribe_agg_trades(), name="ws_cvd_perp")
        asyncio.create_task(subscribe_spot_agg_trades(), name="ws_cvd_spot")
        asyncio.create_task(subscribe_liquidations(), name="ws_liquidations")
        asyncio.create_task(sentiment_divergence_background_task(cache.tracked_symbols, check_sentiment_divergence), name="sentiment_divergence")
        asyncio.create_task(auto_save_task(), name="auto_save")
        asyncio.create_task(hourly_memory_report(), name="memory_profiler")
        
        logger.info("Started 11 background tasks")
        logger.info("Bot is now running. Press Ctrl+C to stop.")
        
        # Start polling (blocks until shutdown) - aiogram 3.x handles this internally
        await dp.start_polling(bot, skip_updates=True)
        
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutdown signal received (KeyboardInterrupt or SystemExit)")
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        raise
    finally:
        logger.info("Shutting down gracefully...")
        logger.info("Saving all data...")
        
        from src.storage.persistence import (
            save_history_to_disk,
            save_stop_loss_tracking,
            save_whale_alerts_to_disk,
        )
        
        try:
            # Save all state directly (no unnecessary wrapper)
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, save_history_to_disk)
            logger.info("✓ symbol_history saved")
            
            await loop.run_in_executor(None, save_stop_loss_tracking)
            logger.info("✓ stop_loss_tracking saved")
            
            await loop.run_in_executor(None, performance_analyzer.save_to_disk)
            logger.info("✓ analytics_data saved")
            
            await loop.run_in_executor(None, save_whale_alerts_to_disk)
            logger.info("✓ whale_alerts saved")
            
            logger.info("Shutdown complete - all data saved successfully")
        except Exception as e:
            logger.error(f"Error saving data during shutdown: {e}", exc_info=True)
        
        logger.info("All data saved. Goodbye!")


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Interrupted by user (main)")
