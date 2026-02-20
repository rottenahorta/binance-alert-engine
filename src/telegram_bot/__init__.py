"""Telegram Bot

aiogram-based Telegram bot for alerts and user commands.
"""

from .handlers import register_handlers

__all__ = ['register_handlers']
