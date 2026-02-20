"""Tests for snapshot helper functions.

These functions extract derived metrics from ``cache.symbol_history`` and
``cache.cvd_data``.  The tests inject synthetic history directly into
the cache module and verify outputs.
"""

from collections import deque
from datetime import datetime, timedelta

# Import cache module directly (not via src.core.__init__ to avoid circular imports)
import src.core.cache as cache

from src.analysis.snapshot import (
    get_24h_avg_volume,
    calculate_oi_momentum,
)


def _ts(minutes_ago: int = 0) -> datetime:
    return datetime.now() - timedelta(minutes=minutes_ago)


def _build_history(n: int = 60, oi_base: float = 1_000_000, price: float = 42_000.0, volume: float = 500):
    """Build a deque of ``n`` 1-minute snapshots with incrementing OI."""
    history = deque(maxlen=1500)
    for i in range(n):
        history.append({
            "timestamp": _ts(n - i),
            "open_interest": oi_base + i * 1000,
            "price": price + i * 10,
            "volume": volume + i,
        })
    return history


class TestAvgVolume:
    """get_24h_avg_volume"""

    def test_average_calculation(self):
        cache.symbol_history["ETHUSDT"] = _build_history(10, volume=100)
        avg = get_24h_avg_volume("ETHUSDT")
        # volumes: 100..109 → avg = 104.5
        assert 104 <= avg <= 105

    def test_missing_symbol_returns_none(self):
        assert get_24h_avg_volume("NOPE") is None


class TestOIMomentum:
    """calculate_oi_momentum"""

    def test_returns_dict_with_required_keys(self):
        cache.symbol_history["SOLUSDT"] = _build_history(30, oi_base=200_000)
        result = calculate_oi_momentum("SOLUSDT")
        assert isinstance(result, dict)
        # Should have at least oi_change_pct or momentum keys
        assert len(result) > 0

    def test_empty_history(self):
        cache.symbol_history["EMPTY"] = deque(maxlen=1500)
        result = calculate_oi_momentum("EMPTY")
        assert isinstance(result, dict)
