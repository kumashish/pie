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
    disp._http_post = lambda _url, _data: False  # type: ignore[method-assign,assignment]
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


# --- Delta-Targeted Calibration & Credit/Width Risk Gate ---

def test_iron_condor_delta_calibrated_credit_to_width() -> None:
    trade = estimate_trade(
        "SPY",
        717.08,
        18.0,
        _rec(StrategyType.IRON_CONDOR, score=80.0),
        "live",
        as_of=date(2026, 7, 24),
    )
    assert trade is not None
    assert trade.actual_wing_width is not None and trade.actual_wing_width > 0
    assert trade.credit_to_width_ratio is not None and trade.credit_to_width_ratio >= 0.25
    assert trade.breakeven_win_rate is not None and 50.0 <= trade.breakeven_win_rate <= 75.0
    shorts = [leg for leg in trade.legs if leg.action == "sell"]
    assert all(leg.delta is not None and 0.12 <= abs(leg.delta) <= 0.24 for leg in shorts)


def test_credit_spread_delta_calibrated_and_cw_gate_blocks_low_credit() -> None:
    trade = estimate_trade(
        "^NSEI",
        24865.70,
        15.0,
        _rec(StrategyType.CREDIT_SPREAD, rationale="Bullish credit spread", score=80.0),
        "live",
        as_of=date(2026, 7, 24),
    )
    assert trade is not None
    assert trade.credit_to_width_ratio is not None and trade.credit_to_width_ratio >= 0.25
    assert trade.breakeven_win_rate is not None

    # Force a far-OTM 0.12-delta credit spread -> must fail RiskPolicy credit/width gate
    far_otm = estimate_trade(
        "^NSEI",
        24865.70,
        15.0,
        _rec(StrategyType.CREDIT_SPREAD, rationale="Bullish credit spread", score=80.0),
        "live",
        as_of=date(2026, 7, 24),
        target_short_delta=0.12,
    )
    assert far_otm is not None
    res = evaluate_trade_risk("^NSEI", far_otm, vix=15.0, as_of=date(2026, 7, 24))
    assert res.approved is False
    assert any("Credit-to-width ratio" in b for b in res.breaches)


# --- Realized HV30 & Single-Stock Effective Volatility ---

def test_realized_hv30_and_effective_volatility_resolver() -> None:
    import polars as pl
    from pie.market.vix import calculate_realized_vix, resolve_effective_volatility

    # High-vol single stock (~4% daily swings -> ~60% annualized HV30)
    closes = [100.0 * ((1.04 if i % 2 == 0 else 0.96) ** 1) for i in range(45)]
    df = pl.DataFrame({"close": closes})
    hv = calculate_realized_vix(df, window=30)
    assert hv is not None and hv > 30.0

    # Broad ETF keeps index VIX; single stock uses max(index_vix, HV30)
    etf_vol, etf_src = resolve_effective_volatility("SPY", df, 18.0, "live ^VIX")
    assert etf_vol == 18.0 and etf_src == "live ^VIX"

    stk_vol, stk_src = resolve_effective_volatility("NVDA", df, 18.0, "live ^VIX")
    assert stk_vol == hv and "HV30" in stk_src

    # Non-positive / NaN prices do not crash or leak inf into HV30
    bad_df = pl.DataFrame({"close": [0.0, -5.0, float("nan")] + closes})
    hv_bad = calculate_realized_vix(bad_df, window=30)
    assert hv_bad is not None and hv_bad > 0.0


# --- N(d2), CBOE VIX Two-Zero-Bid Rule, IVR/IVP, Ledger & Paper Simulator ---

def test_itm_probability_nd2_below_call_delta_high_vol() -> None:
    from pie.market.greeks import calculate_itm_probability

    g = calculate_greeks(278.17, 315.0, 37, 0.424, is_call=True, risk_free_rate=0.045)
    p = calculate_itm_probability(278.17, 315.0, 37, 0.424, is_call=True, risk_free_rate=0.045)
    assert p < g.delta


def test_cboe_vix_two_consecutive_zero_bid_truncation_and_interpolation() -> None:
    from pie.market.vix import OptionContract, calculate_cboe_vix, calculate_vix_rank_and_percentile, interpolate_cboe_vix_30d

    base = [
        OptionContract(strike=95.0, option_type="put", bid=2.5, ask=2.7),
        OptionContract(strike=100.0, option_type="put", bid=5.0, ask=5.2),
        OptionContract(strike=100.0, option_type="call", bid=5.0, ask=5.2),
        OptionContract(strike=105.0, option_type="call", bid=2.5, ask=2.7),
    ]
    polluted = base + [
        OptionContract(strike=85.0, option_type="put", bid=0.0, ask=0.1),
        OptionContract(strike=80.0, option_type="put", bid=0.0, ask=0.1),
        OptionContract(strike=50.0, option_type="put", bid=0.0, ask=10.0),  # deep OTM poison quote
    ]
    r_base = calculate_cboe_vix(base, 30 / 365, 0.05)
    r_poll = calculate_cboe_vix(polluted, 30 / 365, 0.05)
    assert r_base.valid and r_poll.valid
    assert r_base.vix == r_poll.vix

    v30 = interpolate_cboe_vix_30d(18.0, 20 / 365, 22.0, 50 / 365)
    assert v30 is not None and 18.0 < v30 < 22.0

    ivr, ivp = calculate_vix_rank_and_percentile([12.0 + i * 0.5 for i in range(40)], current_vix=22.0)
    assert ivr is not None and ivp is not None and 0.0 <= ivr <= 100.0


def test_portfolio_ledger_and_paper_execution_gate(tmp_path: Path) -> None:
    from pie.execution.paper import PaperExecutionSimulator
    from pie.risk.ledger import BookAccount, PortfolioLedger

    ledger = PortfolioLedger(ledger_dir=tmp_path / "ledger")
    ledger.save_account(
        BookAccount(
            book=CurrencyBook.USD,
            nlv=100_000.0,
            peak_nlv=100_000.0,
            cash_available=80_000.0,
        )
    )
    sim = PaperExecutionSimulator(ledger, policy=RiskPolicy())

    # Undefined-risk trade must be blocked by PaperExecutionSimulator
    naked = estimate_trade("SPY", 500.0, 18.0, _rec(StrategyType.NAKED_CALL), "live", as_of=date(2026, 7, 24))
    res_block = sim.submit_shadow_trade("SPY", naked, vix=18.0, as_of=date(2026, 7, 24))
    assert res_block.executed is False
    assert len(ledger.load_positions(CurrencyBook.USD, open_only=True)) == 0

    # Valid defined-risk credit spread with explicit positive edge passes & records immutably
    cs = estimate_trade("SPY", 717.08, 18.0, _rec(StrategyType.CREDIT_SPREAD, rationale="Bullish credit spread", score=90.0), "live", as_of=date(2026, 7, 24))
    assert cs is not None
    # Override kelly with positive test sizing only for verifying ledger round-trip
    from pie.market.trade_estimate import KellySizing
    cs_ok = cs.model_copy(update={
        "kelly_sizing": KellySizing(
            win_probability=0.80, payout_ratio=0.38, half_kelly_fraction=0.01,
            recommended_allocation_pct=1.0, suggested_lots=1, max_risk_amount=1000.0,
        )
    })
    res_ok = sim.submit_shadow_trade("SPY", cs_ok, vix=18.0, sector="ETF", lot_size=100, lots=1, as_of=date(2026, 7, 24))
    assert res_ok.executed is True
    assert res_ok.position_id is not None
    assert len(ledger.load_positions(CurrencyBook.USD, open_only=True)) == 1
    closed = ledger.record_close(CurrencyBook.USD, res_ok.position_id, exit_reason="50% TP", realized_pnl=120.0)
    assert closed.status == "closed"
    assert len(ledger.load_positions(CurrencyBook.USD, open_only=True)) == 0


def test_hmm_unavailable_returns_explicit_invalid() -> None:
    import polars as pl
    from pie.market.indicators.hmm import calculate_hmm_regime

    res = calculate_hmm_regime(pl.DataFrame({"close": [100.0 + i for i in range(50)]}))
    assert res["valid"] is False
    assert res["hmm_bull_prob"] is None


# --- Core Orchestrator, MTF Session Alignment, Wilder SMA Seed ---

def test_analyze_symbol_core_matches_cli_and_web() -> None:
    from decimal import Decimal
    import polars as pl
    from pie.core.models import MarketSnapshot
    from pie.market.analysis import analyze_symbol_core

    closes = [100.0 + i * 0.5 for i in range(220)]
    df = pl.DataFrame({
        "timestamp": [datetime(2025, 1, 1) + __import__("datetime").timedelta(days=i) for i in range(220)],
        "open": closes,
        "high": [c + 1.0 for c in closes],
        "low": [c - 1.0 for c in closes],
        "close": closes,
        "volume": [1_000_000] * 220,
    })
    snap = MarketSnapshot(symbol="SPY", observed_at=datetime(2025, 8, 8), last_price=Decimal(str(closes[-1])))
    res = analyze_symbol_core(
        "SPY", snap, df, index_vix=18.0, index_vix_source="live ^VIX",
        weights=TrendWeights.unified_11_rule(), as_of=date(2025, 8, 8),
    )
    assert res.trend.regime in {MarketRegime.BULL, MarketRegime.STRONG_BULL}
    assert res.pricing_volatility == 18.0
    assert res.risk_check is not None


def test_sma_seeded_wilder_indicators_valid_and_deterministic() -> None:
    import polars as pl
    from pie.market.indicators.adx import ADX
    from pie.market.indicators.atr import ATR
    from pie.market.indicators.ema import EMA
    from pie.market.indicators.rsi import RSI

    closes = [100.0 + i * 0.8 + (2.0 if i % 3 == 0 else -1.0) for i in range(60)]
    df = pl.DataFrame({
        "high": [c + 1.5 for c in closes],
        "low": [c - 1.5 for c in closes],
        "close": closes,
    })
    for ind in (EMA(20, use_sma_seed=True), RSI(14, use_sma_seed=True), ATR(14, use_sma_seed=True), ADX(14, use_sma_seed=True)):
        res = ind.calculate(df)
        assert res.valid is True
        assert res.value is not None and math.isfinite(res.value)
        assert res.metadata.get("use_sma_seed") is True


def test_mtf_resample_preserves_null_volume_and_aligns_session() -> None:
    import polars as pl
    from pie.market.indicators.multi_timeframe_sma import _session_offset_for_every, resample_ohlcv

    assert _session_offset_for_every("1h", is_india=True) == "15m"
    assert _session_offset_for_every("1h", is_india=False) == "30m"
    df = pl.DataFrame({
        "timestamp": [datetime(2026, 1, 1, 9, 15), datetime(2026, 1, 1, 9, 30)],
        "open": [100.0, 101.0],
        "high": [102.0, 103.0],
        "low": [99.0, 100.0],
        "close": [101.0, 102.0],
        "volume": [None, None],
    })
    out = resample_ohlcv(df, "1h", is_india=True)
    assert out.height == 1
    assert out["volume"][0] is None


# --- Live Option Chain, 25Δ IV Skew, Earnings Blackout, VIX History ---

def test_option_chain_pricing_skew_and_null_safety() -> None:
    from pie.market.skew import calculate_option_chain_skew
    from pie.providers.option_chain import OptionChainSnapshot, OptionQuote

    missing = OptionQuote(strike=500.0, right="put", bid=None, ask=2.0)
    assert missing.mid is None
    assert missing.spread_pct is None

    crossed = OptionQuote(strike=500.0, right="put", bid=3.0, ask=2.0)
    assert crossed.mid is None

    exp = date(2026, 8, 28)
    as_of = date(2026, 7, 22)
    quotes = (
        OptionQuote(strike=480.0, right="put", bid=4.8, ask=5.0, iv=22.0, oi=500, delta=-0.25, expiration=exp),
        OptionQuote(strike=470.0, right="put", bid=2.9, ask=3.1, iv=24.0, oi=400, delta=-0.16, expiration=exp),
        OptionQuote(strike=520.0, right="call", bid=4.4, ask=4.6, iv=18.0, oi=600, delta=0.25, expiration=exp),
        OptionQuote(strike=530.0, right="call", bid=2.4, ask=2.6, iv=17.0, oi=450, delta=0.16, expiration=exp),
    )
    chain = OptionChainSnapshot(
        symbol="SPY",
        underlying_price=500.0,
        expiration=exp,
        lot_size=100,
        source="unit_test",
        captured_at=datetime(2026, 7, 22, 12, 0),
        quotes=quotes,
        is_live=True,
    )
    skew = calculate_option_chain_skew(chain, as_of=as_of)
    assert skew.valid is True
    assert skew.source == "option_chain"
    assert skew.put_25d_iv == 22.0
    assert skew.call_25d_iv == 18.0
    assert skew.skew_25_delta == 4.0

    # Empty chain must fail closed
    empty_chain = OptionChainSnapshot(
        symbol="SPY", underlying_price=500.0, expiration=exp, lot_size=100,
        source="unit_test", captured_at=datetime(2026, 7, 22, 12, 0), quotes=(),
    )
    bad_skew = calculate_option_chain_skew(empty_chain, as_of=as_of)
    assert bad_skew.valid is False
    assert bad_skew.skew_25_delta is None


def test_earnings_blackout_and_liquidity_risk_gates() -> None:
    from pie.providers.earnings import EarningsEvent, EarningsStatus, is_within_earnings_blackout

    as_of = date(2026, 7, 22)
    pre = EarningsEvent(symbol="AAPL", earnings_date=date(2026, 8, 1), status=EarningsStatus.CONFIRMED, source="test", is_confirmed=True)
    in_bo, msg = is_within_earnings_blackout(pre, as_of=as_of, pre_days=14, post_days=2)
    assert in_bo is True and msg is not None

    post = EarningsEvent(symbol="AAPL", earnings_date=date(2026, 7, 21), status=EarningsStatus.ESTIMATED, source="test")
    assert is_within_earnings_blackout(post, as_of=as_of, pre_days=14, post_days=2)[0] is True

    safe = EarningsEvent(symbol="AAPL", earnings_date=date(2026, 9, 15), status=EarningsStatus.ESTIMATED, source="test")
    assert is_within_earnings_blackout(safe, as_of=as_of, pre_days=14, post_days=2)[0] is False

    unavail = EarningsEvent(symbol="AAPL", earnings_date=None, status=EarningsStatus.UNAVAILABLE, source="test")
    assert is_within_earnings_blackout(unavail, as_of=as_of)[0] is True

    rec = StrategyRecommendation(strategy=StrategyType.CREDIT_SPREAD, actionable=True, rationale="Bullish credit spread")
    trade = estimate_trade("AAPL", 200.0, 25.0, rec, "test", as_of=as_of)
    assert trade is not None
    # Single stock with unavailable earnings fails closed
    rc_missing = evaluate_trade_risk("AAPL", trade, vix=18.0, as_of=as_of, earnings_event=unavail)
    assert rc_missing.approved is False
    assert any("earnings" in b.lower() for b in rc_missing.breaches)

    # Wide bid/ask spread + low OI on option-chain trade fail closed
    illiquid = trade.model_copy(
        update={
            "pricing_source": "option_chain",
            "chain_is_live": True,
            "max_leg_spread_pct": 18.5,
            "min_leg_open_interest": 12,
        }
    )
    rc_liq = evaluate_trade_risk("AAPL", illiquid, vix=18.0, as_of=as_of, earnings_event=safe)
    assert rc_liq.approved is False
    assert any("bid-ask spread" in b.lower() for b in rc_liq.breaches)
    assert any("open interest" in b.lower() for b in rc_liq.breaches)


def test_vix_history_loader_and_20d_change() -> None:
    from pie.market.vix import calculate_vix_rank_and_percentile, compute_vix_change_20d, infer_vix_symbol, load_vix_history

    assert infer_vix_symbol("^NSEI") == "^INDIAVIX"
    assert infer_vix_symbol("AAPL") == "^VIX"
    us_hist = load_vix_history("^VIX")
    in_hist = load_vix_history("^INDIAVIX")
    assert len(us_hist) >= 252
    assert len(in_hist) >= 252
    us_ivr, us_ivp = calculate_vix_rank_and_percentile(us_hist)
    assert us_ivr is not None and 0.0 <= us_ivr <= 100.0
    assert us_ivp is not None and 0.0 <= us_ivp <= 100.0
    chg = compute_vix_change_20d([20.0] * 20 + [25.0])
    assert chg == 25.0


def test_earnings_spanning_expiration_and_spot_divergence_guard() -> None:
    from pie.providers.earnings import EarningsEvent, EarningsStatus
    from pie.providers.option_chain import OptionChainSnapshot, OptionQuote

    as_of = date(2026, 12, 23)
    rec = StrategyRecommendation(strategy=StrategyType.CREDIT_SPREAD, actionable=True, rationale="Bullish credit spread")
    # Earnings is 36 days away (outside 14d pre-blackout) but BEFORE 37+ DTE expiration
    exp = date(2027, 1, 29)
    divergent_chain = OptionChainSnapshot(
        symbol="AAPL",
        underlying_price=341.51,
        expiration=exp,
        lot_size=100,
        source="unit_test",
        captured_at=datetime(2026, 12, 23, 12, 0),
        quotes=(
            OptionQuote(strike=320.0, right="put", bid=4.0, ask=4.2, iv=25.0, oi=500, expiration=exp),
        ),
        is_live=True,
    )
    est = estimate_trade("AAPL", 329.60, 25.0, rec, "test", as_of=as_of, option_chain=divergent_chain)
    assert est is not None
    assert est.pricing_source == "bs_theoretical"
    assert est.chain_is_live is False
    assert est.spot_divergence_pct is not None and est.spot_divergence_pct > 2.0
    assert est.chain_skipped_reason is not None

    spanning_earn = EarningsEvent(
        symbol="AAPL", earnings_date=date(2027, 1, 28), status=EarningsStatus.ESTIMATED, source="test"
    )
    rc = evaluate_trade_risk("AAPL", est, vix=18.0, as_of=as_of, earnings_event=spanning_earn)
    assert rc.approved is False
    assert any("before trade expiration" in b.lower() for b in rc.breaches)
    assert any("diverges" in w.lower() for w in rc.warnings)


def test_local_option_chain_snapshot_provider(tmp_path: object) -> None:
    import json
    from pathlib import Path
    from pie.providers.option_chain import LocalOptionChainSnapshotProvider

    assert isinstance(tmp_path, Path)
    snap_file = tmp_path / "NSEI.json"
    snap_file.write_text(
        json.dumps({
            "underlying_price": 24500.0,
            "expiration": "2027-01-26",
            "lot_size": 75,
            "source": "broker_export",
            "is_live": False,
            "quotes": [
                {"strike": 24500.0, "right": "put", "bid": 150.0, "ask": 152.0, "iv": 13.5, "oi": 12000},
                {"strike": 24500.0, "right": "call", "bid": None, "ask": 160.0, "iv": None, "oi": None},
            ],
        }),
        encoding="utf-8",
    )
    chain = LocalOptionChainSnapshotProvider(storage_dir=tmp_path).fetch_option_chain("^NSEI", as_of=date(2026, 12, 23))
    assert chain is not None
    assert chain.lot_size == 75
    assert chain.is_live is False
    call_q = chain.find_quote("call", 24500.0)
    assert call_q is not None and call_q.bid is None and call_q.mid is None and call_q.iv is None and call_q.oi is None
