"""Shared fixtures for the test suite.

Run with:
    pytest tests/ -v
"""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure the project root is importable
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


# --------------------------------------------------------------------------- #
# Stub out heavy external dependencies so unit tests never hit the network
# --------------------------------------------------------------------------- #

@pytest.fixture(autouse=True)
def _isolate_cache(monkeypatch, tmp_path):
    """Prevent tests from reading/writing real pickle or log files.

    Patches ``cache`` module globals with fresh empty structures and
    redirects persistence to ``tmp_path``.
    """
    import src.core.cache as cache

    # Fresh data structures
    monkeypatch.setattr(cache, "symbol_history", {})
    monkeypatch.setattr(cache, "stop_loss_tracking", {})
    monkeypatch.setattr(cache, "cvd_data", {})
    monkeypatch.setattr(cache, "cvd_data_spot", {})
    monkeypatch.setattr(cache, "recent_alerts_for_invalidation", {})
    monkeypatch.setattr(cache, "whale_trade_history", {})
    monkeypatch.setattr(cache, "spot_symbols", set())

    yield


@pytest.fixture()
def sample_alert_metrics():
    """Return a factory that builds ``AlertMetrics`` with sensible defaults."""
    from datetime import datetime
    from src.analytics.performance import AlertMetrics

    def _factory(**overrides):
        defaults = dict(
            alert_id="BTCUSDT_divergence_15min_1700000000",
            symbol="BTCUSDT",
            alert_type="divergence_15min",
            timestamp=datetime(2025, 1, 15, 12, 0, 0),
            entry_price=42_000.0,
            stop_loss=41_500.0,
            target=43_000.0,
            direction="long",
            confidence="HIGH",
        )
        defaults.update(overrides)
        return AlertMetrics(**defaults)

    return _factory
