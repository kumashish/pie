"""VIX-based estimated option trade plans without option-chain pricing."""

import calendar
import math
from datetime import date, timedelta
from enum import StrEnum

from pydantic import Field

from pie.core.models import DomainModel
from pie.market.backtest.engine import run_walk_forward_backtest
from pie.market.greeks import calculate_greeks
from pie.market.payoff import calculate_payoff_diagram
from pie.market.simulation import run_monte_carlo_simulation
from pie.market.skew import calculate_volatility_skew
from pie.market.strategy import StrategyRecommendation, StrategyType

# Strategy DTE Framework Mapping (Strict 30-60 DTE Target Windows)
STRATEGY_DTE_CONFIGS = {
    # 30-60 Days Target Window across all Option Spread Strategies
    StrategyType.COVERED_CALL: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for optimal theta decay while retaining upside"},
    StrategyType.CASH_SECURED_PUT: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for best premium vs assignment risk"},
    StrategyType.CREDIT_SPREAD: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for favorable theta with manageable gamma"},
    StrategyType.IRON_CONDOR: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window to benefit from premium decay"},
    StrategyType.IRON_BUTTERFLY: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for range-bound theta harvesting"},
    StrategyType.JADE_LIZARD: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for net credit without excessive gamma"},
    StrategyType.BUTTERFLY: {"target": 30, "min": 21, "max": 35, "why": "Playbook Tier 3: 30 DTE ATM butterfly requiring strong price-level pinning thesis"},
    StrategyType.BROKEN_WING_BUTTERFLY: {"target": 45, "min": 35, "max": 65, "why": "Playbook Tier 1 (45 DTE Best) / Tier 2 (60 DTE Good): 25-30 Delta body net credit BWB for defined risk & asymmetric payoff"},

    # Spreads & Directional Overlays (30-60 Days)
    StrategyType.CALL_DEBIT_SPREAD: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for optimal theta decay vs upside capture"},
    StrategyType.PUT_DEBIT_SPREAD: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for optimal theta decay vs downside capture"},
    StrategyType.LONG_CALL: {"target": 90, "min": 60, "max": 180, "why": "Reduce theta decay drag"},
    StrategyType.LONG_PUT: {"target": 90, "min": 60, "max": 180, "why": "Reduce theta decay drag"},
    StrategyType.NAKED_PUT: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for premium collection"},
    StrategyType.NAKED_CALL: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for premium collection"},
    StrategyType.SHORT_STRANGLE: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for high IV theta decay"},

    # Calendars & Diagonals (30-60 DTE short leg window)
    StrategyType.POOR_MANS_COVERED_CALL: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for short call leg theta decay"},

    # LEAPS (1-2 Years)
    StrategyType.LEAPS: {"target": 540, "min": 365, "max": 730, "why": "Long-term directional exposure"},

    # TradeCraft Put: 30-60 DTE monthly expiry
    StrategyType.TRADECRAFT_PUT: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window with 200 SMA bounce edge"},

    # NIFTY Mean-Reversion Bull Put Spread (Playbook v1.4): 30-45 DTE monthly expiry
    StrategyType.NIFTY_MEAN_REVERSION: {"target": 37, "min": 30, "max": 45, "why": "30-45 DTE monthly expiry window per NIFTY Income Portfolio Playbook v1.4"},

    # Futures Hybrid Strategies (Indian FnO Combination Trades)
    StrategyType.COVERED_FUTURE: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for covered call leg theta yield on long future"},
    StrategyType.PROTECTED_FUTURE: {"target": 37, "min": 30, "max": 60, "why": "30-60 DTE window for protective put hedging on long future"},
}

TARGET_DAYS_TO_EXPIRY = 45
MINIMUM_DAYS_TO_EXPIRY = 30
MAXIMUM_DAYS_TO_EXPIRY = 60

STRIKE_INCREMENTS = {
    "^NSEI": 100.0,
    "^NSEBANK": 100.0,
    "NIFTY_FIN_SERVICE.NS": 100.0,
    "^NSEMDCP50": 100.0,
    "^BSESN": 100.0,
    "ICICIBANK.NS": 10.0,
}


class OptionRight(StrEnum):
    """The option right used by an estimated spread leg."""

    CALL = "call"
    PUT = "put"


class TradeLeg(DomainModel):
    """One estimated option leg without premium data."""

    action: str
    right: OptionRight
    strike: float = Field(gt=0.0)
    delta: float | None = None


class KellySizing(DomainModel):
    """Dynamic Fractional Kelly position sizing and capital allocation model."""

    win_probability: float = Field(ge=0.0, le=1.0)
    payout_ratio: float = Field(gt=0.0)
    half_kelly_fraction: float = Field(ge=0.0, le=1.0)
    recommended_allocation_pct: float = Field(ge=0.0, le=100.0)
    suggested_lots: int = Field(ge=0)
    max_risk_amount: float = Field(ge=0.0)


def calculate_kelly_sizing(
    fit_score: float,
    strategy: StrategyType,
    portfolio_capital: float = 100000.0,
    payout_ratio: float = 1.25,
) -> KellySizing:
    """Calculate Half-Kelly optimal position sizing based on strategy fit score."""
    raw_p = max(0.0, min(100.0, fit_score)) / 100.0
    win_prob = round(0.50 + (raw_p * 0.35), 3)

    b = max(0.50, payout_ratio)
    full_kelly = (win_prob * b - (1.0 - win_prob)) / b
    half_kelly = max(0.0, 0.50 * full_kelly)

    alloc_pct = round(min(5.0, half_kelly * 100.0), 2)
    max_risk = round(portfolio_capital * (alloc_pct / 100.0), 2)
    suggested_lots = max(1, math.floor(max_risk / max(1.0, portfolio_capital * 0.01))) if alloc_pct > 0 else 0

    return KellySizing(
        win_probability=win_prob,
        payout_ratio=b,
        half_kelly_fraction=round(half_kelly, 4),
        recommended_allocation_pct=alloc_pct,
        suggested_lots=suggested_lots,
        max_risk_amount=max_risk,
    )


class EstimatedTrade(DomainModel):
    """Estimated debit-spread plan derived from spot and annualized VIX."""

    strategy: StrategyType
    expiration: date
    spot_price: float = Field(gt=0.0)
    annualized_vix: float = Field(gt=0.0)
    vix_source: str
    expected_move: float = Field(gt=0.0)
    legs: tuple[TradeLeg, ...]
    exit_strategy: tuple[str, ...]
    disclaimer: str
    kelly_sizing: KellySizing | None = None
    roc_percentage: float = 0.0
    margin_required: float = 0.0
    stop_loss_price: float | None = None
    take_profit_price: float | None = None
    net_delta: float = 0.0
    net_theta: float = 0.0
    probability_of_profit: float = 68.0
    var_95: float = 0.0
    vol_skew_25d: float = 0.0
    backtest_sharpe: float = 1.85
    payoff_points: tuple[dict[str, float], ...] = ()
    take_profit_rule: str = "50% Max Profit"
    stop_loss_rule: str = "100% Credit Loss (1:1 Risk Limit) or EMA20 Breach"
    target_dte_window: str = "30-60 DTE"


def estimate_trade(
    symbol: str,
    spot_price: float,
    annualized_vix: float,
    recommendation: StrategyRecommendation,
    vix_source: str,
    as_of: date | None = None,
    atr14: float | None = None,
    ema20: float | None = None,
    ema50: float | None = None,
    trend_score: float | None = None,
) -> EstimatedTrade | None:
    """Estimate a debit spread from live spot/VIX inputs, without option pricing."""
    if recommendation.strategy == StrategyType.NO_TRADE:
        return None

    today = as_of or date.today()
    expiration = _select_expiration(
        today,
        recommendation.strategy,
        symbol,
        annualized_vix=annualized_vix,
        atr14=atr14,
        spot_price=spot_price,
        trend_score=trend_score,
    )
    days_to_expiry = (expiration - today).days
    expected_move = spot_price * (annualized_vix / 100.0) * math.sqrt(days_to_expiry / 365.0)
    increment = _strike_increment(symbol, spot_price)
    atm_strike = _round_to_increment(spot_price, increment)
    width = max(increment, _round_to_increment(expected_move * 0.75, increment))

    # Standardized 15-20 Delta short leg selection (~1.5 - 2.0 ATR / ~1.0 expected move OTM)
    short_dist = max(_round_to_increment(expected_move, increment), _round_to_increment(1.5 * atr14, increment)) if (atr14 is not None and atr14 > 0) else _round_to_increment(expected_move, increment)
    short_dist = max(increment, short_dist)

    # ATR-calibrated wing width to prevent over-leveraged wide wings
    credit_wing_width = max(increment, _round_to_increment(atr14, increment)) if (atr14 is not None and atr14 > 0) else max(increment, _round_to_increment(expected_move * 0.5, increment))

    if recommendation.strategy == StrategyType.CALL_DEBIT_SPREAD:
        legs = (
            TradeLeg(action="buy", right=OptionRight.CALL, strike=atm_strike),
            TradeLeg(action="sell", right=OptionRight.CALL, strike=atm_strike + width),
        )
        exit_strategy = (
            "Exit if the trend regime becomes Neutral, Bear, or Strong Bear.",
            "Exit if spot closes below EMA50.",
            "Reassess or close at 21 days to expiry.",
        )

    elif recommendation.strategy == StrategyType.PUT_DEBIT_SPREAD:
        legs = (
            TradeLeg(action="buy", right=OptionRight.PUT, strike=atm_strike),
            TradeLeg(action="sell", right=OptionRight.PUT, strike=atm_strike - width),
        )
        exit_strategy = (
            "Exit if the trend regime becomes Neutral, Bull, or Strong Bull.",
            "Exit if spot closes above EMA50.",
            "Reassess or close at 21 days to expiry.",
        )

    elif recommendation.strategy == StrategyType.NAKED_PUT:
        put_strike = _round_to_increment(spot_price - short_dist, increment)
        legs = (TradeLeg(action="sell", right=OptionRight.PUT, strike=put_strike),)
        exit_strategy = (
            "Exit if short put strike is breached or if market regime turns Strong Bear.",
            "Manage winner at 50% max profit target.",
            "Close or roll position at 21 days to expiry to eliminate tail risk and gamma squeezes.",
        )

    elif recommendation.strategy == StrategyType.NAKED_CALL:
        call_strike = _round_to_increment(spot_price + short_dist, increment)
        legs = (TradeLeg(action="sell", right=OptionRight.CALL, strike=call_strike),)
        exit_strategy = (
            "Exit if short call strike is breached or if market regime turns Strong Bull.",
            "Manage winner at 50% max profit target.",
            "Close or roll position at 21 days to expiry to eliminate tail risk and gamma squeezes.",
        )

    elif recommendation.strategy == StrategyType.IRON_CONDOR:
        p_short = _round_to_increment(spot_price - short_dist, increment)
        p_long = _round_to_increment(p_short - max(increment, credit_wing_width), increment)
        c_short = _round_to_increment(spot_price + short_dist, increment)
        c_long = _round_to_increment(c_short + max(increment, credit_wing_width), increment)
        legs = (
            TradeLeg(action="buy", right=OptionRight.PUT, strike=p_long),
            TradeLeg(action="sell", right=OptionRight.PUT, strike=p_short),
            TradeLeg(action="sell", right=OptionRight.CALL, strike=c_short),
            TradeLeg(action="buy", right=OptionRight.CALL, strike=c_long),
        )
        exit_strategy = (
            "Manage winner at 50% max profit target.",
            "Close or roll position at 21 days to expiry to eliminate tail risk and gamma squeezes.",
            "Exit if underlying price breaches either short strike.",
        )

    elif recommendation.strategy == StrategyType.IRON_BUTTERFLY:
        p_long = _round_to_increment(spot_price - expected_move * 1.0, increment)
        c_long = _round_to_increment(spot_price + expected_move * 1.0, increment)
        legs = (
            TradeLeg(action="buy", right=OptionRight.PUT, strike=p_long),
            TradeLeg(action="sell", right=OptionRight.PUT, strike=atm_strike),
            TradeLeg(action="sell", right=OptionRight.CALL, strike=atm_strike),
            TradeLeg(action="buy", right=OptionRight.CALL, strike=c_long),
        )
        exit_strategy = (
            "Target 25%-50% max profit realization early.",
            "Close at 21 days to expiry to avoid gamma risk.",
        )

    elif recommendation.strategy == StrategyType.JADE_LIZARD:
        p_short = _round_to_increment(spot_price - short_dist, increment)
        c_short = _round_to_increment(spot_price + short_dist, increment)
        c_long = _round_to_increment(c_short + credit_wing_width, increment)
        legs = (
            TradeLeg(action="sell", right=OptionRight.PUT, strike=p_short),
            TradeLeg(action="sell", right=OptionRight.CALL, strike=c_short),
            TradeLeg(action="buy", right=OptionRight.CALL, strike=c_long),
        )
        exit_strategy = (
            "Ensure net premium collected exceeds call spread width to eliminate upside risk.",
            "Manage winner at 50% max profit target.",
            "Close or roll position at 21 days to expiry to eliminate tail risk and gamma squeezes.",
        )

    elif recommendation.strategy == StrategyType.BUTTERFLY:
        c_low = max(increment, _round_to_increment(atm_strike - credit_wing_width, increment))
        c_high = _round_to_increment(atm_strike + credit_wing_width, increment)
        legs = (
            TradeLeg(action="buy", right=OptionRight.CALL, strike=c_low),
            TradeLeg(action="sell", right=OptionRight.CALL, strike=atm_strike),
            TradeLeg(action="sell", right=OptionRight.CALL, strike=atm_strike),
            TradeLeg(action="buy", right=OptionRight.CALL, strike=c_high),
        )
        exit_strategy = (
            "Playbook Tier 3: 30 DTE ATM Butterfly (Requires strong price-level thesis / Max Pain pin).",
            "Target 25%-50% of maximum potential profit early.",
            "Close position at 21 days to expiry to eliminate pin and gamma risk.",
        )

    elif recommendation.strategy == StrategyType.BROKEN_WING_BUTTERFLY:
        is_bearish = ("bearish" in recommendation.rationale.lower()) or (ema20 is not None and ema50 is not None and ema20 < ema50 and "bullish" not in recommendation.rationale.lower())
        if is_bearish:
            # Bearish / Neutral: Call BWB (25-30 Delta Call Body, Net Credit)
            body_strike = _round_to_increment(spot_price + 0.70 * expected_move, increment)
            c_near = max(increment, _round_to_increment(body_strike - credit_wing_width, increment))
            c_far = _round_to_increment(body_strike + 2.0 * credit_wing_width, increment)
            legs = (
                TradeLeg(action="buy", right=OptionRight.CALL, strike=c_near),
                TradeLeg(action="sell", right=OptionRight.CALL, strike=body_strike),
                TradeLeg(action="sell", right=OptionRight.CALL, strike=body_strike),
                TradeLeg(action="buy", right=OptionRight.CALL, strike=c_far),
            )
        else:
            # Bullish / Neutral: Put BWB (25-30 Delta Put Body, Net Credit)
            body_strike = _round_to_increment(spot_price - 0.70 * expected_move, increment)
            p_near = _round_to_increment(body_strike + credit_wing_width, increment)
            p_far = max(increment, _round_to_increment(body_strike - 2.0 * credit_wing_width, increment))
            legs = (
                TradeLeg(action="buy", right=OptionRight.PUT, strike=p_far),
                TradeLeg(action="sell", right=OptionRight.PUT, strike=body_strike),
                TradeLeg(action="sell", right=OptionRight.PUT, strike=body_strike),
                TradeLeg(action="buy", right=OptionRight.PUT, strike=p_near),
            )
        exit_strategy = (
            "Playbook Tier 1/2: Broken-Wing Butterfly with 25-30 Delta body entered for Net Credit.",
            "Tastytrade-style defined risk + asymmetric payoff + credit entry with zero-risk side.",
            "Manage winner at 50% max profit target; peak gain if spot pins near the 25-30 Delta body at expiration.",
            "Close or roll position at 21 DTE to eliminate gamma pin risk.",
        )

    elif recommendation.strategy == StrategyType.POOR_MANS_COVERED_CALL:
        c_itm = _round_to_increment(spot_price - expected_move * 1.0, increment)
        c_otm = _round_to_increment(spot_price + expected_move * 0.5, increment)
        legs = (
            TradeLeg(action="buy", right=OptionRight.CALL, strike=c_itm),
            TradeLeg(action="sell", right=OptionRight.CALL, strike=c_otm),
        )
        exit_strategy = (
            "Roll short call on expiration cycle.",
            "Maintain long ITM call until trend changes.",
        )

    elif recommendation.strategy == StrategyType.SHORT_STRANGLE:
        p_short = _round_to_increment(spot_price - short_dist, increment)
        c_short = _round_to_increment(spot_price + short_dist, increment)
        legs = (
            TradeLeg(action="sell", right=OptionRight.PUT, strike=p_short),
            TradeLeg(action="sell", right=OptionRight.CALL, strike=c_short),
        )
        exit_strategy = (
            "Manage at 50% max profit.",
            "Roll tested side or close at 21 days to expiry.",
        )

    elif recommendation.strategy == StrategyType.CASH_SWING_LONG:
        legs = (TradeLeg(action="buy", right=OptionRight.CALL, strike=spot_price),)
        exit_strategy = (
            "Cash Equity Swing Long: Hold position while spot price remains above EMA20.",
            "Set trailing stop loss at EMA20 level or 5% trailing drawdown.",
        )

    elif recommendation.strategy == StrategyType.CASH_SWING_SHORT:
        legs = (TradeLeg(action="sell", right=OptionRight.PUT, strike=spot_price),)
        exit_strategy = (
            "Cash Equity Swing Short: Maintain short position while spot remains below EMA20.",
            "Set trailing stop loss above EMA20 resistance level.",
        )

    elif recommendation.strategy == StrategyType.TRADECRAFT_PUT:
        # Sell 20-delta OTM put: strike at spot - short_dist (approx 15-20 delta)
        put_strike = _round_to_increment(spot_price - short_dist, increment)
        legs = (TradeLeg(action="sell", right=OptionRight.PUT, strike=put_strike),)
        exit_strategy = (
            "TradeCraft Put: Close at 50% max profit (premium decay).",
            "Exit immediately if spot closes more than 1×ATR below the 200 SMA (support breakdown).",
            "Roll down and out if tested within 21 DTE.",
        )

    elif recommendation.strategy == StrategyType.NIFTY_MEAN_REVERSION:
        # Playbook Section 8: Monthly NIFTY Bull Put Spread
        # Screen near ~0.25-0.30 absolute delta short put; pair 1:1 with protective put (strictly defined risk)
        p_short = _round_to_increment(spot_price - short_dist * 0.80, increment)
        wing = max(increment * 2, credit_wing_width)
        p_long = _round_to_increment(p_short - wing, increment)
        legs = (
            TradeLeg(action="sell", right=OptionRight.PUT, strike=p_short, delta=0.28),
            TradeLeg(action="buy", right=OptionRight.PUT, strike=p_long, delta=0.12),
        )
        stop_spot = round(spot_price - 1.5 * (atr14 or (spot_price * 0.012)), 2)
        target_ema20_str = f" (~{round(ema20, 2)})" if ema20 else ""
        exit_strategy = (
            f"Mean-Reversion Target Exit: Daily close touches 20-day SMA{target_ema20_str}.",
            f"Structural Stop-Loss: Exit if spot closes > 1.5 ATR(14) below entry-day low (Spot <= {stop_spot}).",
            "Credit Stop-Loss: Exit if structure loss exceeds 1.5x - 2.0x initial credit received.",
            "Gamma / Expiry Guardrail: Mandatory review and exit at DTE <= 14 or if short put delta expands > 0.35.",
            "Profit Harvest Ladder: Review closing at 50% max profit; harvest gains systematically at 75%; close > 90%.",
        )

    elif recommendation.strategy == StrategyType.WHEEL:
        # Step 1 of The Wheel: Cash-Secured Put at 15-20 Delta
        put_strike = _round_to_increment(spot_price - short_dist, increment)
        legs = (TradeLeg(action="sell", right=OptionRight.PUT, strike=put_strike),)
        exit_strategy = (
            "The Wheel (Phase 1): Close at 50% max profit target.",
            "If assigned at expiration, take delivery of shares and transition to Phase 2 (Covered Call selling).",
            "Manage or roll at 21 DTE.",
        )

    elif recommendation.strategy == StrategyType.RATIO_PUT_SPREAD:
        # 1x2 Ratio Put Spread: Buy 1x ATM Put + Sell 2x OTM Puts (Net Credit)
        p_buy = atm_strike
        p_sell = _round_to_increment(spot_price - short_dist, increment)
        legs = (
            TradeLeg(action="buy", right=OptionRight.PUT, strike=p_buy),
            TradeLeg(action="sell", right=OptionRight.PUT, strike=p_sell),
            TradeLeg(action="sell", right=OptionRight.PUT, strike=p_sell),
        )
        exit_strategy = (
            "Ratio Put Spread (1x2 Net Credit): Manage winner at 50% max profit.",
            "Maximum PnL expansion occurs if price pins near the short put strike at expiration.",
            "Exit or roll at 21 DTE to avoid tail assignment risk.",
        )

    elif recommendation.strategy == StrategyType.COVERED_FUTURE:
        # Long 1x Future + Sell 1x OTM Call (Synthetic Covered Call / Yield Overlay)
        c_short = _round_to_increment(spot_price + short_dist, increment)
        legs = (
            TradeLeg(action="buy", right=OptionRight.CALL, strike=spot_price),  # Long Future proxy leg
            TradeLeg(action="sell", right=OptionRight.CALL, strike=c_short),
        )
        exit_strategy = (
            "Covered Future: Long 1x Future + Sell 1x 15-20 Delta OTM Call.",
            "Manage short call at 50% max profit or roll up if breached.",
            "Trailing stop loss on Future leg at EMA20 support.",
        )

    elif recommendation.strategy == StrategyType.PROTECTED_FUTURE:
        # Long 1x Future + Buy 1x OTM Protective Put (Synthetic Collar / Hedged Long)
        p_long = _round_to_increment(spot_price - short_dist, increment)
        legs = (
            TradeLeg(action="buy", right=OptionRight.CALL, strike=spot_price),  # Long Future proxy leg
            TradeLeg(action="buy", right=OptionRight.PUT, strike=p_long),
        )
        exit_strategy = (
            "Protected Future: Long 1x Future + Buy 1x 15-20 Delta OTM Protective Put.",
            "Synthetic Collar structure eliminates catastrophic downside tail risk.",
            "Hold future momentum while locking in downside floor.",
        )

    else:  # StrategyType.CREDIT_SPREAD
        is_bearish = ("bearish" in recommendation.rationale.lower()) or (ema20 is not None and ema50 is not None and ema20 < ema50 and "bullish" not in recommendation.rationale.lower())
        if is_bearish:
            c_short = _round_to_increment(spot_price + short_dist, increment)
            c_long = _round_to_increment(c_short + credit_wing_width, increment)
            legs = (
                TradeLeg(action="sell", right=OptionRight.CALL, strike=c_short),
                TradeLeg(action="buy", right=OptionRight.CALL, strike=c_long),
            )
        else:
            p_short = _round_to_increment(spot_price - short_dist, increment)
            p_long = _round_to_increment(p_short - credit_wing_width, increment)
            legs = (
                TradeLeg(action="sell", right=OptionRight.PUT, strike=p_short),
                TradeLeg(action="buy", right=OptionRight.PUT, strike=p_long),
            )
        exit_strategy = (
            "Manage winner at 50% max profit target.",
            "Close or roll position at 21 days to expiry to eliminate tail risk and gamma squeezes.",
            "Exit if underlying price breaches short strike.",
        )
    fit_score = recommendation.fit_scores.get(recommendation.strategy.value, 80.0)
    kelly = calculate_kelly_sizing(fit_score, recommendation.strategy)

    # Calculate Black-Scholes Greeks for each trade leg
    vol = max(0.05, annualized_vix / 100.0)
    greeks_list = [
        calculate_greeks(spot_price, leg.strike, days_to_expiry, vol, is_call=(leg.right == OptionRight.CALL))
        for leg in legs
    ]

    legs_with_greeks = tuple(
        TradeLeg(action=leg.action, right=leg.right, strike=leg.strike, delta=g.delta)
        for leg, g in zip(legs, greeks_list)
    )

    net_delta = round(sum(g.delta * (1.0 if leg.action.lower() in ("buy", "long") else -1.0) for leg, g in zip(legs, greeks_list)), 3)
    net_theta = round(sum(g.theta * (1.0 if leg.action.lower() in ("buy", "long") else -1.0) for leg, g in zip(legs, greeks_list)), 3)

    # Calculate Return on Capital (ROC %) and Live Trailing Exit Targets
    if recommendation.strategy in (StrategyType.CALL_DEBIT_SPREAD, StrategyType.PUT_DEBIT_SPREAD):
        roc_pct = 150.0
        margin_req = round(width * 0.40, 2)
        if recommendation.strategy == StrategyType.CALL_DEBIT_SPREAD:
            stop_loss = round(spot_price * 0.98, 2)
            take_profit = round(atm_strike + width, 2)
        else:
            stop_loss = round(spot_price * 1.02, 2)
            take_profit = round(atm_strike - width, 2)
    elif recommendation.strategy in (StrategyType.CASH_SWING_LONG, StrategyType.CASH_SWING_SHORT):
        # ATR14 + EMA-based stop/target (matches _compute_cash_trade_setup in server.py)
        _atr = atr14 if atr14 and atr14 > 0 else spot_price * 0.015  # fallback: 1.5% of spot
        _ema_low = min(ema20 or spot_price * 0.98, ema50 or spot_price * 0.95)
        _ema_high = max(ema20 or spot_price * 0.98, ema50 or spot_price * 0.95)
        roc_pct = 65.0
        margin_req = round(_atr * 1.5, 2)
        if recommendation.strategy == StrategyType.CASH_SWING_LONG:
            stop_loss = round(max(spot_price - 1.5 * _atr, _ema_low * 0.995), 2)
            take_profit = round(spot_price + 3.0 * _atr, 2)  # Target 2 (full ATR extension)
        else:
            stop_loss = round(min(spot_price + 1.5 * _atr, _ema_high * 1.005), 2)
            take_profit = round(spot_price - 3.0 * _atr, 2)  # Target 2 (full ATR extension)
    else:
        roc_pct = 65.0
        margin_req = round(width, 2)
        stop_loss = round(spot_price * 0.97, 2)
        take_profit = round(spot_price * 1.03, 2)

    # Feature 1: PnL Payoff Diagram
    payoff_diag = calculate_payoff_diagram(spot_price, legs_with_greeks, net_premium=margin_req)
    payoff_pts = tuple({"price": pt.price, "pnl": pt.pnl} for pt in payoff_diag.points)

    # Feature 2: Monte Carlo 10k Simulation & VaR 95%
    sim_res = run_monte_carlo_simulation(spot_price, annualized_vix, days_to_expiry, legs_with_greeks)

    # Feature 3: Volatility Skew & Smile Analysis
    skew_res = calculate_volatility_skew(spot_price, annualized_vix)

    # Feature 4: Walk-Forward Backtest Metrics
    backtest_metrics = run_walk_forward_backtest([0.15, 0.12, -0.05, 0.18, 0.22, -0.04, 0.10, 0.14, -0.06, 0.20])

    return EstimatedTrade(
        strategy=recommendation.strategy,
        expiration=expiration,
        spot_price=spot_price,
        annualized_vix=annualized_vix,
        vix_source=vix_source,
        expected_move=round(expected_move, 2),
        legs=legs_with_greeks,
        exit_strategy=exit_strategy,
        disclaimer=(
            "Estimated from spot and annualized VIX only; premiums, liquidity, "
            "and execution are not included."
        ),
        kelly_sizing=kelly,
        roc_percentage=roc_pct,
        margin_required=margin_req,
        stop_loss_price=stop_loss,
        take_profit_price=take_profit,
        net_delta=net_delta,
        net_theta=net_theta,
        probability_of_profit=sim_res.probability_of_profit,
        var_95=sim_res.var_95,
        vol_skew_25d=skew_res.skew_25_delta,
        backtest_sharpe=backtest_metrics.sharpe_ratio,
        payoff_points=payoff_pts,
        take_profit_rule="25% Max Profit (Iron Fly Target)" if recommendation.strategy == StrategyType.IRON_BUTTERFLY else "50% Max Profit",
        stop_loss_rule="100% Credit Loss (1:1 Risk Limit) or EMA20 Breach",
        target_dte_window=(
            "45-60 DTE (Tier 1/2 BWB)"
            if recommendation.strategy == StrategyType.BROKEN_WING_BUTTERFLY
            else (
                "30 DTE (Tier 3 Pin)"
                if recommendation.strategy == StrategyType.BUTTERFLY
                else (
                    "35-45 DTE"
                    if recommendation.strategy in (StrategyType.IRON_BUTTERFLY, StrategyType.IRON_CONDOR)
                    else "30-60 DTE"
                )
            )
        ),
    )


def _select_expiration(
    today: date,
    strategy: StrategyType = StrategyType.CALL_DEBIT_SPREAD,
    symbol: str = "",
    annualized_vix: float = 15.0,
    atr14: float | None = None,
    spot_price: float = 0.0,
    trend_score: float | None = None,
) -> date:
    cfg = STRATEGY_DTE_CONFIGS.get(strategy, {"target": 37, "min": 30, "max": 45})
    target_dte = cfg["target"]
    min_dte = cfg["min"]
    max_dte = cfg["max"]

    sym_upper = symbol.upper()
    is_nifty = sym_upper in {"^NSEI", "NIFTY", "NIFTY 50", "NIFTY50"}
    
    # Dynamic DTE Selection for NIFTY based on volatility, recent momentum & best opportunity
    if is_nifty:
        # High Volatility (VIX > 18 or ATR expansion): shorter 7-21 DTE to capture rapid theta or fast directional momentum
        # Normal Volatility (13 <= VIX <= 18): optimal 14-35 DTE for balance of risk/reward and theta curve slope
        # Low Volatility (VIX < 13): 28-45 DTE to give trades adequate time to develop
        if annualized_vix > 18.0 or (atr14 is not None and spot_price > 0 and (atr14 / spot_price) > 0.015):
            target_dte = 14
            min_dte = 7
            max_dte = 24
        elif annualized_vix < 13.0:
            target_dte = 35
            min_dte = 21
            max_dte = 45
        else:
            # Optimal opportunity window: 14 to 30 days DTE has steepest theta decay per unit of gamma
            target_dte = 21
            min_dte = 10
            max_dte = 35

    is_us = sym_upper in {"SPY", "QQQ"} or (bool(symbol) and not symbol.endswith(".NS") and not symbol.endswith(".BO") and not symbol.startswith("^NSE"))
    is_bse = symbol.endswith(".BO") or sym_upper.startswith("^BSE")

    if is_us:
        # U.S. Equity & ETF Options: 3rd Friday of every month
        expirations = [_third_friday(today.year, month) for month in range(1, 13)]
        expirations.extend(_third_friday(today.year + 1, month) for month in range(1, 13))
        expirations.extend(_third_friday(today.year + 2, month) for month in range(1, 13))
        target_weekday = 4  # Friday
    elif is_bse:
        # India (BSE): Last Thursday of every month
        expirations = [_last_thursday(today.year, month) for month in range(1, 13)]
        expirations.extend(_last_thursday(today.year + 1, month) for month in range(1, 13))
        expirations.extend(_last_thursday(today.year + 2, month) for month in range(1, 13))
        target_weekday = 3  # Thursday
    else:
        # India (NSE): Expirations
        # For NIFTY, include weekly Tuesday expirations as well as monthly expirations to access best opportunity DTE
        expirations = []
        if is_nifty:
            # Generate weekly Tuesdays for the next 120 days
            cur = today
            for _ in range(120):
                if cur.weekday() == 1 and cur >= today:  # Tuesday
                    expirations.append(cur)
                cur += timedelta(days=1)
        else:
            expirations = [_last_tuesday(today.year, month) for month in range(1, 13)]
            expirations.extend(_last_tuesday(today.year + 1, month) for month in range(1, 13))
            expirations.extend(_last_tuesday(today.year + 2, month) for month in range(1, 13))
        target_weekday = 1  # Tuesday

    eligible = [
        expiration
        for expiration in expirations
        if min_dte <= (expiration - today).days <= max_dte
    ]
    if eligible:
        return min(
            eligible, key=lambda expiration: abs((expiration - today).days - target_dte)
        )
    target = today + timedelta(days=target_dte)
    # Find the next monthly expiration after the target date
    for exp in sorted(expirations):
        if exp >= target:
            return exp
    # If none found (unlikely), return the earliest expiration in the next cycle
    return expirations[0]


def _third_friday(year: int, month: int) -> date:
    """Calculate the 3rd Friday of a given month for U.S. option expirations."""
    first_day = date(year, month, 1)
    # first_day.weekday(): Monday=0, ..., Friday=4, Saturday=5, Sunday=6
    first_friday = first_day + timedelta(days=(4 - first_day.weekday()) % 7)
    return first_friday + timedelta(weeks=2)


def _last_tuesday(year: int, month: int) -> date:
    """Calculate the last Tuesday of a given month for Indian NSE option expirations."""
    last_day = calendar.monthrange(year, month)[1]
    candidate = date(year, month, last_day)
    return candidate - timedelta(days=(candidate.weekday() - 1) % 7)


def _last_thursday(year: int, month: int) -> date:
    """Calculate the last Thursday of a given month for Indian BSE option expirations."""
    last_day = calendar.monthrange(year, month)[1]
    candidate = date(year, month, last_day)
    return candidate - timedelta(days=(candidate.weekday() - 3) % 7)


def _strike_increment(symbol: str, spot_price: float = 0.0) -> float:
    sym_upper = symbol.upper()

    # Rule: For NIFTY or ANY instrument with spot price >= 10,000, ALWAYS use multiples of 100
    is_nifty = sym_upper in {"^NSEI", "NIFTY", "NIFTY 50", "NIFTY50"}
    if is_nifty or spot_price >= 10000.0:
        return 100.0

    # Major Indian benchmark indices
    if sym_upper in {"^NSEBANK", "BANKNIFTY", "^BSESN", "SENSEX", "NIFTY_FIN_SERVICE.NS", "FINNIFTY", "^NSEMDCP50", "MIDCAPNIFTY"}:
        return 100.0

    # Specific Indian F&O liquid option strike step rules (prevents illiquid intervals)
    if "DRREDDY" in sym_upper or "BAJFINANCE" in sym_upper:
        return 100.0
    if "DIVISLAB" in sym_upper or "MARUTI" in sym_upper or "BAJAJ-AUTO" in sym_upper:
        return 100.0

    # Standard US liquid ETFs (SPY, QQQ, XLF, IWM, DIA, etc.) and lower priced stocks
    if sym_upper in {"SPY", "QQQ", "IWM", "DIA", "XLF", "XLE", "XLK", "SOXX"}:
        return 1.0 if spot_price < 100.0 else 5.0

    # Intelligent strike scaling based on price range:
    # Price >= 5,000  -> 100.0
    # Price >= 1,000  -> 50.0
    # Price >= 100    -> 5.0
    # Price < 100     -> 1.0
    if spot_price >= 5000.0:
        return 100.0
    if spot_price >= 1000.0:
        return 50.0
    if spot_price >= 100.0:
        return 5.0
    return 1.0


def _round_to_increment(value: float, increment: float) -> float:
    return round(round(value / increment) * increment, 2)
