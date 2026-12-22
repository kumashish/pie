"""Automated tests for financially critical calculations, risk gates, and data integrity."""

import math
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from pie.config.models import TrendWeights
from pie.market.backtest.engine import TrendBacktester, run_walk_forward_backtest
from pie.market.exit_rules import ExitReason, calculate_dte, evaluate_exit_condition
from pie.market.greeks import (
    INDIA_RISK_FREE_RATE,
    US_RISK_FREE_RATE,
    calculate_greeks,
    calculate_option_price,
    default_risk_free_rate,
)
from pie.market.indicators.engine import IndicatorEngine
from pie.market.nifty_income import (
    IVRegime,
    PlaybookSignalStatus,
    classify_iv_regime,
    format_playbook_signal_markdown,
    PlaybookMeanReversionSignal,
)
from pie.market.payoff import calculate_payoff_diagram
from pie.market.performance import PerformanceTracker
from pie.market.simulation import run_monte_carlo_simulation
from pie.market.strategy import StrategyRecommendation, StrategyType, score_all_strategies, select_strategy
from pie.market.trade_estimate import (
    EstimatedTrade,
    OptionRight,
    TradeLeg,
    _select_expiration,
    calculate_kelly_sizing,
    estimate_trade,
)
from pie.market.trend.engine import TrendEngine
from pie.market.trend.matrix import evaluate_vix_spiking
from pie.market.trend.models import ConfidenceScore, MarketRegime, TrendAnalysis, TrendScore
from pie.market.trend.rules import RuleResult
from pie.market.trend.scoring import calculate_trend_score
from pie.market_data.csv_loader import load_ohlcv_csv
from pie.reporting.notifications import NotificationDispatcher
from pie.risk.policy import (
    CurrencyBook,
    PortfolioRiskState,
    RiskPolicy,
    evaluate_trade_risk,
)


def _rec(strategy: StrategyType, rationale: str = "Test", score: float = 75.0) -> StrategyRecommendation:
    return StrategyRecommendation(
        strategy=strategy,
        actionable=True,
        rationale=rationale,
        fit_scores={strategy.value: score},
    )


# --- Greeks & Put-Call Parity ---

def test_put_call_parity_and_rates() -> None:
    s, k, dte, vol, r, q = 100.0, 102.0, 45, 0.22, 0.065, 0.015
    call = calculate_option_price(s, k, dte, vol, is_call=True, risk_free_rate=r, dividend_yield=q)
    put = calculate_option_price(s, k, dte, vol, is_call=False, risk_free_rate=r, dividend_yield=q)
    t = dte / 365.0
    rhs = s * math.exp(-q * t) - k * math.exp(-r * t)
    assert abs((call - put) - rhs) < 1e-3
    assert default_risk_free_rate("^NSEI") == INDIA_RISK_FREE_RATE
    assert default_risk_free_rate("SPY") == US_RISK_FREE_RATE


def test_greeks_expiry_and_invalid_inputs() -> None:
    itm_call = calculate_greeks(105.0, 100.0, 0, 0.20, is_call=True)
    otm_call = calculate_greeks(95.0, 100.0, 0, 0.20, is_call=True)
    itm_put = calculate_greeks(95.0, 100.0, 0, 0.20, is_call=False)
    assert itm_call.delta == 1.0
    assert otm_call.delta == 0.0
    assert itm_put.delta == -1.0
    with pytest.raises(ValueError):
        calculate_greeks(-10.0, 100.0, 30, 0.20)
    with pytest.raises(ValueError):
        calculate_greeks(100.0, 100.0, 30, 0.0)


# --- Payoff & Monte Carlo Simulation ---

def test_credit_spread_payoff_and_monte_carlo_realistic_pop() -> None:
    legs = (
        TradeLeg(action="sell", right=OptionRight.PUT, strike=490.0),
        TradeLeg(action="buy", right=OptionRight.PUT, strike=485.0),
    )
    diag = calculate_payoff_diagram(500.0, legs, net_premium=-1.25)  # $1.25 credit
    assert diag.max_profit == pytest.approx(1.25, abs=0.01)
    assert diag.max_loss == pytest.approx(-3.75, abs=0.01)
    assert diag.has_unlimited_loss is False

    sim = run_monte_carlo_simulation(500.0, 16.0, 40, legs, net_premium=-1.25, num_paths=5000)
    assert sim.valid is True
    assert 50.0 <= sim.probability_of_profit <= 95.0
    assert sim.cvar_95 >= sim.var_95


def test_naked_call_flags_unlimited_loss() -> None:
    legs = (TradeLeg(action="sell", right=OptionRight.CALL, strike=520.0),)
    diag = calculate_payoff_diagram(500.0, legs, net_premium=-2.0)
    assert diag.has_unlimited_loss is True


def test_simulation_invalid_inputs_fail_closed() -> None:
    legs = (TradeLeg(action="buy", right=OptionRight.CALL, strike=100.0),)
    sim = run_monte_carlo_simulation(0.0, 20.0, 30, legs)
    assert sim.valid is False
    assert sim.probability_of_profit == 0.0


# --- Trade Estimate, Linear Cash Delta, Kelly, Expiries ---

def test_cash_swing_short_has_negative_unit_delta() -> None:
    trade = estimate_trade("SPY", 500.0, 15.0, _rec(StrategyType.CASH_SWING_SHORT), "live", as_of=date(2026, 7, 24))
    assert trade is not None
    assert trade.net_delta == -1.0
    assert trade.net_theta == 0.0
    assert trade.backtest_sharpe is None  # no fake hardcoded Sharpe


def test_iron_condor_trade_has_nonzero_pop_and_credit() -> None:
    trade = estimate_trade("SPY", 500.0, 18.0, _rec(StrategyType.IRON_CONDOR), "live", as_of=date(2026, 7, 24))
    assert trade is not None
    assert trade.net_premium < 0.0  # net credit
    assert 40.0 <= trade.probability_of_profit <= 95.0
    assert trade.cvar_95 >= trade.var_95
    assert trade.backtest_sharpe is None


def test_kelly_zero_edge_returns_zero_allocation() -> None:
    sizing = calculate_kelly_sizing(0.0, StrategyType.CALL_DEBIT_SPREAD, payout_ratio=1.0, win_probability=0.40)
    assert sizing.recommended_allocation_pct == 0.0
    assert sizing.suggested_lots == 0


def test_kelly_never_forces_one_lot_above_risk_budget() -> None:
    sizing = calculate_kelly_sizing(
        80.0,
        StrategyType.CREDIT_SPREAD,
        portfolio_capital=10_000.0,
        payout_ratio=0.40,
        win_probability=0.80,
        max_loss_per_lot=5_000.0,
    )
    assert sizing.suggested_lots == 0


def test_bse_sensex_gets_last_thursday_expiry() -> None:
    exp = _select_expiration(date(2026, 7, 24), StrategyType.CREDIT_SPREAD, "^BSESN")
    assert exp.weekday() == 3  # Thursday (NOT US Friday!)


# --- Exit Rules ---

def test_exit_rules_credit_spread_max_loss_is_stop_loss_not_take_profit() -> None:
    now = datetime(2026, 7, 24, 12, 0, tzinfo=UTC)
    exp = datetime(2026, 8, 28, 12, 0, tzinfo=UTC)
    bear_call = EstimatedTrade(
        strategy=StrategyType.CREDIT_SPREAD,
        expiration=exp.date(),
        spot_price=500.0,
        annualized_vix=16.0,
        vix_source="test",
        expected_move=15.0,
        legs=(
            TradeLeg(action="sell", right=OptionRight.CALL, strike=515.0),
            TradeLeg(action="buy", right=OptionRight.CALL, strike=520.0),
        ),
        exit_strategy=("test",),
        disclaimer="test",
    )
    should_exit, reason = evaluate_exit_condition(
        "SPY", 525.0, exp, "bull", 7.0, "bear", "credit_spread",
        estimated_trade=bear_call, current_time=now,
    )
    assert should_exit is True
    assert reason == ExitReason.STOP_LOSS.value


def test_exit_rules_unparseable_expiry_fails_closed() -> None:
    should_exit, reason = evaluate_exit_condition(
        "SPY", 500.0, "not-a-date", "bull", 7.0, "bull", "credit_spread"
    )
    assert should_exit is True
    assert reason == ExitReason.EXPIRED_OR_INVALID.value
    with pytest.raises(ValueError):
        calculate_dte("not-a-date")


def test_exit_rules_bear_call_ema20_direction() -> None:
    now = datetime(2026, 7, 24, 12, 0, tzinfo=UTC)
    exp = datetime(2026, 8, 28, 12, 0, tzinfo=UTC)
    bear_call = EstimatedTrade(
        strategy=StrategyType.CREDIT_SPREAD,
        expiration=exp.date(),
        spot_price=500.0,
        annualized_vix=16.0,
        vix_source="test",
        expected_move=15.0,
        legs=(
            TradeLeg(action="sell", right=OptionRight.CALL, strike=520.0),
            TradeLeg(action="buy", right=OptionRight.CALL, strike=525.0),
        ),
        exit_strategy=("test",),
        disclaimer="test",
    )
    # Price BELOW EMA20 is favorable for Bear Call Credit Spread -> stay Active
    should_exit, _ = evaluate_exit_condition(
        "SPY", 495.0, exp, "bear", 3.0, "bear", "credit_spread",
        estimated_trade=bear_call, current_time=now, ema20=505.0,
    )
    assert should_exit is False


# --- Risk Policy Gate ---

def test_risk_policy_blocks_undefined_risk_and_kill_switch() -> None:
    naked = estimate_trade("SPY", 500.0, 16.0, _rec(StrategyType.NAKED_CALL), "live", as_of=date(2026, 7, 24))
    res = evaluate_trade_risk("SPY", naked, vix=16.0, as_of=date(2026, 7, 24))
    assert res.approved is False
    assert any("Undefined-risk" in b for b in res.breaches)

    cs = estimate_trade("SPY", 500.0, 16.0, _rec(StrategyType.CREDIT_SPREAD), "live", as_of=date(2026, 7, 24))
    port = PortfolioRiskState(
        book=CurrencyBook.USD,
        nlv=85_000.0,
        peak_nlv=100_000.0,  # -15% drawdown -> kill switch
        cash_available=50_000.0,
        margin_used=10_000.0,
        open_positions=2,
    )
    res_ks = evaluate_trade_risk("SPY", cs, vix=16.0, portfolio=port, policy=RiskPolicy(), as_of=date(2026, 7, 24))
    assert res_ks.approved is False
    assert any("KILL SWITCH" in b for b in res_ks.breaches)


# --- Strategy, Matrix, Playbook, Trend Scoring ---

def test_vix_spike_mandates_no_trade_and_explicit_pct_unit() -> None:
    _, spiking_small, _ = evaluate_vix_spiking(vix=18.0, vix_change_20d=0.8, vix_change_is_ratio=False)
    assert spiking_small is False
    an = TrendAnalysis(
        symbol="SPY",
        timestamp=datetime(2026, 1, 1),
        trend_score=TrendScore(value=7.5),
        confidence=ConfidenceScore(value=1.0),
        regime=MarketRegime.BULL,
        explanation="test",
        indicator_values={},
    )
    rec = select_strategy(an, iv_rank=70.0, vix=32.0)
    assert rec.strategy is StrategyType.NO_TRADE
    assert rec.actionable is False


def test_tradecraft_put_no_phantom_bonus_without_last_price() -> None:
    an = TrendAnalysis(
        symbol="SPY",
        timestamp=datetime(2026, 1, 1),
        trend_score=TrendScore(value=7.0),
        confidence=ConfidenceScore(value=1.0),
        regime=MarketRegime.BULL,
        explanation="test",
        indicator_values={"EMA200": 500.0, "ATR(14)": 5.0},  # no last_price
    )
    scores = score_all_strategies(an, iv_rank=50.0)
    assert scores[StrategyType.TRADECRAFT_PUT].score < 40.0


def test_nifty_playbook_conservative_iv_regime_and_safe_markdown() -> None:
    iv = classify_iv_regime(vix=26.0, iv_rank=15.0)
    assert iv.regime is IVRegime.HIGH_UNSTABLE

    sig = PlaybookMeanReversionSignal(
        symbol="^NSEI",
        status=PlaybookSignalStatus.STAND_ASIDE,
        is_triggered=False,
        close_price=24000.0,
        sma200=None,
        sma20=None,
        sma20_slope=None,
        lower_bb=None,
        upper_bb=None,
        pct_b=None,
        rsi2=None,
        rsi14=None,
        atr14=None,
        day_low=None,
        close_above_sma200=False,
        close_below_lower_bb=False,
        rsi2_below_10=False,
        adequate_liquidity=True,
        risk_limits_pass=False,
        target_exit_price=None,
        stop_loss_spot_price=None,
        strategy_name="Test",
        suggested_structure="Test",
        target_dte_range="30-45 DTE",
        target_short_delta="0.30",
        exit_rules=[],
        rationale="test",
    )
    md = format_playbook_signal_markdown(sig, iv)
    assert "if signal." not in md
    assert "N/A" in md


def test_trend_score_renormalizes_over_evaluated_rules() -> None:
    rules = (
        RuleResult("A", passed=True, evaluated=True, weight=50.0, explanation="ok"),
        RuleResult("B", passed=False, evaluated=False, weight=50.0, explanation="missing"),
    )
    assert calculate_trend_score(rules).value == 10.0


# --- Notifications Exit Alert Bypass ---

def test_exit_alert_bypasses_score_filter_and_preserves_queue_on_failure(tmp_path: Path) -> None:
    disp = NotificationDispatcher(telegram_token="tok", telegram_chat_id="123", max_telegram_messages=1)
    q = tmp_path / "alerts.json"
    low_score_exit = {"symbol": "SPY", "fit_score": 2.0, "signal": "⚠️ Stop Loss", "is_exit": True}
    assert disp.queue_high_conviction_alert(low_score_exit, queue_path=q, is_exit=True) is True
    # Force HTTP failure and verify queue is NOT deleted
    disp._http_post = lambda _url, _data: False  # type: ignore[method-assign]
    disp.flush_queued_alerts(queue_path=q, max_messages=1)
    assert q.exists() is True


# --- Performance Tracker Honesty & Backtest Metrics ---

def test_performance_tracker_never_fabricates_metrics(tmp_path: Path) -> None:
    tracker = PerformanceTracker(
        snapshot_path=tmp_path / "missing_snap.json",
        history_path=tmp_path / "missing_hist.json",
    )
    summary = tracker.calculate_summary()
    assert summary.total_signals == 0
    assert summary.win_rate_percent is None
    assert summary.avg_return_percent is None


def test_walk_forward_backtest_metrics_profit_factor_none_when_no_losses() -> None:
    m = run_walk_forward_backtest([0.05, 0.03, 0.02])
    assert m.profit_factor is None


def test_csv_loader_reads_canonical_lowercase_csv(tmp_path: Path) -> None:
    p = tmp_path / "sample.csv"
    p.write_text(
        "timestamp,open,high,low,close,volume\n2026-01-01 00:00:00,100,102,99,101,1000\n",
        encoding="utf-8",
    )
    df = load_ohlcv_csv(p)
    assert df.height == 1
    assert df["close"][0] == 101.0


def test_stateful_backtester_on_nifty50_csv() -> None:
    nifty = Path("data/market/nifty50_25years_ohlcv_1999_2026.csv")
    if not nifty.exists():
        pytest.skip("NIFTY CSV not present")
    df = load_ohlcv_csv(nifty)
    bt = TrendBacktester(
        IndicatorEngine.default(),
        TrendEngine.from_weights(TrendWeights().as_mapping()),
        cost_bps_per_side=10.0,
    )
    is_rep, oos_rep = bt.run_walk_forward_split("^NSEI", df, split_ratio=0.65)
    assert len(is_rep.trades) > 20
    assert len(oos_rep.trades) > 10
    assert is_rep.maximum_drawdown_percent < 0.0
    assert oos_rep.maximum_drawdown_percent < 0.0
