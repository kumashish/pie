"""Stateful, next-bar-open, cost-aware historical backtesting engine."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import polars as pl
import structlog

from pie.market.backtest.models import BacktestReport, BacktestTrade, SignalDirection
from pie.market.indicators.engine import IndicatorEngine
from pie.market.trend.engine import TrendEngine
from pie.market.trend.models import MarketRegime

logger = structlog.get_logger(__name__)

MINIMUM_HISTORY = 200


@dataclass(frozen=True, slots=True)
class BacktestMetrics:
    """Historical Walk-Forward Backtest Performance Metrics."""

    total_trades: int
    win_rate_pct: float
    profit_factor: float | None
    sharpe_ratio: float
    sortino_ratio: float
    max_drawdown_pct: float
    expectancy: float


def run_walk_forward_backtest(
    returns: Sequence[float],
    risk_free_rate: float = 0.05,
    periods_per_year: float = 12.0,
) -> BacktestMetrics:
    """Calculate Sharpe, Sortino (MAR=0), Profit Factor, Win Rate, and Max Drawdown.

    Uses sample variance (``ddof=1``) and target semi-deviation over all ``n`` periods
    (not only losing trades). Returns ``profit_factor=None`` when there are zero losses
    instead of a fabricated sentinel like ``99.9``.
    """
    if not returns:
        return BacktestMetrics(
            total_trades=0,
            win_rate_pct=0.0,
            profit_factor=None,
            sharpe_ratio=0.0,
            sortino_ratio=0.0,
            max_drawdown_pct=0.0,
            expectancy=0.0,
        )

    n = len(returns)
    wins = [r for r in returns if r > 0.0]
    losses = [r for r in returns if r < 0.0]

    win_rate = round((len(wins) / n) * 100.0, 1)
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))

    if gross_loss > 0.0:
        profit_factor: float | None = round(gross_profit / gross_loss, 2)
    else:
        profit_factor = None

    avg_return = sum(returns) / n
    expectancy = round(avg_return, 4)

    if n > 1:
        variance = sum((r - avg_return) ** 2 for r in returns) / (n - 1)
        stdev = math.sqrt(variance)
    else:
        stdev = 0.0

    # Downside deviation relative to MAR = 0 over full sample n
    downside_variance = sum(min(0.0, r) ** 2 for r in returns) / n
    downside_stdev = math.sqrt(downside_variance)

    ann_factor = math.sqrt(max(1.0, periods_per_year))
    rf_per_period = risk_free_rate / max(1.0, periods_per_year)
    sharpe = round(((avg_return - rf_per_period) / stdev) * ann_factor, 2) if stdev > 0.0 else 0.0
    sortino = (
        round(((avg_return - rf_per_period) / downside_stdev) * ann_factor, 2)
        if downside_stdev > 0.0
        else 0.0
    )

    cumulative = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in returns:
        cumulative *= 1.0 + r
        if cumulative > peak:
            peak = cumulative
        dd = (peak - cumulative) / peak if peak > 0.0 else 0.0
        if dd > max_dd:
            max_dd = dd

    return BacktestMetrics(
        total_trades=n,
        win_rate_pct=win_rate,
        profit_factor=profit_factor,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        max_drawdown_pct=round(max_dd * 100.0, 2),
        expectancy=expectancy,
    )


class TrendBacktester:
    """Stateful directional signal backtester with next-bar open execution and friction costs."""

    def __init__(
        self,
        indicator_engine: IndicatorEngine,
        trend_engine: TrendEngine,
        *,
        maximum_hold_days: int = 37,
        cost_bps_per_side: float = 0.0,
        use_next_bar_open: bool = True,
    ) -> None:
        self.indicator_engine = indicator_engine
        self.trend_engine = trend_engine
        self.maximum_hold_days = maximum_hold_days
        self.cost_bps_per_side = cost_bps_per_side
        self.use_next_bar_open = use_next_bar_open

    @staticmethod
    def _close_trade(
        direction: SignalDirection,
        entry_at: datetime,
        entry_price: float,
        entry_regime: MarketRegime,
        exit_at: datetime,
        exit_price: float,
        exit_reason: str,
        *,
        cost_bps_per_side: float = 0.0,
    ) -> BacktestTrade:
        gross_ret = (
            ((entry_price - exit_price) / entry_price) * 100.0
            if direction == SignalDirection.SHORT
            else ((exit_price - entry_price) / entry_price) * 100.0
        )
        round_trip_cost_pct = (2.0 * cost_bps_per_side) / 100.0
        net_ret = gross_ret - round_trip_cost_pct
        return BacktestTrade(
            direction=direction,
            entry_at=entry_at,
            exit_at=exit_at,
            entry_price=entry_price,
            exit_price=exit_price,
            return_percent=round(net_ret, 2),
            entry_regime=entry_regime,
            exit_reason=exit_reason,
        )

    @staticmethod
    def _direction(regime: MarketRegime) -> SignalDirection | None:
        if regime in {MarketRegime.STRONG_BULL, MarketRegime.BULL}:
            return SignalDirection.LONG
        if regime in {MarketRegime.STRONG_BEAR, MarketRegime.BEAR}:
            return SignalDirection.SHORT
        return None

    @staticmethod
    def _regime_from_score(score: float) -> MarketRegime:
        if score >= 8.0:
            return MarketRegime.STRONG_BULL
        if score >= 6.0:
            return MarketRegime.BULL
        if score >= 4.0:
            return MarketRegime.NEUTRAL
        if score >= 2.0:
            return MarketRegime.BEAR
        return MarketRegime.STRONG_BEAR

    def _rule_weights(self) -> dict[str, float]:
        weights: dict[str, float] = {}
        for rule in self.trend_engine.rules:
            weights[rule.name] = rule.weight
        return weights

    def _compute_feature_frame(self, data: pl.DataFrame) -> pl.DataFrame:
        """Vectorize all trend-rule indicators over history without lookahead."""
        ordered = data.sort("timestamp")
        close = pl.col("close")
        high = pl.col("high")
        low = pl.col("low")
        prev_close = close.shift(1)
        change = close.diff()
        tr = pl.max_horizontal(
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        )
        up_move = high - high.shift(1)
        down_move = low.shift(1) - low
        plus_dm = pl.when((up_move > down_move) & (up_move > 0.0)).then(up_move).otherwise(0.0)
        minus_dm = pl.when((down_move > up_move) & (down_move > 0.0)).then(down_move).otherwise(0.0)

        gains = pl.when(change > 0.0).then(change).otherwise(0.0)
        losses = pl.when(change < 0.0).then(-change).otherwise(0.0)

        frame = ordered.with_columns(
            close.ewm_mean(alpha=2.0 / 21.0, adjust=False).alias("ema20"),
            close.ewm_mean(alpha=2.0 / 51.0, adjust=False).alias("ema50"),
            close.ewm_mean(alpha=2.0 / 201.0, adjust=False).alias("ema200"),
            gains.ewm_mean(alpha=1.0 / 14.0, adjust=False).alias("_avg_gain"),
            losses.ewm_mean(alpha=1.0 / 14.0, adjust=False).alias("_avg_loss"),
            tr.rolling_mean(window_size=14).alias("_tr_sma14"),
            tr.ewm_mean(alpha=1.0 / 14.0, adjust=False).alias("_atr14"),
            plus_dm.ewm_mean(alpha=1.0 / 14.0, adjust=False).alias("_pdm14"),
            minus_dm.ewm_mean(alpha=1.0 / 14.0, adjust=False).alias("_mdm14"),
            close.rolling_mean(window_size=20).alias("_bb_mid"),
            close.rolling_std(window_size=20).alias("_bb_std"),
            (high > high.shift(1)).alias("higher_high"),
            (low > low.shift(1)).alias("higher_low"),
            ((close - close.shift(19)) / close.shift(19)).alias("ret_20d"),
        )
        if "volume" in frame.columns:
            frame = frame.with_columns(
                pl.col("volume").shift(1).rolling_mean(window_size=19).alias("_avg_vol19")
            )
        else:
            frame = frame.with_columns(pl.lit(None).cast(pl.Float64).alias("_avg_vol19"))

        frame = frame.with_columns(
            pl.when((pl.col("_avg_gain") == 0.0) & (pl.col("_avg_loss") == 0.0))
            .then(50.0)
            .when(pl.col("_avg_loss") == 0.0)
            .then(100.0)
            .otherwise(100.0 - (100.0 / (1.0 + (pl.col("_avg_gain") / pl.col("_avg_loss")))))
            .alias("rsi14"),
            (pl.col("_tr_sma14") > pl.col("_tr_sma14").shift(1)).alias("atr_expanding"),
            (100.0 * pl.col("_pdm14") / pl.col("_atr14")).alias("_pdi"),
            (100.0 * pl.col("_mdm14") / pl.col("_atr14")).alias("_mdi"),
            (
                (close - (pl.col("_bb_mid") - 2.0 * pl.col("_bb_std")))
                / pl.when(pl.col("_bb_std") > 0.0).then(4.0 * pl.col("_bb_std")).otherwise(None)
            ).alias("pct_b"),
        )
        dx = (
            100.0
            * (pl.col("_pdi") - pl.col("_mdi")).abs()
            / pl.when((pl.col("_pdi") + pl.col("_mdi")) > 0.0)
            .then(pl.col("_pdi") + pl.col("_mdi"))
            .otherwise(None)
        )
        return frame.with_columns(dx.ewm_mean(alpha=1.0 / 14.0, adjust=False).alias("adx14"))

    def run(self, symbol: str, data: pl.DataFrame) -> BacktestReport:
        """Run a stateful historical signal backtest over OHLCV history."""
        required = {"timestamp", "open", "high", "low", "close"}
        if data.height < MINIMUM_HISTORY or not required.issubset(data.columns):
            raise ValueError(f"Backtest requires {MINIMUM_HISTORY} rows of history, got {data.height}")

        frame = self._compute_feature_frame(data)
        rows = frame.to_dicts()
        weights = self._rule_weights()

        trades: list[BacktestTrade] = []
        active: tuple[SignalDirection, datetime, float, MarketRegime] | None = None
        equity = 1.0
        peak_equity = 1.0
        max_drawdown_pct = 0.0

        def _score_row(row: dict[str, object]) -> MarketRegime:
            evaluated_weight = 0.0
            passed_weight = 0.0

            def _add(name: str, val_ok: bool, cond: bool) -> None:
                nonlocal evaluated_weight, passed_weight
                w = weights.get(name, 0.0)
                if w <= 0.0 or not val_ok:
                    return
                evaluated_weight += w
                if cond:
                    passed_weight += w

            close_v = row.get("close")
            ema20 = row.get("ema20")
            ema50 = row.get("ema50")
            ema200 = row.get("ema200")
            rsi14 = row.get("rsi14")
            adx14 = row.get("adx14")
            atr_exp = row.get("atr_expanding")
            hh = row.get("higher_high")
            hl = row.get("higher_low")
            vol = row.get("volume")
            avg_vol = row.get("_avg_vol19")
            ret20 = row.get("ret_20d")
            pct_b = row.get("pct_b")

            _add(
                "Price above EMA200",
                isinstance(close_v, (int, float)) and isinstance(ema200, (int, float)),
                float(close_v) > float(ema200) if isinstance(close_v, (int, float)) and isinstance(ema200, (int, float)) else False,
            )
            _add(
                "EMA20 above EMA50",
                isinstance(ema20, (int, float)) and isinstance(ema50, (int, float)),
                float(ema20) > float(ema50) if isinstance(ema20, (int, float)) and isinstance(ema50, (int, float)) else False,
            )
            _add(
                "EMA50 above EMA200",
                isinstance(ema50, (int, float)) and isinstance(ema200, (int, float)),
                float(ema50) > float(ema200) if isinstance(ema50, (int, float)) and isinstance(ema200, (int, float)) else False,
            )
            _add(
                "RSI between 50 and 65",
                isinstance(rsi14, (int, float)),
                50.0 <= float(rsi14) <= 65.0 if isinstance(rsi14, (int, float)) else False,
            )
            _add(
                "ADX above 30",
                isinstance(adx14, (int, float)),
                float(adx14) > 30.0 if isinstance(adx14, (int, float)) else False,
            )
            _add("ATR increasing", isinstance(atr_exp, bool), bool(atr_exp))
            _add("Price making higher highs", isinstance(hh, bool), bool(hh))
            _add("Price making higher lows", isinstance(hl, bool), bool(hl))
            _add(
                "Institutional Liquidity & Volume Flow (>500k 20d Avg Vol)",
                isinstance(vol, (int, float)) and isinstance(avg_vol, (int, float)) and float(avg_vol) > 0.0,
                (float(avg_vol) >= 500_000.0 and float(vol) >= float(avg_vol) * 1.05)
                if isinstance(vol, (int, float)) and isinstance(avg_vol, (int, float))
                else False,
            )
            _add(
                "20-Day Momentum Relative Strength",
                isinstance(ret20, (int, float)),
                float(ret20) > 0.0 if isinstance(ret20, (int, float)) else False,
            )
            _add(
                "Bollinger Band Non-Overextended (%B <= 1.02)",
                isinstance(pct_b, (int, float)),
                float(pct_b) <= 1.02 if isinstance(pct_b, (int, float)) else False,
            )

            if evaluated_weight <= 0.0:
                return MarketRegime.UNKNOWN
            score = round((passed_weight / evaluated_weight) * 10.0, 2)
            return self._regime_from_score(score)

        last_idx = len(rows) - 1
        for i in range(MINIMUM_HISTORY - 1, len(rows)):
            row = rows[i]
            regime = _score_row(row)
            direction = self._direction(regime)

            # Determine execution bar (next bar open avoids same-bar close lookahead)
            exec_idx = (i + 1) if (self.use_next_bar_open and i < last_idx) else i
            exec_row = rows[exec_idx]
            exec_ts = exec_row["timestamp"]
            exec_px = float(exec_row["open"] if (self.use_next_bar_open and i < last_idx) else exec_row["close"])
            if exec_px <= 0.0:
                exec_px = float(exec_row["close"])

            if active is None:
                if direction is not None and i < last_idx:
                    active = (direction, exec_ts, exec_px, regime)
            else:
                entry_dir, entry_at, entry_px, entry_regime = active
                # Update mark-to-market equity drawdown at current bar close
                mark_px = float(row["close"])
                unrealized = (
                    (entry_px - mark_px) / entry_px
                    if entry_dir == SignalDirection.SHORT
                    else (mark_px - entry_px) / entry_px
                )
                mtm_equity = equity * (1.0 + unrealized)
                if mtm_equity > peak_equity:
                    peak_equity = mtm_equity
                dd_pct = ((mtm_equity - peak_equity) / peak_equity) * 100.0
                if dd_pct < max_drawdown_pct:
                    max_drawdown_pct = dd_pct

                held_days = (row["timestamp"].date() - entry_at.date()).days
                reversed_signal = direction is not entry_dir
                if held_days >= self.maximum_hold_days or reversed_signal:
                    exit_reason = (
                        "maximum_hold" if held_days >= self.maximum_hold_days else "regime_reversal"
                    )
                    trade = self._close_trade(
                        entry_dir,
                        entry_at,
                        entry_px,
                        entry_regime,
                        exec_ts,
                        exec_px,
                        exit_reason,
                        cost_bps_per_side=self.cost_bps_per_side,
                    )
                    trades.append(trade)
                    equity *= 1.0 + (trade.return_percent / 100.0)
                    if equity > peak_equity:
                        peak_equity = equity
                    dd_realized = ((equity - peak_equity) / peak_equity) * 100.0
                    if dd_realized < max_drawdown_pct:
                        max_drawdown_pct = dd_realized
                    active = None

        if active is not None:
            entry_dir, entry_at, entry_px, entry_regime = active
            last_row = rows[-1]
            trade = self._close_trade(
                entry_dir,
                entry_at,
                entry_px,
                entry_regime,
                last_row["timestamp"],
                float(last_row["close"]),
                "end_of_data",
                cost_bps_per_side=self.cost_bps_per_side,
            )
            trades.append(trade)
            equity *= 1.0 + (trade.return_percent / 100.0)
            if equity > peak_equity:
                peak_equity = equity
            dd_end = ((equity - peak_equity) / peak_equity) * 100.0
            if dd_end < max_drawdown_pct:
                max_drawdown_pct = dd_end

        returns = [t.return_percent for t in trades]
        win_rate = sum(1 for r in returns if r > 0.0) / len(returns) if returns else 0.0
        avg_ret = sum(returns) / len(returns) if returns else 0.0
        cum_ret = (equity - 1.0) * 100.0

        exec_note = "next-bar open" if self.use_next_bar_open else "signal-bar close"
        report = BacktestReport(
            symbol=symbol,
            trades=tuple(trades),
            win_rate=round(win_rate, 4),
            average_return_percent=round(avg_ret, 2),
            cumulative_return_percent=round(cum_ret, 2),
            maximum_drawdown_percent=round(min(0.0, max_drawdown_pct), 2),
            assumptions=(
                "Stateful directional index signal backtest; NOT option-spread P&L.",
                f"Execution lag: {exec_note}; friction: {self.cost_bps_per_side:.1f} bps per side.",
                f"Bull/Strong Bull -> Long, Bear/Strong Bear -> Short; max hold {self.maximum_hold_days} calendar days.",
                "Compounded equity curve with bar-by-bar mark-to-market max drawdown.",
            ),
        )
        logger.info(
            "trend_backtest_completed",
            symbol=symbol,
            trades=len(report.trades),
            win_rate=report.win_rate,
            cum_return_pct=report.cumulative_return_percent,
            max_dd_pct=report.maximum_drawdown_percent,
        )
        return report

    def run_walk_forward_split(
        self,
        symbol: str,
        data: pl.DataFrame,
        split_ratio: float = 0.65,
    ) -> tuple[BacktestReport, BacktestReport]:
        """Run objective in-sample and out-of-sample backtests without lookahead leakage."""
        if not 0.2 <= split_ratio <= 0.9:
            raise ValueError(f"split_ratio must be in [0.2, 0.9], got {split_ratio}")
        ordered = data.sort("timestamp")
        split_idx = int(ordered.height * split_ratio)
        if split_idx < MINIMUM_HISTORY or (ordered.height - split_idx) < MINIMUM_HISTORY:
            raise ValueError("Both in-sample and out-of-sample slices require >= 200 rows.")
        in_sample = self.run(symbol, ordered.slice(0, split_idx))
        out_of_sample = self.run(symbol, ordered.slice(split_idx, ordered.height - split_idx))
        return in_sample, out_of_sample
