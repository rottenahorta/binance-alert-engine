"""Tests for Kelly Criterion calculation (backtest_stats.py)."""

import pytest
from src.analysis.backtest_stats import calculate_kelly_fraction


class TestKellyFraction:
    """Verify edge, rec string, and clamping logic."""

    def test_positive_edge_standard(self):
        result = calculate_kelly_fraction(win_rate=0.60, avg_win_r=2.0, avg_loss_r=-0.8)
        assert result["kelly_fraction"] > 0
        assert result["edge"] > 0
        assert "Standard" in result["recommendation"] or "Aggressive" in result["recommendation"]

    def test_positive_edge_aggressive(self):
        result = calculate_kelly_fraction(win_rate=0.70, avg_win_r=3.0, avg_loss_r=-0.5)
        assert result["kelly_fraction"] >= 0.40
        assert "Aggressive" in result["recommendation"]

    def test_negative_edge_returns_skip(self):
        result = calculate_kelly_fraction(win_rate=0.30, avg_win_r=0.5, avg_loss_r=-2.0)
        assert result["kelly_fraction"] == 0.0
        assert "SKIP" in result["recommendation"]

    def test_zero_win_rate_returns_skip(self):
        result = calculate_kelly_fraction(win_rate=0.0, avg_win_r=2.0, avg_loss_r=-0.8)
        assert result["kelly_fraction"] == 0.0

    def test_100pct_win_rate_returns_skip(self):
        # win_rate == 1.0 is excluded (no loss data → can't compute)
        result = calculate_kelly_fraction(win_rate=1.0, avg_win_r=2.0, avg_loss_r=-0.8)
        assert result["kelly_fraction"] == 0.0

    def test_negative_avg_win_returns_skip(self):
        result = calculate_kelly_fraction(win_rate=0.60, avg_win_r=-1.0, avg_loss_r=-0.8)
        assert result["kelly_fraction"] == 0.0

    def test_kelly_capped_at_1(self):
        # Extremely high edge should still be capped at 1.0
        result = calculate_kelly_fraction(win_rate=0.99, avg_win_r=10.0, avg_loss_r=-0.01)
        assert result["kelly_fraction"] <= 1.0

    def test_marginal_edge(self):
        result = calculate_kelly_fraction(win_rate=0.52, avg_win_r=1.1, avg_loss_r=-1.0)
        assert result["kelly_fraction"] < 0.10
        assert "Minimal" in result["recommendation"]
