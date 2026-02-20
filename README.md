# Binance Perpetual Futures — Real-Time Market Microstructure Alerts

A production-grade trading alerts system that ingests real-time Binance USDT perpetual futures data via WebSocket, applies multi-factor market microstructure analysis, and delivers actionable signals through Telegram with automated position management.

**Python 3.9+** · **asyncio** · **WebSocket** · **MongoDB** · **SQLite** · **Telegram Bot API**

---

## Key Features

| Capability | Description |
|---|---|
| **Real-Time Data Pipeline** | 6 concurrent WebSocket streams (tickers, funding, perp CVD, spot CVD, liquidations, mark prices) processing 500+ symbols simultaneously |
| **CVD Analysis** | Cumulative Volume Delta computed across 1m, 5m, and 15m timeframes with cross-market (perp vs spot) divergence detection |
| **3 Alert Detectors** | 15-min OI/price divergence (primary), liquidation cascade (fallback), and standalone whale intelligence scoring (fallback) — extensible registry pattern |
| **Whale Intelligence** | Classifies $100K+ trades as smart money vs retail using execution timing, cross-market coordination, and repetitive order pattern detection |
| **Confidence Scoring** | Multi-tier (HIGH/MEDIUM/LOW) with context-aware adjustments based on CVD conflict, volume ratio, BTC correlation, and premium spread |
| **Position Management** | Automated 3-level exits (50% @ 1:1 R/R → 25% @ 2:1 R/R → 25% trailing) with breakeven stops and weighted P&L tracking |
| **Kelly Criterion Gate** | Historical backtest stats feed Kelly fraction calculation — positive edge → take trade, negative → skip (go/no-go, not sizing) |
| **Backtesting Storage** | All alerts + outcomes persisted to SQLite with full context for post-hoc analysis and strategy refinement |
| **Rate Limiting** | Semaphore-based request throttling, staggered order book fetching, WebSocket reconnection with exponential backoff |

---

## Architecture

```
WebSocket Streams (6 concurrent)        REST API (rate-limited)
├─ !ticker@arr                          ├─ Open Interest (batched)
├─ !markPrice@arr@1s                    ├─ Order Book (staggered 5-min)
├─ aggTrade (perp, 100/batch)           └─ Symbol list (8h refresh)
├─ aggTrade (spot, 100/batch)
├─ !forceOrder@arr (liquidations)
└─ markPrice (premium calc)
        │
        ▼
┌─────────────────────────────┐
│   In-Memory Market State    │
│  • Symbol History (3 days)  │
│  • CVD (perp + spot)        │
│  • Order Book Cache         │
│  • Whale Trade History      │
│  • Liquidation Buffer       │
└──────────┬──────────────────┘
           │
           ▼
┌─────────────────────────────┐
│  Alert Engine (3 detectors) │
│  • Confidence scoring       │
│  • Direction determination  │
│  • Cross-market validation  │
│  • Cooldown management      │
└──────────┬──────────────────┘
           │
           ▼
┌──────────────────┐  ┌──────────────┐  ┌──────────────┐
│   Telegram Bot   │  │  Webhook     │  │  SQLite +    │
│   (aiogram 3.x)  │  │  Auto-Trader │  │  MongoDB     │
└──────────────────┘  └──────────────┘  └──────────────┘
```

---

## Project Structure

```
├── config.py                         # Centralized env-based configuration
├── run.py                            # Entry point — initializes all modules
├── .env.example                      # Environment variable template
│
├── src/
│   ├── core/
│   │   ├── cache.py                  # In-memory market state (globals)
│   │   ├── orchestration.py          # 63s monitoring loop, lifecycle
│   │   ├── monitoring.py             # Memory profiling, auto-save
│   │   └── background_tasks.py       # Async background workers
│   │
│   ├── binance/
│   │   └── api.py                    # REST client with rate limiting
│   │
│   ├── websocket/
│   │   └── subscriptions.py          # 6 WebSocket stream handlers
│   │
│   ├── analysis/
│   │   ├── backtest_stats.py         # Historical win/loss stats + Kelly calculation
│   │   ├── confidence.py             # Multi-factor confidence scoring
│   │   ├── cross_market.py           # Cross-market divergence detection
│   │   ├── microstructure.py         # Order flow microstructure analysis
│   │   ├── sentiment.py              # Top trader vs retail divergence
│   │   ├── snapshot.py               # Higher timeframe aggregation
│   │   ├── stop_loss.py              # ATR + support-based stops
│   │   └── whale_intelligence.py     # Smart/dumb money classification
│   │
│   ├── alerts/
│   │   ├── alert_engine.py           # Core alert logic (3 detectors)
│   │   └── delivery.py               # Telegram delivery + webhook
│   │
│   ├── monitoring/
│   │   ├── position_management.py    # 3-level exit management
│   │   └── liquidity.py              # Orderbook absorption tracking
│   │
│   ├── storage/
│   │   ├── persistence.py            # SQLite WAL state persistence
│   │   └── db_sync.py                # Normalized tables for backtesting
│   │
│   ├── analytics/
│   │   └── performance.py            # Win rate, R/R, strategy comparison
│   │
│   └── telegram_bot/
│       └── handlers.py               # Bot commands (/start, /stats, etc.)
│
└── examples/                         # Composable strategy modules
    ├── aggression_switch_strategy.py
    ├── failed_breakout_strategy.py
    ├── invalidation_strategy.py
    └── late_entry_filter.py
```

---

## Alert Detectors

| Detector | Trigger | Timeframe |
|----------|---------|-----------|
| **OI/Price Divergence** | 15-min OI change diverges from price with CVD + volume confirmation | 15m |
| **Liquidation Cascade** | Clustered forced liquidations within a 30s window exceeding USD threshold | Real-time |
| **Whale Intelligence** | $100K+ trade flow scoring (smart money timing, cross-market coordination, repetitive patterns) | Real-time |

New detectors can be added by implementing the `AlertDetector` protocol and registering in `PRIMARY_DETECTORS` or `FALLBACK_DETECTORS`.

---

## Backtesting

Alerts are persisted to SQLite with full context for post-hoc analysis:

```python
import sqlite3, pandas as pd

conn = sqlite3.connect('trading_alerts.db')
df = pd.read_sql_query("""
    SELECT alert_type, confidence,
           COUNT(*) as n,
           AVG(r_multiple) as avg_r,
           SUM(CASE WHEN outcome='WIN' THEN 1 ELSE 0 END) * 100.0 / COUNT(*) as win_pct
    FROM alerts
    WHERE timestamp > datetime('now', '-30 days')
    GROUP BY alert_type, confidence
    ORDER BY avg_r DESC
""", conn)
```

---

## Tech Stack

- **Async I/O**: `asyncio`, `aiohttp`, `websockets`
- **Telegram**: `aiogram 3.x` with FSM state management
- **Database**: MongoDB (user data), SQLite (alert outcomes)
- **Persistence**: SQLite WAL mode with atomic writes
- **Profiling**: `pympler` for runtime memory tracking

---

## License

MIT
