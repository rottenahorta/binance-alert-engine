"""Tests for AlertMetrics serialization and PerformanceAnalyzer outcome tracking."""

import pytest
from datetime import datetime, timedelta
from unittest.mock import patch

from src.analytics.performance import AlertMetrics, PerformanceAnalyzer


class TestAlertMetricsSerialization:
    """Ensure to_dict() round-trips correctly."""

    def test_to_dict_converts_timestamps(self, sample_alert_metrics):
        m = sample_alert_metrics()
        d = m.to_dict()
        assert isinstance(d["timestamp"], str)
        assert d["timestamp"].startswith("2025-")

    def test_to_dict_none_exit_time(self, sample_alert_metrics):
        m = sample_alert_metrics()
        d = m.to_dict()
        assert d["exit_time"] is None

    def test_to_dict_preserves_core_fields(self, sample_alert_metrics):
        m = sample_alert_metrics(symbol="ETHUSDT", direction="short")
        d = m.to_dict()
        assert d["symbol"] == "ETHUSDT"
        assert d["direction"] == "short"
        assert d["confidence"] == "HIGH"


class TestPerformanceAnalyzerOutcomes:
    """Basic outcome recording and update logic."""

    @pytest.fixture()
    def analyzer(self, monkeypatch):
        """Create a fresh analyzer (persistence disabled for unit tests)."""
        monkeypatch.setattr(PerformanceAnalyzer, "save_to_disk", lambda self: None)
        monkeypatch.setattr(PerformanceAnalyzer, "load_from_disk", lambda self: None)
        pa = PerformanceAnalyzer()
        return pa

    def test_record_and_retrieve(self, analyzer, sample_alert_metrics):
        m = sample_alert_metrics()
        analyzer.record_alert(m)
        assert m.alert_id in analyzer.alerts
        assert analyzer.alerts[m.alert_id].symbol == "BTCUSDT"

    def test_update_outcome_long_win(self, analyzer, sample_alert_metrics):
        m = sample_alert_metrics(entry_price=42_000.0, stop_loss=41_500.0, direction="long")
        analyzer.record_alert(m)

        analyzer.update_outcome(
            alert_id=m.alert_id,
            outcome="WIN",
            exit_price=43_000.0,
            exit_reason="target_hit",
        )

        updated = analyzer.alerts[m.alert_id]
        assert updated.outcome == "WIN"
        assert updated.pnl_pct > 0
        assert updated.r_multiple is not None and updated.r_multiple > 0

    def test_update_outcome_short_loss(self, analyzer, sample_alert_metrics):
        m = sample_alert_metrics(
            entry_price=42_000.0, stop_loss=42_500.0, direction="short",
            target=41_000.0,
        )
        analyzer.record_alert(m)

        analyzer.update_outcome(
            alert_id=m.alert_id,
            outcome="LOSS",
            exit_price=42_500.0,
            exit_reason="stop_loss",
        )

        updated = analyzer.alerts[m.alert_id]
        assert updated.outcome == "LOSS"
        assert updated.pnl_pct < 0
        assert updated.r_multiple is not None and updated.r_multiple < 0

    def test_update_outcome_scaled(self, analyzer, sample_alert_metrics):
        m = sample_alert_metrics(entry_price=42_000.0, stop_loss=41_500.0)
        analyzer.record_alert(m)

        partial_exits = [
            {"exit_price": 42_500.0, "pnl_pct": 1.19, "size": 0.50},
            {"exit_price": 43_000.0, "pnl_pct": 2.38, "size": 0.25},
        ]

        analyzer.update_outcome_scaled(
            alert_id=m.alert_id,
            outcome="WIN",
            exit_price=41_800.0,  # remaining 25% hit stop
            exit_reason="stop_loss_scaled",
            weighted_pnl_pct=0.50 * 1.19 + 0.25 * 2.38 + 0.25 * (-0.48),
            partial_exits=partial_exits,
        )

        updated = analyzer.alerts[m.alert_id]
        assert updated.scaling_used is True
        assert len(updated.partial_exits) == 2
        assert updated.weighted_pnl_pct is not None

    def test_update_missing_alert_logs_warning(self, analyzer, caplog):
        analyzer.update_outcome(
            alert_id="NONEXISTENT_ID",
            outcome="WIN",
            exit_price=100.0,
            exit_reason="test",
        )
        assert "not found" in caplog.text.lower()
