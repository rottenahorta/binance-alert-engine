"""SQLite Sync Layer for Backtesting and Analytics

Maintains normalised ``alerts``, ``positions`` and ``partial_exits``
tables synced from the in-memory runtime state.  Shares the same
SQLite WAL database used by ``persistence.py`` for runtime blobs.
"""

import sqlite3
import logging
from datetime import datetime
from typing import Dict, Any
import os

from config import PERSISTENCE_DB

logger = logging.getLogger(__name__)

DB_FILE = PERSISTENCE_DB


def init_database():
    """Create database schema if not exists (WAL mode)"""
    conn = sqlite3.connect(DB_FILE)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    cursor = conn.cursor()
    
    # Check if alerts table exists
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='alerts'")
    table_exists = cursor.fetchone() is not None
    
    # Main alerts table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            -- Core identification
            alert_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            timestamp DATETIME NOT NULL,
            
            -- Entry data
            entry_price REAL NOT NULL,
            stop_loss REAL,
            target REAL,
            direction TEXT NOT NULL,
            confidence TEXT NOT NULL,
            divergence_type TEXT,  -- ACCUMULATION, DISTRIBUTION, or NULL for non-divergence alerts
            
            -- Context factors (for correlation analysis)
            volume_ratio REAL,
            cvd_conviction REAL,
            cvd_flow TEXT,  -- BUYER or SELLER aggression
            timeframe_alignment INTEGER,
            premium REAL,
            btc_correlation REAL,
            had_cvd_conflict BOOLEAN,
            price_change_24h REAL,
            price_change_pct_10m REAL,
            cvd_trap_ratio REAL,
            oi_change_from_24h_low REAL,
            oi_change_15m REAL,
            
            -- CVD delta values (perp + spot for deep analysis)
            cvd_delta_1m REAL,
            cvd_delta_5m REAL,
            cvd_delta_15m REAL,
            cvd_delta_1m_spot REAL,
            cvd_delta_5m_spot REAL,
            cvd_delta_15m_spot REAL,
            
            -- Whale intelligence tracking (JSON array of prior whale alerts)
            whale_intelligence_data TEXT,  -- JSON: [{timestamp, score, direction, classification, time_before_alert_minutes}]
            
            -- Microstructure and whale repetitive patterns (VVV pattern detection)
            microstructure_clustering TEXT,  -- 'HIGHLY CLUSTERED', 'MODERATELY CLUSTERED', 'SCATTERED', or NULL
            whale_repetitive_detected BOOLEAN,  -- True if repetitive whale orders detected
            whale_repetition_score REAL,  -- Repetition score 0-100 (% of trades in patterns)
            
            -- Liquidation cascade tracking (5min window before alert)
            liquidation_cascade_detected BOOLEAN,  -- True if cascade within 5min before alert
            liquidation_cascade_type TEXT,  -- 'LONG_LIQUIDATION' or 'SHORT_LIQUIDATION'
            liquidation_cascade_count INTEGER,  -- Number of orders in cascade
            liquidation_cascade_total_usd REAL,  -- Total USD value of cascade
            liquidation_cascade_signal TEXT,  -- 'POTENTIAL_BOTTOM' or 'POTENTIAL_TOP'
            
            -- Outcome tracking
            outcome TEXT,
            exit_price REAL,
            exit_time DATETIME,
            pnl_pct REAL,
            duration_minutes INTEGER,
            exit_reason TEXT,
            max_favorable_excursion REAL,
            max_adverse_excursion REAL,
            
            -- Position scaling
            weighted_pnl_pct REAL,
            scaling_used BOOLEAN,
            r_multiple REAL,
            
            -- Kelly gate
            kelly_skipped BOOLEAN,
            
            -- Metadata
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    # Indexes for fast queries
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_symbol ON alerts(symbol)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_alert_type ON alerts(alert_type)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON alerts(timestamp)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_outcome ON alerts(outcome)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_confidence ON alerts(confidence)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_direction ON alerts(direction)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_symbol_type ON alerts(symbol, alert_type)")
    
    # Context factors index for correlation analysis
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_context_factors 
        ON alerts(volume_ratio, cvd_conviction, timeframe_alignment, premium)
    """)
    
    # Positions table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS positions (
            archive_message_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            entry_price REAL NOT NULL,
            stop_loss REAL NOT NULL,
            direction TEXT NOT NULL,
            confidence TEXT NOT NULL,
            timestamp DATETIME NOT NULL,
            
            -- Position state
            position_state TEXT NOT NULL,
            remaining_size REAL NOT NULL,
            breakeven_active BOOLEAN,
            trailing_active BOOLEAN,
            highest_price REAL,
            
            -- Exit tracking
            hit_time DATETIME,
            
            -- Links
            analytics_alert_id TEXT,
            archive_link TEXT,
            
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP,
            
            FOREIGN KEY (analytics_alert_id) REFERENCES alerts(alert_id)
        )
    """)
    
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_position_state ON positions(position_state)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_symbol_active ON positions(symbol, position_state)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_analytics_id ON positions(analytics_alert_id)")
    
    # Partial exits table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS partial_exits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            archive_message_id TEXT NOT NULL,
            exit_time DATETIME NOT NULL,
            exit_price REAL NOT NULL,
            exit_size REAL NOT NULL,
            exit_pnl_pct REAL NOT NULL,
            r_multiple REAL NOT NULL,
            exit_level INTEGER,
            
            FOREIGN KEY (archive_message_id) REFERENCES positions(archive_message_id)
        )
    """)
    
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_position_exits ON partial_exits(archive_message_id)")
    
    # Migration: Add new columns to existing alerts table if they don't exist
    if table_exists:
        cursor.execute("PRAGMA table_info(alerts)")
        existing_columns = {row[1] for row in cursor.fetchall()}
        
        columns_to_add = [
            ("had_cvd_conflict", "BOOLEAN"),
            ("price_change_24h", "REAL"),
            ("price_change_pct_10m", "REAL"),
            ("whale_intelligence_data", "TEXT"),
            ("cvd_trap_ratio", "REAL"),
            ("divergence_type", "TEXT"),
            ("cvd_flow", "TEXT"),
            ("microstructure_clustering", "TEXT"),
            ("whale_repetitive_detected", "BOOLEAN"),
            ("whale_repetition_score", "REAL"),
            ("liquidation_cascade_detected", "BOOLEAN"),
            ("liquidation_cascade_type", "TEXT"),
            ("liquidation_cascade_count", "INTEGER"),
            ("liquidation_cascade_total_usd", "REAL"),
            ("liquidation_cascade_signal", "TEXT"),
            ("oi_change_from_24h_low", "REAL"),
            ("oi_change_15m", "REAL"),
            ("cvd_delta_1m", "REAL"),
            ("cvd_delta_5m", "REAL"),
            ("cvd_delta_15m", "REAL"),
            ("cvd_delta_1m_spot", "REAL"),
            ("cvd_delta_5m_spot", "REAL"),
            ("cvd_delta_15m_spot", "REAL")
        ]
        
        for col_name, col_type in columns_to_add:
            if col_name not in existing_columns:
                try:
                    cursor.execute(f"ALTER TABLE alerts ADD COLUMN {col_name} {col_type}")
                    logger.info(f"Added column {col_name} to alerts table")
                except Exception as e:
                    logger.error(f"Failed to add column {col_name}: {e}")
    
    conn.commit()
    conn.close()
    logger.info(f"Database initialized: {DB_FILE}")


def sync_alerts_to_db(alerts_dict: Dict[str, Any]) -> int:
    """Sync analytics alerts to database
    
    Args:
        alerts_dict: Dict of AlertMetrics objects from analytics.py
        
    Returns:
        Number of alerts synced
    """
    if not alerts_dict:
        logger.info("No alerts to sync")
        return 0
    
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    synced_count = 0
    for alert_id, alert_metrics in alerts_dict.items():
        try:
            # Convert AlertMetrics to dict
            alert_dict = alert_metrics.to_dict() if hasattr(alert_metrics, 'to_dict') else alert_metrics
            
            # Convert datetime strings to proper format
            timestamp = alert_dict.get('timestamp')
            if isinstance(timestamp, str):
                try:
                    timestamp = datetime.fromisoformat(timestamp).strftime('%Y-%m-%d %H:%M:%S')
                except (ValueError, TypeError):
                    timestamp = None
            elif isinstance(timestamp, datetime):
                timestamp = timestamp.strftime('%Y-%m-%d %H:%M:%S')
            
            exit_time = alert_dict.get('exit_time')
            if isinstance(exit_time, str):
                try:
                    exit_time = datetime.fromisoformat(exit_time).strftime('%Y-%m-%d %H:%M:%S')
                except (ValueError, TypeError):
                    exit_time = None
            elif isinstance(exit_time, datetime):
                exit_time = exit_time.strftime('%Y-%m-%d %H:%M:%S')
            
            # Convert whale intelligence alerts to JSON for storage
            import json
            whale_intel_json = None
            if alert_dict.get('whale_intelligence_alerts'):
                try:
                    whale_intel_json = json.dumps(alert_dict['whale_intelligence_alerts'])
                except Exception as e:
                    logger.warning(f"Failed to serialize whale intelligence data for {alert_id}: {e}")
            
            # Upsert alert (insert or replace)
            cursor.execute("""
                INSERT OR REPLACE INTO alerts (
                    alert_id, symbol, alert_type, timestamp,
                    entry_price, stop_loss, target, direction, confidence, divergence_type,
                    volume_ratio, cvd_conviction, cvd_flow, timeframe_alignment, premium, btc_correlation,
                    had_cvd_conflict, price_change_24h, price_change_pct_10m, cvd_trap_ratio, oi_change_from_24h_low, oi_change_15m,
                    cvd_delta_1m, cvd_delta_5m, cvd_delta_15m, cvd_delta_1m_spot, cvd_delta_5m_spot, cvd_delta_15m_spot,
                    whale_intelligence_data,
                    microstructure_clustering, whale_repetitive_detected, whale_repetition_score,
                    liquidation_cascade_detected, liquidation_cascade_type, liquidation_cascade_count, 
                    liquidation_cascade_total_usd, liquidation_cascade_signal,
                    outcome, exit_price, exit_time, pnl_pct, duration_minutes, exit_reason,
                    max_favorable_excursion, max_adverse_excursion,
                    weighted_pnl_pct, scaling_used, r_multiple,
                    kelly_skipped,
                    last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """, (
                alert_id,
                alert_dict.get('symbol'),
                alert_dict.get('alert_type'),
                timestamp,
                alert_dict.get('entry_price'),
                alert_dict.get('stop_loss'),
                alert_dict.get('target'),
                alert_dict.get('direction'),
                alert_dict.get('confidence'),
                alert_dict.get('divergence_type'),
                alert_dict.get('volume_ratio'),
                alert_dict.get('cvd_conviction'),
                alert_dict.get('cvd_flow'),
                alert_dict.get('timeframe_alignment'),
                alert_dict.get('premium'),
                alert_dict.get('btc_correlation'),
                1 if alert_dict.get('had_cvd_conflict') else 0,
                alert_dict.get('price_change_24h'),
                alert_dict.get('price_change_pct_10m'),
                alert_dict.get('cvd_trap_ratio'),
                alert_dict.get('oi_change_from_24h_low'),
                alert_dict.get('oi_change_15m'),
                alert_dict.get('cvd_delta_1m'),
                alert_dict.get('cvd_delta_5m'),
                alert_dict.get('cvd_delta_15m'),
                alert_dict.get('cvd_delta_1m_spot'),
                alert_dict.get('cvd_delta_5m_spot'),
                alert_dict.get('cvd_delta_15m_spot'),
                whale_intel_json,  # Whale intelligence data (JSON)
                alert_dict.get('microstructure_clustering'),  # Clustering classification
                1 if alert_dict.get('whale_repetitive_detected') else 0,  # Repetitive pattern detected
                alert_dict.get('whale_repetition_score'),  # Repetition score 0-100
                1 if alert_dict.get('liquidation_cascade_detected') else 0,  # Cascade detected
                alert_dict.get('liquidation_cascade_type'),  # LONG_LIQUIDATION or SHORT_LIQUIDATION
                alert_dict.get('liquidation_cascade_count'),  # Number of orders
                alert_dict.get('liquidation_cascade_total_usd'),  # Total USD value
                alert_dict.get('liquidation_cascade_signal'),  # POTENTIAL_BOTTOM or POTENTIAL_TOP
                alert_dict.get('outcome'),
                alert_dict.get('exit_price'),
                exit_time,
                alert_dict.get('pnl_pct'),
                alert_dict.get('duration_minutes'),
                alert_dict.get('exit_reason'),
                alert_dict.get('max_favorable_excursion'),
                alert_dict.get('max_adverse_excursion'),
                alert_dict.get('weighted_pnl_pct'),
                1 if alert_dict.get('scaling_used') else 0,
                alert_dict.get('r_multiple'),
                1 if alert_dict.get('kelly_skipped') else 0
            ))
            synced_count += 1
        except Exception as e:
            logger.error(f"Failed to sync alert {alert_id}: {e}")
    
    conn.commit()
    conn.close()
    logger.info(f"Synced {synced_count}/{len(alerts_dict)} alerts to database")
    return synced_count


def sync_positions_to_db(positions_dict: Dict[str, dict]) -> int:
    """Sync stop loss tracking positions to database
    
    Args:
        positions_dict: stop_loss_tracking dict from main.py
        
    Returns:
        Number of positions synced
    """
    if not positions_dict:
        logger.info("No positions to sync")
        return 0
    
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    synced_count = 0
    for msg_id, pos_data in positions_dict.items():
        try:
            # Convert timestamp
            timestamp = pos_data.get('timestamp')
            if isinstance(timestamp, datetime):
                timestamp = timestamp.strftime('%Y-%m-%d %H:%M:%S')
            elif isinstance(timestamp, str):
                try:
                    timestamp = datetime.fromisoformat(timestamp).strftime('%Y-%m-%d %H:%M:%S')
                except (ValueError, TypeError):
                    timestamp = None
            
            hit_time = pos_data.get('hit_time')
            if isinstance(hit_time, datetime):
                hit_time = hit_time.strftime('%Y-%m-%d %H:%M:%S')
            elif isinstance(hit_time, str):
                try:
                    hit_time = datetime.fromisoformat(hit_time).strftime('%Y-%m-%d %H:%M:%S')
                except (ValueError, TypeError):
                    hit_time = None
            
            # Upsert position
            cursor.execute("""
                INSERT OR REPLACE INTO positions (
                    archive_message_id, symbol, alert_type, entry_price, stop_loss,
                    direction, confidence, timestamp,
                    position_state, remaining_size, breakeven_active, trailing_active, highest_price,
                    hit_time, analytics_alert_id, archive_link,
                    last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """, (
                msg_id,
                pos_data.get('symbol'),
                pos_data.get('alert_type'),
                pos_data.get('entry_price'),
                pos_data.get('stop_loss'),
                pos_data.get('direction'),
                pos_data.get('confidence'),
                timestamp,
                pos_data.get('position_state', 'ACTIVE'),
                pos_data.get('remaining_size', 1.0),
                1 if pos_data.get('breakeven_active') else 0,
                1 if pos_data.get('trailing_active') else 0,
                pos_data.get('highest_price'),
                hit_time,
                pos_data.get('analytics_alert_id'),
                pos_data.get('archive_link')
            ))
            
            # Sync partial exits
            partial_exits = pos_data.get('partial_exits', [])
            if partial_exits:
                # Clear existing exits for this position
                cursor.execute("DELETE FROM partial_exits WHERE archive_message_id = ?", (msg_id,))
                
                for exit_data in partial_exits:
                    exit_time = exit_data.get('timestamp')
                    if isinstance(exit_time, datetime):
                        exit_time = exit_time.strftime('%Y-%m-%d %H:%M:%S')
                    elif isinstance(exit_time, str):
                        try:
                            exit_time = datetime.fromisoformat(exit_time).strftime('%Y-%m-%d %H:%M:%S')
                        except (ValueError, TypeError) as e:
                            logger.warning(f"Could not parse timestamp for position {msg_id}: {e}")
                            exit_time = None
                    
                    cursor.execute("""
                        INSERT INTO partial_exits (
                            archive_message_id, exit_time, exit_price, exit_size,
                            exit_pnl_pct, r_multiple, exit_level
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (
                        msg_id,
                        exit_time,
                        exit_data.get('exit_price'),
                        exit_data.get('size'),
                        exit_data.get('pnl_pct'),
                        exit_data.get('r_multiple'),
                        exit_data.get('reason')
                    ))
            
            synced_count += 1
        except Exception as e:
            logger.error(f"Failed to sync position {msg_id}: {e}")
    
    conn.commit()
    conn.close()
    logger.info(f"Synced {synced_count}/{len(positions_dict)} positions to database")
    return synced_count


def get_db_stats():
    """Get database statistics for logging"""
    try:
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        
        cursor.execute("SELECT COUNT(*) FROM alerts")
        alert_count = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM alerts WHERE outcome IN ('WIN', 'LOSS')")
        completed_count = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM positions WHERE position_state = 'ACTIVE'")
        active_positions = cursor.fetchone()[0]
        
        conn.close()
        
        return {
            'total_alerts': alert_count,
            'completed_alerts': completed_count,
            'active_positions': active_positions
        }
    except Exception as e:
        logger.error(f"Failed to get DB stats: {e}")
        return None
