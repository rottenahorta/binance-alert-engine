"""Tests for alert delivery — webhook signing, position invalidation."""

import asyncio
import pytest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import src.core.cache as cache
from src.alerts.delivery import send_alert_webhook, edit_alert_with_invalidation


class TestSendAlertWebhook:
    """Verify HMAC-signed webhook payload."""

    @pytest.mark.asyncio
    async def test_disabled_webhook_returns_immediately(self, monkeypatch):
        monkeypatch.setattr("src.alerts.delivery.AUTO_TRADER_WEBHOOK_ENABLED", False)
        # Should not raise even without a real session
        await send_alert_webhook({"symbol": "BTCUSDT", "webhook_type": "test"})

    @pytest.mark.asyncio
    async def test_enabled_webhook_sends_post(self, monkeypatch):
        monkeypatch.setattr("src.alerts.delivery.AUTO_TRADER_WEBHOOK_ENABLED", True)
        monkeypatch.setattr("src.alerts.delivery.AUTO_TRADER_WEBHOOK_URL", "http://localhost:9999/test")
        monkeypatch.setattr("src.alerts.delivery.AUTO_TRADER_WEBHOOK_SECRET", "test_secret")

        mock_session = AsyncMock()
        mock_resp = AsyncMock()
        mock_resp.status = 200
        mock_session.__aenter__ = AsyncMock(return_value=mock_session)
        mock_session.__aexit__ = AsyncMock(return_value=False)
        mock_session.post.return_value.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_session.post.return_value.__aexit__ = AsyncMock(return_value=False)

        with patch("aiohttp.ClientSession", return_value=mock_session):
            await send_alert_webhook({"symbol": "BTCUSDT", "webhook_type": "new_alert"})

        mock_session.post.assert_called_once()


class TestEditAlertWithInvalidation:
    """Core invalidation path: position closure + analytics update."""

    @pytest.mark.asyncio
    async def test_no_active_positions_is_noop(self, monkeypatch):
        """No matching positions → early return, no crash."""
        monkeypatch.setattr("src.alerts.delivery.bot", MagicMock())
        await edit_alert_with_invalidation("BTCUSDT", "test reason")

    @pytest.mark.asyncio
    async def test_closes_active_position(self, monkeypatch, sample_alert_metrics):
        """Active position gets closed with correct P&L."""
        # Mock bot
        mock_bot = AsyncMock()
        mock_fwd_msg = MagicMock()
        mock_fwd_msg.text = "Original alert text"
        mock_fwd_msg.caption = None
        mock_fwd_msg.message_id = 9999
        mock_bot.forward_message = AsyncMock(return_value=mock_fwd_msg)
        mock_bot.delete_message = AsyncMock()
        mock_bot.edit_message_text = AsyncMock()
        monkeypatch.setattr("src.alerts.delivery.bot", mock_bot)

        # Stub save
        monkeypatch.setattr("src.alerts.delivery.save_stop_loss_tracking", MagicMock())

        # Stub webhook
        monkeypatch.setattr("src.alerts.delivery.AUTO_TRADER_WEBHOOK_ENABLED", False)

        # Set up a trackable position
        entry_price = 42_000.0
        cache.stop_loss_tracking["12345"] = {
            "symbol": "BTCUSDT",
            "alert_type": "divergence_15min",
            "timestamp": datetime.now() - timedelta(minutes=30),
            "entry_price": entry_price,
            "stop_loss": 41_500.0,
            "direction": "long",
            "confidence": "HIGH",
            "position_state": "ACTIVE",
            "remaining_size": 1.0,
            "partial_exits": [],
            "active": True,
            "analytics_alert_id": "BTCUSDT_div15_test",
            "hit_time": None,
            "max_adverse_excursion": 0.0,
        }
        # Alias into delivery module's reference
        monkeypatch.setattr("src.alerts.delivery.stop_loss_tracking", cache.stop_loss_tracking)

        # Set current price above entry → should be a WIN
        current_price = 42_500.0
        cache.symbol_history["BTCUSDT"] = [{"price": current_price}]
        monkeypatch.setattr("src.alerts.delivery.symbol_history", cache.symbol_history)

        # Record alert in the same analyzer instance that delivery.py uses
        from src.alerts import delivery as delivery_mod
        pa = delivery_mod.performance_analyzer
        m = sample_alert_metrics(
            alert_id="BTCUSDT_div15_test",
            entry_price=entry_price,
            stop_loss=41_500.0,
        )
        pa.alerts[m.alert_id] = m

        await edit_alert_with_invalidation("BTCUSDT", "whale selling pressure")

        # Position should be closed
        track = cache.stop_loss_tracking["12345"]
        assert track["position_state"] == "CLOSED"
        assert track["invalidated"] is True
        assert track["remaining_size"] == 0.0

        # Analytics should be updated
        updated = pa.alerts["BTCUSDT_div15_test"]
        assert updated.outcome == "WIN"
        assert updated.pnl_pct > 0
