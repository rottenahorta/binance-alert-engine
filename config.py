"""
Centralized Configuration Management

Loads all settings from environment variables with sensible defaults.
Validates required secrets on startup and provides easy configuration overrides.
"""

import os
from pathlib import Path
from typing import Optional


# Auto-load .env file on import
def _auto_load_env():
    """Automatically load .env file if it exists."""
    env_path = Path('.env')
    if env_path.exists():
        try:
            from dotenv import load_dotenv
            load_dotenv(env_path)
        except ImportError:
            # Fallback: manual .env parsing if python-dotenv not installed
            with open(env_path) as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, value = line.split('=', 1)
                        os.environ.setdefault(key.strip(), value.strip())

_auto_load_env()


def get_env(key: str, default: Optional[str] = None, required: bool = False) -> str:
    """
    Safely retrieve environment variable with optional default.
    
    Args:
        key: Environment variable name
        default: Default value if not set
        required: If True, raises ValueError if not found
        
    Returns:
        Environment variable value or default
        
    Raises:
        ValueError: If required=True and variable not found
    """
    value = os.getenv(key, default)
    if required and value is None:
        raise ValueError(f"Required environment variable '{key}' not set")
    return value


def get_env_int(key: str, default: Optional[int] = None, required: bool = False) -> Optional[int]:
    """Get environment variable as integer."""
    value = get_env(key, str(default) if default is not None else None, required)
    return int(value) if value is not None else None


def get_env_float(key: str, default: Optional[float] = None, required: bool = False) -> Optional[float]:
    """Get environment variable as float."""
    value = get_env(key, str(default) if default is not None else None, required)
    return float(value) if value is not None else None


def get_env_bool(key: str, default: Optional[bool] = None, required: bool = False) -> Optional[bool]:
    """Get environment variable as boolean."""
    value = get_env(key, str(default) if default is not None else None, required)
    return value.lower() in ('true', '1', 'yes', 'on') if value is not None else None


# =====================================================
# TELEGRAM BOT CONFIGURATION
# =====================================================
TELEGRAM_BOT_TOKEN = get_env('TELEGRAM_BOT_TOKEN', required=True)
ADMIN_CHAT_ID = get_env_int('ADMIN_CHAT_ID', required=True)
ADMIN_ARCHIVE_CHANNEL_ID = get_env_int('ADMIN_ARCHIVE_CHANNEL_ID', required=True)

# =====================================================
# MONGODB CONFIGURATION
# =====================================================
MONGO_URL = get_env('MONGO_URL', required=True)
MONGO_DB_NAME = get_env('MONGO_DB_NAME', default='SQTradingBot')
MONGO_USERS_COLLECTION = get_env('MONGO_USERS_COLLECTION', default='Users')

# =====================================================
# AUTO-TRADER WEBHOOK (BINGX INTEGRATION)
# =====================================================
AUTO_TRADER_WEBHOOK_URL = get_env(
    'AUTO_TRADER_WEBHOOK_URL',
    default='http://127.0.0.1:8888/alert'
)
AUTO_TRADER_WEBHOOK_SECRET = get_env('AUTO_TRADER_WEBHOOK_SECRET', default='', required=False)
AUTO_TRADER_WEBHOOK_ENABLED = get_env_bool('AUTO_TRADER_WEBHOOK_ENABLED', default=False)

# =====================================================
# BINANCE API CONFIGURATION
# =====================================================
BINANCE_FUTURES_BASE_URL = get_env(
    'BINANCE_FUTURES_BASE_URL',
    default='https://fapi.binance.com'
)
BINANCE_WS_BASE = get_env(
    'BINANCE_WS_BASE_URL',
    default='wss://fstream.binance.com'
)

# =====================================================
# ALERT CONFIGURATION
# =====================================================
# Cooldown periods (minutes)
ALERT_COOLDOWN_MINUTES = get_env_int('ALERT_COOLDOWN_MINUTES', default=8)
ALERT_COOLDOWN_MINUTES_15M = get_env_int('ALERT_COOLDOWN_MINUTES_15M', default=19)

# Thresholds
ORDERBOOK_DEPTH_PCT = get_env_float('ORDERBOOK_DEPTH_PCT', default=5.0)
TARGET_RR_MULTIPLIER = get_env_float('TARGET_RR_MULTIPLIER', default=5.0)  # Target = entry ± stop_dist * multiplier

# Refresh interval (hours)
SYMBOL_REFRESH_HOURS = get_env_int('SYMBOL_REFRESH_HOURS', default=8)

# =====================================================
# RATE LIMITING
# =====================================================
REQUEST_DELAY_SECONDS = get_env_float('REQUEST_DELAY_SECONDS', default=0.03)
MAX_CONCURRENT_REQUESTS = get_env_int('MAX_CONCURRENT_REQUESTS', default=30)

# =====================================================
# DATA RETENTION
# =====================================================
SYMBOL_HISTORY_MAXLEN = get_env_int('SYMBOL_HISTORY_MAXLEN', default=4320)  # 3 days
CVD_TRADES_MAXLEN = get_env_int('CVD_TRADES_MAXLEN', default=5000)
LIQUIDATION_BUFFER_MAXLEN = get_env_int('LIQUIDATION_BUFFER_MAXLEN', default=200)

# =====================================================
# LOGGING CONFIGURATION
# =====================================================
LOG_LEVEL = get_env('LOG_LEVEL', default='INFO')
LOG_FILE = get_env('LOG_FILE', default='binance_alerts.log')
LOG_MAX_BYTES = get_env_int('LOG_MAX_BYTES', default=10485760)  # 10 MB
LOG_BACKUP_COUNT = get_env_int('LOG_BACKUP_COUNT', default=3)

# =====================================================
# PERSISTENCE (SQLite WAL)
# =====================================================
PERSISTENCE_DB = get_env('PERSISTENCE_DB', default='trading_alerts.db')


if __name__ == '__main__':
    # Test configuration loading
    print("Configuration loaded successfully:")
    print(f"  Telegram Bot Token: {'***' if TELEGRAM_BOT_TOKEN else 'NOT SET'}")
    print(f"  Admin Chat ID: {ADMIN_CHAT_ID}")
    print(f"  MongoDB URL: {'***' if MONGO_URL else 'NOT SET'}")
