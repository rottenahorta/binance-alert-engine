"""Performance Analytics Engine for Trading Alerts

Aggregates and analyzes alert outcomes across all alert types.
Provides comprehensive performance tracking, correlation analysis, and
threshold tuning recommendations.
"""

from dataclasses import dataclass, asdict, fields as dataclass_fields
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from typing import Dict, List, Optional
from collections import defaultdict
import logging

from config import LOG_BACKUP_COUNT, LOG_MAX_BYTES, LOG_FILE

logger = logging.getLogger(__name__)

# Add rotating file handler for persistent logs (10 MB per file, 3 backups)
file_handler = RotatingFileHandler(
    LOG_FILE,
    maxBytes=LOG_MAX_BYTES,
    backupCount=LOG_BACKUP_COUNT,
    encoding='utf-8'
)
file_handler.setLevel(logging.INFO)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))
logger.addHandler(file_handler)


@dataclass
class AlertMetrics:
    """Standardized metrics for any alert type"""
    alert_id: str
    symbol: str
    alert_type: str  # 'divergence_15min', 'whale_intel', 'liquidation_cascade'
    timestamp: datetime
    entry_price: float
    stop_loss: Optional[float]
    target: Optional[float]
    direction: str  # 'long' or 'short'
    confidence: str  # 'HIGH', 'MEDIUM', 'LOW'
    divergence_type: Optional[str] = None  # 'ACCUMULATION', 'DISTRIBUTION', or None for non-divergence alerts
    
    # Context factors (for correlation analysis)
    volume_ratio: Optional[float] = None
    cvd_conviction: Optional[float] = None
    cvd_flow: Optional[str] = None  # 'BUYER' or 'SELLER' aggression
    timeframe_alignment: Optional[int] = None  # 0-100 score
    premium: Optional[float] = None
    btc_correlation: Optional[float] = None
    had_cvd_conflict: Optional[bool] = None  # True if 1m and 5m CVD timeframes disagreed
    price_change_24h: Optional[float] = None  # 24h price change at alert time (for extended move analysis)
    price_change_pct_10m: Optional[float] = None  # 10m price change at alert time (for momentum analysis)
    cvd_trap_ratio: Optional[float] = None  # Perp CVD / Spot CVD ratio (>2.0 = trap risk)
    oi_change_from_24h_low: Optional[float] = None  # OI % change from 24h low at alert time
    oi_change_15m: Optional[float] = None  # OI % change over 15 minutes at alert time
    
    # CVD delta values (for deep analysis - perp + spot)
    cvd_delta_1m: Optional[float] = None  # Perp 1m CVD delta
    cvd_delta_5m: Optional[float] = None  # Perp 5m CVD delta
    cvd_delta_15m: Optional[float] = None  # Perp 15m CVD delta
    cvd_delta_1m_spot: Optional[float] = None  # Spot 1m CVD delta
    cvd_delta_5m_spot: Optional[float] = None  # Spot 5m CVD delta
    cvd_delta_15m_spot: Optional[float] = None  # Spot 15m CVD delta
    
    # Whale intelligence tracking (stores prior whale alerts for this symbol at alert time)
    whale_intelligence_alerts: Optional[List[dict]] = None  # List of {timestamp, score, direction, classification} from whale_first_alerts
    
    # Microstructure and whale repetitive pattern tracking
    microstructure_clustering: Optional[str] = None  # 'HIGHLY CLUSTERED', 'SCATTERED', or None
    whale_repetitive_detected: Optional[bool] = None  # True if repetitive whale orders detected
    whale_repetition_score: Optional[float] = None  # Repetition score 0-100 (% of trades in patterns)
    
    # Liquidation cascade tracking (5min window before alert)
    liquidation_cascade_detected: Optional[bool] = None  # True if cascade within 5min before alert
    liquidation_cascade_type: Optional[str] = None  # 'LONG_LIQUIDATION' or 'SHORT_LIQUIDATION'
    liquidation_cascade_count: Optional[int] = None  # Number of orders in cascade
    liquidation_cascade_total_usd: Optional[float] = None  # Total USD value of cascade
    liquidation_cascade_signal: Optional[str] = None  # 'POTENTIAL_BOTTOM' or 'POTENTIAL_TOP'
    
    # Archive message link (for historical performance lookups)
    archive_message_id: Optional[int] = None  # Telegram message ID in archive channel
    
    # Outcome tracking
    outcome: Optional[str] = None  # 'WIN', 'LOSS', 'BREAKEVEN', 'ACTIVE'
    exit_price: Optional[float] = None
    exit_time: Optional[datetime] = None
    pnl_pct: Optional[float] = None
    duration_minutes: Optional[int] = None
    exit_reason: Optional[str] = None  # 'target', 'stop_loss', 'manual', 'expired', 'stop_loss_scaled'
    max_favorable_excursion: Optional[float] = None  # Max profit reached before exit
    max_adverse_excursion: Optional[float] = None  # Max drawdown before exit
    
    # Position scaling fields (baseline approach)
    partial_exits: Optional[List[dict]] = None  # List of exit records
    weighted_pnl_pct: Optional[float] = None  # P&L accounting for position scaling
    scaling_used: bool = False  # Flag if position was scaled
    
    # R/R tracking (baseline approach)
    r_multiple: Optional[float] = None  # Risk/reward multiple (profit_distance / risk_distance)
    
    # PARALLEL TRACKING: Kelly gate (positive edge → take trade, negative → skip)
    kelly_skipped: bool = False  # True if Kelly was negative (trade skipped)
    
    def to_dict(self) -> dict:
        """Serialize for storage/API"""
        data = asdict(self)
        # Convert datetime objects to ISO strings
        if isinstance(data.get('timestamp'), datetime):
            data['timestamp'] = data['timestamp'].isoformat()
        if isinstance(data.get('exit_time'), datetime):
            data['exit_time'] = data['exit_time'].isoformat()
        return data


class PerformanceAnalyzer:
    """Analyze alert performance across dimensions"""
    
    def __init__(self):
        self.alerts: Dict[str, AlertMetrics] = {}
        self.metrics_by_type: Dict[str, List[AlertMetrics]] = defaultdict(list)
        self.metrics_by_confidence: Dict[str, List[AlertMetrics]] = defaultdict(list)
    
    def record_alert(self, metrics: AlertMetrics):
        """Store new alert for tracking"""
        self.alerts[metrics.alert_id] = metrics
        self.metrics_by_type[metrics.alert_type].append(metrics)
        self.metrics_by_confidence[metrics.confidence].append(metrics)
        logger.info(f"Recorded alert {metrics.alert_id}: {metrics.symbol} {metrics.alert_type} {metrics.direction} @ ${metrics.entry_price:.4f}")
        self.save_to_disk()
    
    def update_outcome(self, alert_id: str, outcome: str, exit_price: float, 
                       exit_reason: str, max_favorable: Optional[float] = None,
                       max_adverse: Optional[float] = None):
        """Update alert with outcome when trade closes"""
        if alert_id not in self.alerts:
            # Fuzzy match: try to find by symbol if exact ID fails
            symbol = alert_id.split('_')[0] if '_' in alert_id else alert_id
            matching_alerts = [
                (aid, a) for aid, a in self.alerts.items() 
                if a.symbol == symbol and a.outcome == 'ACTIVE'
            ]
            
            if matching_alerts:
                # Use the most recent active alert for this symbol
                alert_id, alert = max(matching_alerts, key=lambda x: x[1].timestamp)
                logger.info(f"Alert ID mismatch resolved: using {alert_id} for {symbol}")
            else:
                active_count = len([a for a in self.alerts.values() if a.outcome == 'ACTIVE'])
                # Show active alerts for this symbol for debugging
                symbol_active = [f"{aid} ({a.alert_type}, entry=${a.entry_price:.6f})" 
                                for aid, a in self.alerts.items() 
                                if a.symbol == symbol and a.outcome == 'ACTIVE']
                logger.warning(
                    f"Alert {alert_id} not found for outcome update. "
                    f"Total alerts: {len(self.alerts)}, Active: {active_count}, "
                    f"Symbol: {symbol}, Active alerts for {symbol}: {symbol_active if symbol_active else 'none'}"
                )
                return
        else:
            alert = self.alerts[alert_id]
        
        alert.outcome = outcome
        alert.exit_price = exit_price
        alert.exit_time = datetime.now()
        alert.exit_reason = exit_reason
        alert.duration_minutes = int((alert.exit_time - alert.timestamp).total_seconds() / 60)
        alert.max_favorable_excursion = max_favorable
        alert.max_adverse_excursion = max_adverse
        
        # Calculate P&L
        if alert.direction == 'long':
            alert.pnl_pct = ((exit_price - alert.entry_price) / alert.entry_price) * 100
        else:  # short
            alert.pnl_pct = ((alert.entry_price - exit_price) / alert.entry_price) * 100
        
        # Calculate R/R multiple if stop loss is defined
        if alert.stop_loss and alert.stop_loss > 0:
            risk_distance = abs(alert.entry_price - alert.stop_loss)
            if risk_distance > 0:
                profit_distance = abs(exit_price - alert.entry_price)
                alert.r_multiple = profit_distance / risk_distance
                # Make it negative if it's a loss
                if (alert.direction == 'long' and exit_price < alert.entry_price) or (alert.direction == 'short' and exit_price > alert.entry_price):
                    alert.r_multiple = -alert.r_multiple
        
        logger.info(
            f"Updated outcome for {alert_id}: {outcome} @ ${exit_price:.4f} "
            f"(P&L: {alert.pnl_pct:+.2f}%, Duration: {alert.duration_minutes}min, Reason: {exit_reason})"
        )
        self.save_to_disk()
    
    def update_archive_message_id(self, alert_id: str, archive_message_id: int):
        """Update alert with archive message ID after it's been sent
        
        Args:
            alert_id: Alert identifier
            archive_message_id: Telegram message ID in archive channel
        """
        if alert_id in self.alerts:
            self.alerts[alert_id].archive_message_id = archive_message_id
            logger.info(f"Updated archive_message_id for {alert_id}: {archive_message_id}")
            self.save_to_disk()
        else:
            logger.warning(f"Alert {alert_id} not found for archive_message_id update")
    
    def update_outcome_scaled(self, alert_id: str, outcome: str, exit_price: float,
                             exit_reason: str, weighted_pnl_pct: float,
                             partial_exits: List[dict], max_adverse: Optional[float] = None):
        """Update alert with outcome from scaled exits (multiple partial exits)
        
        Args:
            alert_id: Alert identifier
            outcome: WIN/LOSS/BREAKEVEN based on weighted P&L
            exit_price: Final exit price (stop hit)
            exit_reason: Should be 'stop_loss_scaled'
            weighted_pnl_pct: Total P&L weighted by position sizes
            partial_exits: List of exit records with size, price, pnl_pct
            max_adverse: Maximum adverse excursion
        """
        if alert_id not in self.alerts:
            # Try fuzzy match
            symbol = alert_id.split('_')[0] if '_' in alert_id else alert_id
            matching_alerts = [
                (aid, a) for aid, a in self.alerts.items()
                if a.symbol == symbol and a.outcome == 'ACTIVE'
            ]
            
            if matching_alerts:
                alert_id, alert = max(matching_alerts, key=lambda x: x[1].timestamp)
                logger.info(f"Alert ID mismatch resolved for scaled exit: using {alert_id} for {symbol}")
            else:
                logger.warning(f"Alert {alert_id} not found for scaled outcome update")
                return
        else:
            alert = self.alerts[alert_id]
        
        alert.outcome = outcome
        alert.exit_price = exit_price
        alert.exit_time = datetime.now()
        alert.exit_reason = exit_reason
        alert.duration_minutes = int((alert.exit_time - alert.timestamp).total_seconds() / 60)
        alert.max_adverse_excursion = max_adverse
        
        # Store scaling data
        alert.scaling_used = True
        alert.partial_exits = partial_exits
        alert.weighted_pnl_pct = weighted_pnl_pct
        
        # Also calculate simple P&L for compatibility
        if alert.direction == 'long':
            alert.pnl_pct = ((exit_price - alert.entry_price) / alert.entry_price) * 100
        else:
            alert.pnl_pct = ((alert.entry_price - exit_price) / alert.entry_price) * 100
        
        # Calculate weighted R/R multiple
        if alert.stop_loss and alert.stop_loss > 0:
            risk_distance = abs(alert.entry_price - alert.stop_loss)
            if risk_distance > 0:
                # Weighted R calculation: sum(exit_r * size) for all exits
                total_weighted_r = 0.0
                for exit_data in partial_exits:
                    exit_price_partial = exit_data['exit_price']
                    profit_distance = abs(exit_price_partial - alert.entry_price)
                    r_for_exit = profit_distance / risk_distance
                    # Make negative if loss
                    if (alert.direction == 'long' and exit_price_partial < alert.entry_price) or (alert.direction == 'short' and exit_price_partial > alert.entry_price):
                        r_for_exit = -r_for_exit
                    total_weighted_r += r_for_exit * exit_data['size']
                
                # Add final portion if any
                if alert.direction == 'long':
                    profit_distance_final = abs(exit_price - alert.entry_price)
                else:
                    profit_distance_final = abs(alert.entry_price - exit_price)
                r_final = profit_distance_final / risk_distance
                if (alert.direction == 'long' and exit_price < alert.entry_price) or (alert.direction == 'short' and exit_price > alert.entry_price):
                    r_final = -r_final
                
                # Find remaining size (1.0 - sum of partial exit sizes)
                total_exited = sum(e['size'] for e in partial_exits)
                remaining = 1.0 - total_exited
                if remaining > 0:
                    total_weighted_r += r_final * remaining
                
                alert.r_multiple = total_weighted_r
        
        logger.info(
            f"Updated SCALED outcome for {alert_id}: {outcome} "
            f"(Weighted P&L: {weighted_pnl_pct:+.2f}%, {len(partial_exits)} exits, "
            f"Duration: {alert.duration_minutes}min)"
        )
        self.save_to_disk()
    
    def get_active_alerts(self) -> List[AlertMetrics]:
        """Get all alerts that are currently active (not closed)"""
        return [a for a in self.alerts.values() if a.outcome == 'ACTIVE']
    
    def get_summary_stats(self, lookback_hours: int = 24) -> dict:
        """Generate comprehensive performance report"""
        cutoff = datetime.now() - timedelta(hours=lookback_hours)
        recent = [a for a in self.alerts.values() if a.timestamp > cutoff]
        
        # Calculate baseline stats
        baseline_stats = self._calculate_approach_stats(recent)
        
        # Kelly gate stats: how many trades would have been skipped
        kelly_skipped_count = len([a for a in recent if a.kelly_skipped])
        kelly_taken_count = len(recent) - kelly_skipped_count
        
        return {
            'total_alerts': len(recent),
            'active_trades': len([a for a in recent if a.outcome == 'ACTIVE']),
            'baseline': baseline_stats,
            'kelly_gate': {
                'total': len(recent),
                'taken': kelly_taken_count,
                'skipped': kelly_skipped_count,
            },
            # Legacy fields for backward compatibility (use baseline)
            'total_trades': baseline_stats['completed_trades'],
            'completed_trades': baseline_stats['completed_trades'],
            'win_rate': baseline_stats['win_rate'],
            'total_pnl': baseline_stats['total_pnl'],
            'cumulative_pnl': baseline_stats['total_pnl'],
            'avg_win': baseline_stats['avg_win'],
            'avg_loss': baseline_stats['avg_loss'],
            'avg_win_r': baseline_stats['avg_win_r'],
            'avg_loss_r': baseline_stats['avg_loss_r'],
            'avg_r': baseline_stats['avg_r'],
            'total_r': baseline_stats['total_r'],
            'avg_duration': baseline_stats['avg_duration'],
            'profit_factor': baseline_stats['profit_factor'],
            'by_alert_type': self._breakdown_by_type(recent),
            'by_confidence': self._breakdown_by_confidence(recent),
            'by_direction': self._breakdown_by_direction(recent)
        }
    
    def _calculate_approach_stats(self, alerts: List[AlertMetrics]) -> dict:
        """Calculate stats for baseline approach"""
        get_outcome = lambda a: a.outcome
        get_pnl = lambda a: a.weighted_pnl_pct if a.scaling_used else a.pnl_pct
        get_r = lambda a: a.r_multiple
        
        # Filter completed trades for this approach
        completed = [a for a in alerts if get_outcome(a) in ['WIN', 'LOSS', 'BREAKEVEN']]
        wins = [a for a in completed if get_outcome(a) == 'WIN']
        losses = [a for a in completed if get_outcome(a) == 'LOSS']
        
        if not completed:
            return {
                'completed_trades': 0,
                'win_rate': 0,
                'total_pnl': 0,
                'total_r': 0,
                'avg_win': 0,
                'avg_loss': 0,
                'avg_win_r': 0,
                'avg_loss_r': 0,
                'avg_r': 0,
                'avg_duration': 0,
                'profit_factor': 0
            }
        
        # P&L metrics
        total_pnl = sum(get_pnl(a) for a in completed if get_pnl(a) is not None)
        avg_win = sum(get_pnl(a) for a in wins if get_pnl(a) is not None) / len(wins) if wins else 0
        avg_loss = sum(get_pnl(a) for a in losses if get_pnl(a) is not None) / len(losses) if losses else 0
        
        # Profit factor
        gross_profit = sum(get_pnl(a) for a in wins if get_pnl(a) and get_pnl(a) > 0)
        gross_loss = abs(sum(get_pnl(a) for a in losses if get_pnl(a) and get_pnl(a) < 0))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf')
        
        # R/R metrics
        wins_with_r = [a for a in wins if get_r(a) is not None]
        losses_with_r = [a for a in losses if get_r(a) is not None]
        completed_with_r = [a for a in completed if get_r(a) is not None]
        
        avg_win_r = sum(get_r(a) for a in wins_with_r) / len(wins_with_r) if wins_with_r else 0
        avg_loss_r = sum(get_r(a) for a in losses_with_r) / len(losses_with_r) if losses_with_r else 0
        avg_r = sum(get_r(a) for a in completed_with_r) / len(completed_with_r) if completed_with_r else 0
        total_r = sum(get_r(a) for a in completed_with_r) if completed_with_r else 0
        
        # Duration
        avg_duration = sum(a.duration_minutes for a in completed if a.duration_minutes) / len(completed) if completed else 0
        
        return {
            'completed_trades': len(completed),
            'win_rate': len(wins) / len(completed) * 100,
            'total_pnl': total_pnl,
            'total_r': total_r,
            'avg_win': avg_win,
            'avg_loss': avg_loss,
            'avg_win_r': avg_win_r,
            'avg_loss_r': avg_loss_r,
            'avg_r': avg_r,
            'avg_duration': avg_duration,
            'profit_factor': profit_factor
        }
    
    def _breakdown_by_type(self, alerts: List[AlertMetrics]) -> dict:
        """Performance breakdown by alert type"""
        breakdown = {}
        for alert_type in set(a.alert_type for a in alerts):
            typed = [a for a in alerts if a.alert_type == alert_type]
            completed = [a for a in typed if a.outcome in ['WIN', 'LOSS', 'BREAKEVEN']]
            wins = [a for a in completed if a.outcome == 'WIN']
            
            # Use weighted P&L for scaled exits
            def get_pnl(a):
                return a.weighted_pnl_pct if a.scaling_used else a.pnl_pct
            
            # Calculate R/R metrics
            completed_with_r = [a for a in completed if a.r_multiple is not None]
            avg_r = sum(a.r_multiple for a in completed_with_r) / len(completed_with_r) if completed_with_r else 0
            
            breakdown[alert_type] = {
                'count': len(typed),
                'completed': len(completed),
                'win_rate': len(wins) / len(completed) * 100 if completed else 0,
                'total_pnl': sum(get_pnl(a) for a in completed if get_pnl(a)) if completed else 0,
                'avg_pnl': sum(get_pnl(a) for a in completed if get_pnl(a)) / len(completed) if completed else 0,
                'avg_r': avg_r
            }
        return breakdown
    
    def _breakdown_by_confidence(self, alerts: List[AlertMetrics]) -> dict:
        """Check if confidence scoring actually predicts outcomes"""
        breakdown = {}
        for conf in ['HIGH', 'MEDIUM', 'LOW']:
            conf_alerts = [a for a in alerts if a.confidence == conf]
            completed = [a for a in conf_alerts if a.outcome in ['WIN', 'LOSS', 'BREAKEVEN']]
            wins = [a for a in completed if a.outcome == 'WIN']
            
            # Use weighted P&L for scaled exits
            def get_pnl(a):
                return a.weighted_pnl_pct if a.scaling_used else a.pnl_pct
            
            # Calculate R/R metrics
            completed_with_r = [a for a in completed if a.r_multiple is not None]
            avg_r = sum(a.r_multiple for a in completed_with_r) / len(completed_with_r) if completed_with_r else 0
            
            breakdown[conf] = {
                'count': len(conf_alerts),
                'completed': len(completed),
                'win_rate': len(wins) / len(completed) * 100 if completed else 0,
                'avg_pnl': sum(get_pnl(a) for a in completed if get_pnl(a)) / len(completed) if completed else 0,
                'avg_r': avg_r
            }
        return breakdown
    
    def _breakdown_by_direction(self, alerts: List[AlertMetrics]) -> dict:
        """Long vs Short performance comparison"""
        breakdown = {}
        for direction in ['long', 'short']:
            dir_alerts = [a for a in alerts if a.direction == direction]
            completed = [a for a in dir_alerts if a.outcome in ['WIN', 'LOSS']]
            wins = [a for a in completed if a.outcome == 'WIN']
            
            # Use weighted P&L for scaled exits
            def get_pnl(a):
                return a.weighted_pnl_pct if a.scaling_used else a.pnl_pct
            
            # Calculate R/R metrics
            wins_with_r = [a for a in wins if a.r_multiple is not None]
            losses_with_r = [a for a in [a for a in completed if a.outcome == 'LOSS'] if a.r_multiple is not None]
            
            avg_win_r = sum(a.r_multiple for a in wins_with_r) / len(wins_with_r) if wins_with_r else 0
            avg_loss_r = sum(a.r_multiple for a in losses_with_r) / len(losses_with_r) if losses_with_r else 0
            
            breakdown[direction] = {
                'count': len(dir_alerts),
                'completed': len(completed),
                'win_rate': len(wins) / len(completed) * 100 if completed else 0,
                'total_pnl': sum(get_pnl(a) for a in completed if get_pnl(a)) if completed else 0,
                'avg_win_r': avg_win_r,
                'avg_loss_r': avg_loss_r
            }
        return breakdown
    
    def get_correlation_analysis(self) -> dict:
        """Analyze if context factors predict outcomes"""
        completed = [a for a in self.alerts.values() 
                    if a.outcome in ['WIN', 'LOSS'] and a.volume_ratio]
        
        if len(completed) < 20:
            return {'error': 'Insufficient data for correlation analysis (need 20+ completed trades)'}
        
        wins = [a for a in completed if a.outcome == 'WIN']
        losses = [a for a in completed if a.outcome == 'LOSS']
        
        return {
            'sample_size': len(completed),
            'volume_ratio': {
                'avg_win': sum(a.volume_ratio for a in wins if a.volume_ratio) / len([a for a in wins if a.volume_ratio]),
                'avg_loss': sum(a.volume_ratio for a in losses if a.volume_ratio) / len([a for a in losses if a.volume_ratio]),
                'threshold_suggestion': 'Increase min volume if avg_loss < 1.2x'
            },
            'cvd_conviction': {
                'avg_win': sum(a.cvd_conviction for a in wins if a.cvd_conviction) / len([a for a in wins if a.cvd_conviction]) if any(a.cvd_conviction for a in wins) else 0,
                'avg_loss': sum(a.cvd_conviction for a in losses if a.cvd_conviction) / len([a for a in losses if a.cvd_conviction]) if any(a.cvd_conviction for a in losses) else 0
            },
            'timeframe_alignment': {
                'avg_win': sum(a.timeframe_alignment for a in wins if a.timeframe_alignment) / len([a for a in wins if a.timeframe_alignment]) if any(a.timeframe_alignment for a in wins) else 0,
                'avg_loss': sum(a.timeframe_alignment for a in losses if a.timeframe_alignment) / len([a for a in losses if a.timeframe_alignment]) if any(a.timeframe_alignment for a in losses) else 0
            }
        }
    
    def get_best_worst_symbols(self, lookback_hours: int = 168) -> dict:
        """Get best and worst performing symbols"""
        cutoff = datetime.now() - timedelta(hours=lookback_hours)
        recent = [a for a in self.alerts.values() 
                 if a.timestamp > cutoff and a.outcome in ['WIN', 'LOSS']]
        
        # Use weighted P&L for scaled exits
        def get_pnl(alert):
            return alert.weighted_pnl_pct if alert.scaling_used else alert.pnl_pct
        
        by_symbol = defaultdict(lambda: {'trades': [], 'pnl': 0, 'wins': 0})
        for alert in recent:
            by_symbol[alert.symbol]['trades'].append(alert)
            by_symbol[alert.symbol]['pnl'] += get_pnl(alert) or 0
            if alert.outcome == 'WIN':
                by_symbol[alert.symbol]['wins'] += 1
        
        leaderboard = []
        for symbol, data in by_symbol.items():
            if len(data['trades']) >= 3:  # Minimum 3 trades for significance
                leaderboard.append({
                    'symbol': symbol,
                    'total_pnl': data['pnl'],
                    'win_rate': data['wins'] / len(data['trades']) * 100,
                    'trade_count': len(data['trades'])
                })
        
        sorted_board = sorted(leaderboard, key=lambda x: x['total_pnl'], reverse=True)
        
        return {
            'best_performers': sorted_board[:10],
            'worst_performers': sorted_board[-10:] if len(sorted_board) > 10 else []
        }
    
    def save_to_disk(self):
        """Persist analytics data to SQLite WAL database."""
        try:
            from src.storage.persistence import save_analytics_data
            save_analytics_data(self.alerts)
        except Exception as e:
            logger.error(f"Failed to save analytics data: {e}")
    
    def load_from_disk(self):
        """Load analytics data from SQLite WAL database."""
        try:
            from src.storage.persistence import load_analytics_data
            data = load_analytics_data()
            if not data:
                return
            
            valid_names = {f.name for f in dataclass_fields(AlertMetrics)}
            loaded = 0
            for alert_id, alert_dict in data.items():
                try:
                    filtered = {k: v for k, v in alert_dict.items() if k in valid_names}
                    metrics = AlertMetrics(**filtered)
                    self.alerts[metrics.alert_id] = metrics
                    self.metrics_by_type[metrics.alert_type].append(metrics)
                    self.metrics_by_confidence[metrics.confidence].append(metrics)
                    loaded += 1
                except Exception as e:
                    logger.warning(f"Skipping alert {alert_id}: {e}")
            
            logger.info(f"Loaded {loaded} alerts from database")
            
            # Sync to normalised tables for backtesting queries
            try:
                from src.storage.db_sync import init_database, sync_alerts_to_db
                init_database()
                sync_alerts_to_db(self.alerts)
            except Exception as e:
                logger.error(f"Failed to sync to normalised tables: {e}")
        except Exception as e:
            logger.error(f"Failed to load analytics data: {e}")


# Global analyzer instance
performance_analyzer = PerformanceAnalyzer()
