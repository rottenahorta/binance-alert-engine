"""Telegram Bot Command Handlers

/start, /status, /stats, /correlation, /leaderboard, /add commands
"""

import asyncio
import aiohttp
import html
from datetime import datetime, timedelta
from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.filters import Command

# Import from refactored modules
from src.core import cache
from src.analytics import performance_analyzer
from src.binance.api import get_binance_symbols, get_binance_ticker, fetch_symbol_data


# FSM states for multi-step commands
class FSM(StatesGroup):
    add_symbol = State()
    broadcast_message = State()


# Helper function
def get_tracked_symbols() -> list:
    """Get list of symbols being tracked"""
    return list(cache.tracked_symbols)


async def start_command(message: types.Message, collection_users):
    """Handle /start command"""
    user_id = message.from_user.id
    username = message.from_user.username
    
    # Create or update user
    await collection_users.update_one(
        {"user_id": user_id},
        {
            "$set": {
                "user_id": user_id,
                "username": username,
                "subscribed": False,
                "created_at": datetime.now(),
            },
            "$setOnInsert": {
                "first_seen": datetime.now(),
            }
        },
        upsert=True
    )
    
    await message.answer(
        "🤖 <b>Binance Perp Alerts Bot</b>\n\n"
        "Track price, funding rate, and open interest changes for Binance USDT perpetuals.\n\n"
        "<b>Commands:</b>\n"
        "/start - Start bot\n"
        "/status - View tracked symbols\n"
        "/add - Add symbol to track (admin only)\n"
        "/stop - Unsubscribe from alerts\n"
        "/stats - View performance statistics\n"
        "/correlation - View correlation analysis\n"
        "/leaderboard - View top trades\n\n",
        parse_mode='HTML'
    )


async def status_command(message: types.Message):
    """Show tracked symbols and their current data"""
    tracked = get_tracked_symbols()
    
    if not tracked:
        await message.answer("No symbols currently tracked.")
        return
    
    response = f"📊 <b>Tracked Symbols ({len(tracked)}):</b>\n\n"
    
    # Get latest data for each symbol
    for symbol in tracked[:10]:  # Limit to 10 for message length
        if symbol in cache.symbol_history and len(cache.symbol_history[symbol]) > 0:
            latest = cache.symbol_history[symbol][-1]
            response += (
                f"<b>{symbol}</b>\n"
                f"Price: ${latest.get('price', 0):.4f}\n"
                f"Funding: {latest.get('funding_rate', 0):+.4f}%\n"
                f"OI: {latest.get('open_interest', 0):,.0f}\n\n"
            )
    
    await message.answer(response, parse_mode='HTML')


async def stop_command(message: types.Message, collection_users):
    """Unsubscribe from alerts"""
    user_id = message.from_user.id
    await collection_users.update_one(
        {"user_id": user_id},
        {"$set": {"subscribed": False}}
    )
    await message.answer("✅ You've been unsubscribed from alerts.")


async def stats_command(message: types.Message):
    """Show performance statistics with baseline and Kelly comparison"""
    
    # Get 24h stats
    stats = performance_analyzer.get_summary_stats(lookback_hours=24)
    
    # Extract approach stats
    b = stats['baseline']
    
    msg = (
        f"📊 <b>24H PERFORMANCE</b>\n\n"
        f"Total Alerts: {stats['total_alerts']} | Active: {stats['active_trades']}\n\n"
        f"<b>Total P&L (Total R):</b>\n"
        f"1️⃣ Baseline (50/25/25):       {b['total_pnl']:+7.2f}% ({b['total_r']:+6.2f}R)\n"
    )
    
    # Detailed baseline stats
    msg += f"<b>Baseline Details:</b>\n"
    msg += f"Completed: {b['completed_trades']} | Win Rate: {b['win_rate']:.1f}%\n"
    msg += f"Avg Win: {b['avg_win']:+.2f}% ({b['avg_win_r']:+.2f}R) | Avg Loss: {b['avg_loss']:+.2f}% ({b['avg_loss_r']:+.2f}R)\n"
    msg += f"Avg Duration: {b['avg_duration']:.0f} min | Profit Factor: {b['profit_factor']:.2f}\n\n"
    
    msg += f"<b>By Alert Type:</b>\n"
    
    for alert_type, data in stats['by_alert_type'].items():
        if data['count'] > 0:
            msg += f"• {alert_type}: {data['win_rate']:.1f}% WR ({data['completed']}/{data['count']}) | Avg: {data['avg_pnl']:+.2f}% ({data['avg_r']:+.2f}R)\n"
    
    msg += f"\n<b>By Confidence:</b>\n"
    for conf, data in stats['by_confidence'].items():
        if data['count'] > 0:
            msg += f"• {conf}: {data['win_rate']:.1f}% WR ({data['completed']}/{data['count']}) | Avg: {data['avg_pnl']:+.2f}% ({data['avg_r']:+.2f}R)\n"
    
    msg += f"\n<b>By Direction:</b>\n"
    for direction, data in stats['by_direction'].items():
        if data['count'] > 0:
            msg += f"• {direction.upper()}: {data['win_rate']:.1f}% WR ({data['completed']}/{data['count']}) | Total: {data['total_pnl']:+.2f}%\nAvg Win: {data['avg_win_r']:+.2f}R | Avg Loss: {data['avg_loss_r']:+.2f}R\n"
    
    
    # Add top hit stops sorted by confidence
    msg += f"\n<b>Top Hit Stops (by Confidence):</b>\n"
    
    # Get hit stop losses
    current_time = datetime.now()
    cutoff_time = current_time - timedelta(hours=8)
    
    recent_stops = []
    older_stops = []
    
    for archive_msg_id, track_data in cache.stop_loss_tracking.items():
        # Only include stops that have been hit AND resulted in a loss
        if track_data.get('hit_time') is not None and not track_data.get('invalidated', False):
            # Check if this was a scaled exit with partial profits
            partial_exits = track_data.get('partial_exits')
            
            # Skip if this was a profitable scaled exit (has partial exits and analytics shows WIN)
            if partial_exits and len(partial_exits) > 0:
                # Check analytics for actual outcome
                analytics_alert_id = track_data.get('analytics_alert_id')
                if analytics_alert_id and analytics_alert_id in performance_analyzer.alerts:
                    alert = performance_analyzer.alerts[analytics_alert_id]
                    # Skip if outcome is WIN or BREAKEVEN (only show losses)
                    if alert.outcome in ['WIN', 'BREAKEVEN']:
                        continue
            
            hit_time = track_data['hit_time']
            if hit_time >= cutoff_time:
                recent_stops.append(track_data)
            else:
                older_stops.append(track_data)
    
    # Define confidence order: HIGH > MEDIUM > LOW > None
    confidence_order = {'HIGH': 0, 'MEDIUM': 1, 'LOW': 2, None: 3}
    
    # Sort both lists by confidence first, then by hit_time (most recent first within each confidence level)
    recent_stops.sort(key=lambda x: (
        confidence_order.get(x.get('confidence'), 3),
        -x.get('hit_time').timestamp() if x.get('hit_time') else 0
    ))
    older_stops.sort(key=lambda x: (
        confidence_order.get(x.get('confidence'), 3),
        -x.get('hit_time').timestamp() if x.get('hit_time') else 0
    ))
    
    # Combine: recent first, then older, take top 20
    active_stops = recent_stops + older_stops
    
    if active_stops:
        # Take top 20
        for stop in active_stops[:20]:
            symbol_short = stop['symbol'][:-4]  # Remove USDT suffix
            direction_emoji = "🟢" if stop['direction'] == 'long' else "🔴"
            confidence = stop.get('confidence') or '-'  # Show dash instead of N/A
            alert_type = stop.get('alert_type') or '-'
            entry = stop['entry_price']
            stop_price = stop['stop_loss']
            archive_link = stop.get('archive_link', '#')
            
            # Calculate distance to stop
            if stop['direction'] == 'long':
                distance_pct = ((stop_price - entry) / entry) * 100
            else:
                distance_pct = ((entry - stop_price) / entry) * 100
            
            msg += f"{direction_emoji} <b>#{symbol_short}</b> {confidence:6} {alert_type[-6:]:6} | ${entry:.4f} → ${stop_price:.4f} ({distance_pct:+.1f}%) <a href=\"{archive_link}\">📋</a>\n"
    else:
        msg += "No active stops currently tracked.\n"
    
    # Add top 5 realized R/R in last 24h
    msg += f"\n<b>Top 5 Realized R/R (24h):</b>\n"
    
    # Get completed trades in last 24h with R/R data
    cutoff_24h = current_time - timedelta(hours=24)
    completed_with_rr = []
    
    for alert in performance_analyzer.alerts.values():
        if (alert.outcome in ['WIN', 'LOSS'] and 
            alert.exit_time and alert.exit_time >= cutoff_24h and
            alert.r_multiple is not None):
            completed_with_rr.append(alert)
    
    # Sort by r_multiple (highest first)
    completed_with_rr.sort(key=lambda x: x.r_multiple, reverse=True)
    
    if completed_with_rr:
        for alert in completed_with_rr[:5]:
            symbol_short = alert.symbol[:-4]
            direction_emoji = "🟢" if alert.direction == 'long' else "🔴"
            confidence = alert.confidence or '-'
            entry = alert.entry_price
            exit_price = alert.exit_price
            
            # Calculate price change
            if alert.direction == 'long':
                price_change_pct = ((exit_price - entry) / entry) * 100
            else:
                price_change_pct = ((entry - exit_price) / entry) * 100
            
            # Get archive link from stop_loss_tracking if available
            archive_link = '#'
            for track_data in cache.stop_loss_tracking.values():
                if (track_data.get('symbol') == alert.symbol and 
                    track_data.get('entry_price') == entry):
                    archive_link = track_data.get('archive_link', '#')
                    break
                if track_data.get('analytics_alert_id') == alert.alert_id:
                    archive_link = track_data.get('archive_link', '#')
                    break
            
            msg += f"{direction_emoji} <b>#{symbol_short}</b> {confidence:6} | ${entry:.4f} → ${exit_price:.4f} ({price_change_pct:+.1f}%) | <b>{alert.r_multiple:+.2f}R</b> <a href=\"{archive_link}\">📋</a>\n"
    else:
        msg += "No completed trades with R/R data in last 24h.\n"
    
    await message.answer(msg, parse_mode='HTML')


async def correlation_command(message: types.Message):
    """Show correlation analysis between context factors and outcomes"""
    
    analysis = performance_analyzer.get_correlation_analysis()
    
    if 'error' in analysis:
        await message.answer(analysis['error'])
        return
    
    vol = analysis['volume_ratio']
    cvd = analysis['cvd_conviction']
    align = analysis['timeframe_alignment']
    
    # Escape HTML entities in threshold suggestion (may contain < or >)
    threshold_suggestion = html.escape(vol['threshold_suggestion'])
    
    msg = (
        f"📈 <b>CORRELATION ANALYSIS</b>\n"
        f"Sample Size: {analysis['sample_size']} completed trades\n\n"
        f"<b>Volume Ratio:</b>\n"
        f"Avg Win: {vol['avg_win']:.2f}x\n"
        f"Avg Loss: {vol['avg_loss']:.2f}x\n"
        f"💡 {threshold_suggestion}\n\n"
        f"<b>CVD Conviction:</b>\n"
        f"Avg Win: {cvd['avg_win']:.1f}%\n"
        f"Avg Loss: {cvd['avg_loss']:.1f}%\n\n"
        f"<b>Timeframe Alignment:</b>\n"
        f"Avg Win: {align['avg_win']:.0f}/100\n"
        f"Avg Loss: {align['avg_loss']:.0f}/100\n"
    )
    
    await message.answer(msg, parse_mode='HTML')


async def leaderboard_command(message: types.Message):
    """Show best and worst performing symbols"""
    
    leaderboard = performance_analyzer.get_best_worst_symbols(lookback_hours=168)  # 7 days
    
    msg = f"🏆 <b>SYMBOL LEADERBOARD (7 Days)</b>\n\n"
    msg += f"<b>Top Performers:</b>\n"
    for i, symbol_data in enumerate(leaderboard['best_performers'][:5], 1):
        msg += f"{i}. {symbol_data['symbol'][:-4]}: {symbol_data['total_pnl']:+.2f}% ({symbol_data['win_rate']:.0f}% WR, {symbol_data['trade_count']} trades)\n"
    
    if leaderboard['worst_performers']:
        msg += f"\n<b>Worst Performers:</b>\n"
        for i, symbol_data in enumerate(leaderboard['worst_performers'][:5], 1):
            msg += f"{i}. {symbol_data['symbol'][:-4]}: {symbol_data['total_pnl']:+.2f}% ({symbol_data['win_rate']:.0f}% WR, {symbol_data['trade_count']} trades)\n"
    
    await message.answer(msg, parse_mode='HTML')


async def add_command(message: types.Message, state_fsm: FSMContext, admin_chat_id: int):
    """Add symbol to tracking (admin only)"""
    if message.from_user.id != admin_chat_id:
        await message.answer("⛔ Admin only command")
        return
    
    await message.answer(
        "Enter symbol to track (e.g., BTCUSDT):\n\n"
        "Or send 'ALL' to track top 50 symbols by volume."
    )
    await state_fsm.set_state(FSM.add_symbol)


async def process_add_symbol(message: types.Message, state_fsm: FSMContext):
    """Process symbol addition"""
    symbol_input = message.text.strip().upper()
    
    async with aiohttp.ClientSession() as session:
        if symbol_input == 'ALL':
            # Add top 50 by volume
            symbols = await get_binance_symbols(session)
            if not symbols:
                await message.answer("❌ Failed to fetch Binance symbols")
                await state_fsm.clear()
                return
            
            # Fetch volume data and sort
            tasks = [get_binance_ticker(session, sym) for sym in symbols[:100]]
            tickers = await asyncio.gather(*tasks)
            tickers = [t for t in tickers if t]
            tickers.sort(key=lambda x: x['quote_volume'], reverse=True)
            
            top_symbols = [t['symbol'] for t in tickers[:50]]
            
            cache.tracked_symbols.update(top_symbols)
            
            await message.answer(f"✅ Added top 50 symbols to tracking:\n{', '.join(top_symbols[:10])}...")
            
        else:
            # Add single symbol
            symbol = symbol_input if symbol_input.endswith('USDT') else f"{symbol_input}USDT"
            
            # Verify symbol exists
            data = await fetch_symbol_data(session, symbol)
            if not data:
                await message.answer(f"❌ Symbol {symbol} not found or data unavailable")
                await state_fsm.clear()
                return
            
            cache.tracked_symbols.add(symbol)
            
            await message.answer(
                f"✅ Now tracking <b>{symbol}</b>\n\n"
                f"Price: ${data['price']:.4f}\n"
                f"Funding: {data['funding_rate']:+.4f}%\n"
                f"OI: {data['open_interest']:,.0f}",
                parse_mode='HTML'
            )
    
    await state_fsm.clear()


def register_handlers(dp, collection_users, admin_chat_id):
    """Register all bot command handlers with the dispatcher
    
    Args:
        dp: Aiogram Dispatcher instance
        collection_users: MongoDB users collection
        admin_chat_id: Admin user ID for restricted commands
    """
    
    @dp.message(Command('start'))
    async def _start(message: types.Message):
        await start_command(message, collection_users)
    
    @dp.message(Command('status'))
    async def _status(message: types.Message):
        await status_command(message)
    
    @dp.message(Command('stop'))
    async def _stop(message: types.Message):
        await stop_command(message, collection_users)
    
    @dp.message(Command('stats'))
    async def _stats(message: types.Message):
        await stats_command(message)
    
    @dp.message(Command('correlation'))
    async def _correlation(message: types.Message):
        await correlation_command(message)
    
    @dp.message(Command('leaderboard'))
    async def _leaderboard(message: types.Message):
        await leaderboard_command(message)
    
    @dp.message(Command('add'))
    async def _add(message: types.Message, state_fsm: FSMContext):
        await add_command(message, state_fsm, admin_chat_id)
    
    @dp.message(FSM.add_symbol)
    async def _process_add(message: types.Message, state_fsm: FSMContext):
        await process_add_symbol(message, state_fsm)
