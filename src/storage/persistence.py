"""SQLite WAL Persistence Layer

Replaces pickle-based persistence with a single SQLite database in
WAL (Write-Ahead Logging) mode.  All runtime state is stored as JSON
in the ``runtime_state`` table.  Normalised analytics tables
(``alerts``, ``positions``, ``partial_exits``) are managed by
``db_sync.py`` and synced on startup.
"""

import json
import sqlite3
import logging
from collections import deque
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any, Optional

import src.core.cache as cache
from config import PERSISTENCE_DB, SYMBOL_HISTORY_MAXLEN

logger = logging.getLogger(__name__)

# ── JSON codec for lossless datetime round-trips ─────────────────────────

class _DateTimeEncoder(json.JSONEncoder):
    """Encodes ``datetime`` and ``deque`` to JSON-safe representations."""

    def default(self, obj):
        if isinstance(obj, datetime):
            return {"__dt__": obj.isoformat()}
        if isinstance(obj, deque):
            return list(obj)
        return super().default(obj)


def _datetime_hook(obj: dict) -> Any:
    """Decode ``{"__dt__": "<iso>"}`` sentinels back to ``datetime``."""
    if len(obj) == 1 and "__dt__" in obj:
        try:
            return datetime.fromisoformat(obj["__dt__"])
        except (ValueError, TypeError):
            return obj
    return obj


# ── Connection helper ─────────────────────────────────────────────────────

def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(PERSISTENCE_DB)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


# ── Schema initialisation ────────────────────────────────────────────────

def init_persistence_db() -> None:
    """Create the ``runtime_state`` key-value table (WAL mode).

    Must be called once at startup before any load functions.
    """
    conn = _connect()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS runtime_state (
            key        TEXT PRIMARY KEY,
            value      TEXT NOT NULL,
            updated_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.commit()
    conn.close()
    logger.info("Persistence DB initialised (%s, WAL mode)", PERSISTENCE_DB)


# ── Generic blob helpers ──────────────────────────────────────────────────

def _save_blob(key: str, data: Any) -> None:
    blob = json.dumps(data, cls=_DateTimeEncoder, ensure_ascii=False)
    conn = _connect()
    conn.execute(
        "INSERT OR REPLACE INTO runtime_state (key, value, updated_at) "
        "VALUES (?, ?, ?)",
        (key, blob, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()


def _load_blob(key: str) -> Optional[Any]:
    conn = _connect()
    row = conn.execute(
        "SELECT value FROM runtime_state WHERE key = ?", (key,)
    ).fetchone()
    conn.close()
    if row is None:
        return None
    return json.loads(row[0], object_hook=_datetime_hook)


# ── Module-level references to cache globals ─────────────────────────────

symbol_history = cache.symbol_history
stop_loss_tracking = cache.stop_loss_tracking
whale_first_alerts = cache.whale_first_alerts
whale_trade_history = cache.whale_trade_history
order_book_snapshots = cache.order_book_snapshots
liquidity_levels = cache.liquidity_levels
absorption_events = cache.absorption_events


# ============================================================================
# SAVE FUNCTIONS
# ============================================================================

def save_history_to_disk() -> None:
    """Persist all symbol history (snapshots, whale trades, orderbook, liquidity)."""
    try:
        data = {
            "1m": {sym: list(h) for sym, h in symbol_history.items()},
            "whale_trades": {
                sym: list(t) for sym, t in whale_trade_history.items()
            },
            "order_book_snapshots": {
                sym: list(s) for sym, s in order_book_snapshots.items()
            },
            "liquidity_levels": {
                sym: list(lv) for sym, lv in liquidity_levels.items()
            },
            "absorption_events": {
                sym: list(ev) for sym, ev in absorption_events.items()
            },
        }
        _save_blob("symbol_history", data)
        logger.info("Saved history for %d symbols", len(symbol_history))
    except Exception as e:
        logger.error("Failed to save history: %s", e)


def save_stop_loss_tracking() -> None:
    """Persist stop-loss / position tracking state."""
    try:
        _save_blob("stop_loss_tracking", dict(stop_loss_tracking))
        logger.info(
            "Stop loss tracking saved (%d entries)", len(stop_loss_tracking)
        )
    except Exception as e:
        logger.error("Failed to save stop loss tracking: %s", e)


def save_whale_alerts_to_disk() -> None:
    """Persist whale first alerts (last 2 hours only)."""
    try:
        cutoff = datetime.now() - timedelta(hours=2)
        to_save = {
            k: v
            for k, v in whale_first_alerts.items()
            if v.get("timestamp", datetime.min) > cutoff
        }
        _save_blob("whale_first_alerts", to_save)
        logger.info("Saved %d whale first alerts (last 2h)", len(to_save))
    except Exception as e:
        logger.error("Failed to save whale alerts: %s", e)


def save_analytics_data(alerts_dict: dict) -> None:
    """Persist the ``PerformanceAnalyzer.alerts`` dict.

    Each ``AlertMetrics`` is stored via ``dataclasses.asdict()`` so that
    the ``_DateTimeEncoder`` can handle nested datetime objects.
    """
    try:
        serialized = {
            aid: (asdict(m) if hasattr(m, "__dataclass_fields__") else m)
            for aid, m in alerts_dict.items()
        }
        _save_blob("analytics_data", serialized)
        logger.debug("Saved %d analytics alerts", len(alerts_dict))
    except Exception as e:
        logger.error("Failed to save analytics data: %s", e)


# ============================================================================
# LOAD FUNCTIONS
# ============================================================================

def load_history_from_disk() -> None:
    """Load symbol history from database into cache deques."""
    try:
        data = _load_blob("symbol_history")
        if data is None:
            logger.info("No symbol history found, starting fresh")
            return

        for sym, hist in data.get("1m", {}).items():
            symbol_history[sym] = deque(hist, maxlen=SYMBOL_HISTORY_MAXLEN)
        for sym, trades in data.get("whale_trades", {}).items():
            whale_trade_history[sym] = deque(trades, maxlen=720)
        for sym, snaps in data.get("order_book_snapshots", {}).items():
            order_book_snapshots[sym] = deque(snaps, maxlen=12)
        for sym, lvls in data.get("liquidity_levels", {}).items():
            liquidity_levels[sym] = deque(lvls, maxlen=50)
        for sym, evts in data.get("absorption_events", {}).items():
            absorption_events[sym] = deque(evts, maxlen=100)

        logger.info(
            "Loaded history: %d symbols, whale_trades: %d, orderbook: %d, "
            "liquidity: %d/%d",
            len(symbol_history),
            len(whale_trade_history),
            len(order_book_snapshots),
            len(liquidity_levels),
            len(absorption_events),
        )
    except Exception as e:
        logger.error("Failed to load history: %s", e)


def load_stop_loss_tracking() -> None:
    """Load stop-loss / position tracking state from database."""
    try:
        data = _load_blob("stop_loss_tracking")
        if data is None:
            logger.info("No stop loss tracking found, starting fresh")
            return

        stop_loss_tracking.clear()
        stop_loss_tracking.update(data)
        logger.info(
            "Stop loss tracking loaded (%d entries)", len(stop_loss_tracking)
        )

        # Sync to normalised positions table for backtesting queries
        try:
            from src.storage.db_sync import sync_positions_to_db, get_db_stats

            sync_positions_to_db(stop_loss_tracking)
            stats = get_db_stats()
            if stats:
                logger.info(
                    "DB synced: %d alerts, %d active positions",
                    stats["total_alerts"],
                    stats["active_positions"],
                )
        except Exception as e:
            logger.error("Failed to sync positions to DB: %s", e)
    except Exception as e:
        logger.error("Failed to load stop loss tracking: %s", e)


def load_whale_alerts_from_disk() -> None:
    """Load whale first alerts from database (last 2 hours only)."""
    try:
        data = _load_blob("whale_first_alerts")
        if data is None:
            logger.info("No whale alerts found, starting fresh")
            return

        cutoff = datetime.now() - timedelta(hours=2)
        for k, v in data.items():
            if v.get("timestamp", datetime.min) > cutoff:
                whale_first_alerts[k] = v

        logger.info(
            "Loaded %d whale first alerts (last 2h)", len(whale_first_alerts)
        )
    except Exception as e:
        logger.error("Failed to load whale alerts: %s", e)
        whale_first_alerts.clear()


def load_analytics_data() -> Optional[dict]:
    """Load analytics alert dicts from database.

    Returns:
        ``{alert_id: alert_dict}`` or *None*.  Each *alert_dict* has
        datetime fields already decoded to ``datetime`` objects.
    """
    try:
        data = _load_blob("analytics_data")
        if data is None:
            logger.info("No analytics data found, starting fresh")
        else:
            logger.info("Loaded %d analytics alerts from database", len(data))
        return data
    except Exception as e:
        logger.error("Failed to load analytics data: %s", e)
        return None
