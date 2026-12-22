"""VIX-based estimated option trade plans without option-chain pricing."""

import calendar
import math
from datetime import date, timedelta
from enum import StrEnum

from pydantic import Field

from pie.core.models import DomainModel
from pie.market.backtest.engine import run_walk_forward_backtest
from pie.market.greeks import (
    OptionGreeks,
    calculate_greeks,
    calculate_itm_probability,
    calculate_option_price,
    default_risk_free_rate,
)
from pie.market.payoff import calculate_payoff_diagram
from pie.market.simulation import run_monte_carlo_simulation
from pie.market.skew import calculate_option_chain_skew, calculate_volatility_skew
from pie.market.strategy import StrategyRecommendation, StrategyType
from pie.providers.option_chain import OptionChainSnapshot, OptionQuote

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
    payout_ratio: float | None = None,
    win_probability: float | None = None,
    kelly_fraction: float = 0.25,
    max_allocation_pct: float = 2.0,
    max_loss_per_lot: float | None = None,
) -> KellySizing:
    """Calculate conservative Fractional Kelly position sizing (default Quarter-Kelly).

    Never assigns positive allocation when edge <= 0 and never forces lots >= 1
    when a single lot exceeds the maximum risk budget.
    """
    if portfolio_capital <= 0.0:
        raise ValueError(f"portfolio_capital must be positive, got {portfolio_capital}")

    if win_probability is not None:
        win_prob = round(max(0.0, min(1.0, win_probability)), 4)
    else:
        # Calibrated conservative mapping when no empirical OOS win rate is supplied.
        raw_p = max(0.0, min(100.0, fit_score)) / 100.0
        win_prob = round(0.30 + (raw_p * 0.40), 4)

    default_b = 0.35 if strategy in {
        StrategyType.CREDIT_SPREAD,
        StrategyType.IRON_CONDOR,
        StrategyType.IRON_BUTTERFLY,
        StrategyType.BROKEN_WING_BUTTERFLY,
        StrategyType.JADE_LIZARD,
        StrategyType.NIFTY_MEAN_REVERSION,
    } else 1.25
    b = payout_ratio if (payout_ratio is not None and payout_ratio > 0.0) else default_b

    full_kelly = (win_prob * b - (1.0 - win_prob)) / b
    frac_kelly = max(0.0, kelly_fraction * full_kelly) if full_kelly > 0.0 else 0.0

    alloc_pct = round(min(max_allocation_pct, frac_kelly * 100.0), 2)
    max_risk = round(portfolio_capital * (alloc_pct / 100.0), 2)

    if alloc_pct <= 0.0 or max_risk <= 0.0:
        suggested_lots = 0
    elif max_loss_per_lot is not None and max_loss_per_lot > 0.0:
        suggested_lots = math.floor(max_risk / max_loss_per_lot)
    else:
        suggested_lots = math.floor(max_risk / max(1.0, portfolio_capital * 0.01))

    return KellySizing(
        win_probability=win_prob,
        payout_ratio=round(b, 4),
        half_kelly_fraction=round(frac_kelly, 4),
        recommended_allocation_pct=alloc_pct,
        suggested_lots=suggested_lots,
        max_risk_amount=max_risk,
    )


class EstimatedTrade(DomainModel):
    """Estimated trade plan derived from spot, volatility, and theoretical BS pricing."""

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
    net_gamma: float = 0.0
    net_theta: float = 0.0
    net_vega: float = 0.0
    net_premium: float = 0.0  # Signed: positive = debit paid, negative = credit received
    probability_of_profit: float = 0.0
    var_95: float = 0.0
    cvar_95: float = 0.0
    has_unlimited_loss: bool = False
    vol_skew_25d: float | None = None
    backtest_sharpe: float | None = None
    risk_free_rate: float = 0.05
    credit_to_width_ratio: float | None = None
    breakeven_win_rate: float | None = None
    actual_wing_width: float | None = None
    payoff_points: tuple[dict[str, float], ...] = ()
    take_profit_rule: str = "50% Max Profit"
    stop_loss_rule: str = "100% Credit Loss (1:1 Risk Limit) or EMA20 Breach"
    target_dte_window: str = "30-60 DTE"
    pricing_source: str = "bs_theoretical"
    skew_source: str | None = None
    lot_size: int | None = None
    max_leg_spread_pct: float | None = None
    min_leg_open_interest: int | None = None
    chain_is_live: bool = False
    spot_divergence_pct: float | None = None
    chain_skipped_reason: str | None = None


CREDIT_SPREAD_TARGET_DELTA = 0.28
IRON_CONDOR_TARGET_DELTA = 0.18


def _find_delta_strike(
    spot_price: float,
    days_to_expiry: int,
    volatility: float,
    risk_free_rate: float,
    is_call: bool,
    target_abs_delta: float,
    increment: float,
    max_steps: int = 50,
    use_itm_probability: bool = False,
) -> float:
    """Find the listed strike (multiple of ``increment``) closest to target delta or ``N(d2)``.

    For high-volatility call credit spreads, targeting ``N(d2)`` (digital ITM probability)
    avoids the ``N(d1) - N(d2)`` skewness gap where credit/width collapses below 0.25.
    """
    atm = _round_to_increment(spot_price, increment)
    best_strike = atm
    best_diff = float("inf")
    for step in range(0, max_steps + 1):
        strike = _round_to_increment(
            atm + step * increment if is_call else atm - step * increment,
            increment,
        )
        if strike <= 0.0:
            break
        if use_itm_probability:
            metric = calculate_itm_probability(
                spot_price,
                strike,
                days_to_expiry,
                volatility,
                is_call=is_call,
                risk_free_rate=risk_free_rate,
            )
        else:
            metric = abs(
                calculate_greeks(
                    spot_price,
                    strike,
                    days_to_expiry,
                    volatility,
                    is_call=is_call,
                    risk_free_rate=risk_free_rate,
                ).delta
            )
        diff = abs(metric - target_abs_delta)
        if diff < best_diff:
            best_diff = diff
            best_strike = strike
        elif step > 1 and metric < target_abs_delta:
            break
    return best_strike


def _calibrate_credit_wing(
    spot_price: float,
    days_to_expiry: int,
    volatility: float,
    risk_free_rate: float,
    increment: float,
    initial_wing: float,
    is_iron_condor: bool,
    *,
    p_short: float | None = None,
    c_short: float | None = None,
    min_credit_to_width: float = 0.25,
) -> float:
    """Narrow the protective wing step-by-step until ``credit/width >= min_credit_to_width``.

    Never moves the short leg closer to spot — only tightens the long wing down
    to ``1 * increment`` so risk decreases while capital efficiency improves.
    """
    wing = max(increment, _round_to_increment(initial_wing, increment))
    while wing >= increment:
        credit = 0.0
        if p_short is not None:
            p_long = max(increment, _round_to_increment(p_short - wing, increment))
            eff_w = p_short - p_long
            if eff_w > 0:
                credit += calculate_option_price(
                    spot_price, p_short, days_to_expiry, volatility, False, risk_free_rate
                ) - calculate_option_price(
                    spot_price, p_long, days_to_expiry, volatility, False, risk_free_rate
                )
        if c_short is not None:
            c_long = _round_to_increment(c_short + wing, increment)
            eff_w = c_long - c_short
            if eff_w > 0:
                credit += calculate_option_price(
                    spot_price, c_short, days_to_expiry, volatility, True, risk_free_rate
                ) - calculate_option_price(
                    spot_price, c_long, days_to_expiry, volatility, True, risk_free_rate
                )
        if wing > 0 and (credit / wing) >= min_credit_to_width:
            return wing
        if not is_iron_condor and wing <= increment:
            break
        if wing <= increment:
            break
        wing = max(increment, _round_to_increment(wing - increment, increment))
    return wing


def _compute_actual_wing_width(strategy: StrategyType, legs: tuple[TradeLeg, ...]) -> float | None:
    """Compute exact max single-side wing width from built option legs."""
    puts = sorted(leg.strike for leg in legs if leg.right == OptionRight.PUT)
    calls = sorted(leg.strike for leg in legs if leg.right == OptionRight.CALL)
    if strategy == StrategyType.IRON_CONDOR and len(puts) == 2 and len(calls) == 2:
        return round(max(puts[1] - puts[0], calls[1] - calls[0]), 2)
    if strategy == StrategyType.IRON_BUTTERFLY and len(puts) == 2 and len(calls) == 2:
        return round(max(puts[1] - puts[0], calls[1] - calls[0]), 2)
    if strategy == StrategyType.CREDIT_SPREAD:
        if len(puts) == 2:
            return round(puts[1] - puts[0], 2)
        if len(calls) == 2:
            return round(calls[1] - calls[0], 2)
    if strategy == StrategyType.JADE_LIZARD and len(calls) == 2:
        return round(calls[1] - calls[0], 2)
    if strategy == StrategyType.BROKEN_WING_BUTTERFLY:
        strikes = sorted(set(puts if len(puts) >= 3 else calls))
        if len(strikes) == 3:
            w1 = strikes[1] - strikes[0]
            w2 = strikes[2] - strikes[1]
            return round(abs(w2 - w1), 2) if w1 != w2 else round(w1, 2)
    if strategy == StrategyType.NIFTY_MEAN_REVERSION and len(puts) == 2:
        return round(puts[1] - puts[0], 2)
    return None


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
    rsi: float | None = None,
    pct_b: float | None = None,
    historical_returns: list[float] | tuple[float, ...] | None = None,
    allow_nifty_weekly: bool = False,
    target_short_delta: float | None = None,
    option_chain: OptionChainSnapshot | None = None,
    max_chain_spot_divergence_pct: float = 2.0,
) -> EstimatedTrade | None:
    """Estimate an option or cash trade using live option-chain quotes when provided, else BS."""
    if recommendation.strategy == StrategyType.NO_TRADE:
        return None

    today = as_of or date.today()
    spot_divergence_pct: float | None = None
    chain_skipped_reason: str | None = None
    active_chain: OptionChainSnapshot | None = option_chain
    if option_chain is not None and spot_price > 0.0 and option_chain.underlying_price > 0.0:
        spot_divergence_pct = round(
            abs(option_chain.underlying_price - spot_price) / spot_price * 100.0, 2
        )
        if spot_divergence_pct > max_chain_spot_divergence_pct:
            active_chain = None
            chain_skipped_reason = (
                f"Option-chain spot ({option_chain.underlying_price:.2f}) diverges "
                f"{spot_divergence_pct:.2f}% from OHLCV spot ({spot_price:.2f}) "
                f"(max {max_chain_spot_divergence_pct:.2f}%); fell back to theoretical BS pricing."
            )

    if active_chain is not None and active_chain.expiration > today:
        expiration = active_chain.expiration
    else:
        expiration = _select_expiration(
            today,
            recommendation.strategy,
            symbol,
            annualized_vix=annualized_vix,
            atr14=atr14,
            spot_price=spot_price,
            trend_score=trend_score,
            allow_nifty_weekly=allow_nifty_weekly,
        )
    days_to_expiry = max(1, (expiration - today).days)
    expected_move = spot_price * (annualized_vix / 100.0) * math.sqrt(days_to_expiry / 365.0)
    increment = _strike_increment(symbol, spot_price)
    atm_strike = _round_to_increment(spot_price, increment)
    width = max(increment, _round_to_increment(expected_move * 0.75, increment))
    rfr = default_risk_free_rate(symbol)
    vol = max(0.05, annualized_vix / 100.0)

    # Standardized 15-20 Delta short leg distance (used by non-delta-targeted strategies)
    short_dist = max(_round_to_increment(expected_move, increment), _round_to_increment(1.5 * atr14, increment)) if (atr14 is not None and atr14 > 0) else _round_to_increment(expected_move, increment)
    short_dist = max(increment, short_dist)

    # ATR-calibrated wing width (capped cleanly so credit/width stays healthy)
    credit_wing_width = max(increment, _round_to_increment(atr14, increment)) if (atr14 is not None and atr14 > 0) else max(increment, _round_to_increment(expected_move * 0.35, increment))
    # For coarse-increment instruments, clamp default credit wing to <= 2x increment unless ATR asks for 1x
    if atr14 is None or atr14 <= 0:
        credit_wing_width = min(credit_wing_width, max(increment, 2.0 * increment))

    legs: tuple[TradeLeg, ...]
    exit_strategy: tuple[str, ...]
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
        ic_delta = target_short_delta if target_short_delta is not None else IRON_CONDOR_TARGET_DELTA
        p_short = _find_delta_strike(spot_price, days_to_expiry, vol, rfr, False, ic_delta, increment)
        c_short = _find_delta_strike(spot_price, days_to_expiry, vol, rfr, True, ic_delta, increment)
        # Guarantee strictly OTM short strikes and minimum ATR separation when provided
        if p_short >= atm_strike:
            p_short = max(increment, atm_strike - increment)
        if c_short <= atm_strike:
            c_short = atm_strike + increment
        ic_wing = _calibrate_credit_wing(
            spot_price,
            days_to_expiry,
            vol,
            rfr,
            increment,
            max(increment, credit_wing_width),
            is_iron_condor=True,
            p_short=p_short,
            c_short=c_short,
        )
        p_long = max(increment, _round_to_increment(p_short - ic_wing, increment))
        c_long = _round_to_increment(c_short + ic_wing, increment)
        if p_long >= p_short:
            p_long = max(increment, p_short - increment)
        if c_long <= c_short:
            c_long = c_short + increment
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
        cs_delta = target_short_delta if target_short_delta is not None else CREDIT_SPREAD_TARGET_DELTA
        is_bearish = (
            ("bearish" in recommendation.rationale.lower() and "bullish" not in recommendation.rationale.lower())
            or (trend_score is not None and trend_score < 5.0 and "bullish" not in recommendation.rationale.lower())
            or (ema20 is not None and ema50 is not None and ema20 < ema50 and "bullish" not in recommendation.rationale.lower())
        )
        if is_bearish:
            # High-vol call spreads target N(d2) ITM probability so c/w tracks target credit properly
            c_short = _find_delta_strike(
                spot_price,
                days_to_expiry,
                vol,
                rfr,
                True,
                cs_delta,
                increment,
                use_itm_probability=(vol >= 0.30),
            )
            if c_short <= atm_strike:
                c_short = atm_strike + increment
            cs_wing = _calibrate_credit_wing(
                spot_price,
                days_to_expiry,
                vol,
                rfr,
                increment,
                max(increment, credit_wing_width),
                is_iron_condor=False,
                c_short=c_short,
            )
            c_long = _round_to_increment(c_short + cs_wing, increment)
            if c_long <= c_short:
                c_long = c_short + increment
            legs = (
                TradeLeg(action="sell", right=OptionRight.CALL, strike=c_short),
                TradeLeg(action="buy", right=OptionRight.CALL, strike=c_long),
            )
        else:
            p_short = _find_delta_strike(spot_price, days_to_expiry, vol, rfr, False, cs_delta, increment)
            if p_short >= atm_strike:
                p_short = max(increment, atm_strike - increment)
            cs_wing = _calibrate_credit_wing(
                spot_price,
                days_to_expiry,
                vol,
                rfr,
                increment,
                max(increment, credit_wing_width),
                is_iron_condor=False,
                p_short=p_short,
            )
            p_long = max(increment, _round_to_increment(p_short - cs_wing, increment))
            if p_long >= p_short:
                p_long = max(increment, p_short - increment)
            legs = (
                TradeLeg(action="sell", right=OptionRight.PUT, strike=p_short),
                TradeLeg(action="buy", right=OptionRight.PUT, strike=p_long),
            )
        exit_strategy = (
            "Manage winner at 50% max profit target.",
            "Close or roll position at 21 days to expiry to eliminate tail risk and gamma squeezes.",
            "Exit if underlying price breaches short strike.",
        )
    is_bearish_trade = (
        recommendation.strategy in (StrategyType.PUT_DEBIT_SPREAD, StrategyType.NAKED_CALL, StrategyType.CASH_SWING_SHORT)
        or ("bearish" in recommendation.rationale.lower() and "bullish" not in recommendation.rationale.lower())
        or (trend_score is not None and trend_score < 5.0 and recommendation.strategy in (StrategyType.CREDIT_SPREAD, StrategyType.BROKEN_WING_BUTTERFLY))
    )

    # Calculate Greeks & net premium: prefer live option-chain mids/IVs when ALL option legs match
    # Convention: positive net_premium = debit paid, negative net_premium = credit received
    vol = max(0.05, annualized_vix / 100.0)
    is_cash_equity = recommendation.strategy in (StrategyType.CASH_SWING_LONG, StrategyType.CASH_SWING_SHORT)
    is_future_hybrid = recommendation.strategy in (StrategyType.COVERED_FUTURE, StrategyType.PROTECTED_FUTURE)

    matched_quotes: list[OptionQuote | None] = []
    if active_chain is not None and not is_cash_equity:
        for idx, leg in enumerate(legs):
            if is_future_hybrid and idx == 0:
                matched_quotes.append(None)
            else:
                matched_quotes.append(active_chain.find_quote(leg.right.value, leg.strike, tol=1e-3))

    option_indices = [i for i in range(len(legs)) if not is_cash_equity and not (is_future_hybrid and i == 0)]
    use_chain_pricing = bool(
        active_chain is not None
        and option_indices
        and len(matched_quotes) == len(legs)
        and all(
            (q := matched_quotes[i]) is not None and q.mid is not None and q.mid > 0.0
            for i in option_indices
        )
    )

    greeks_list: list[OptionGreeks] = []
    leg_ivs: list[float | None] = []
    net_premium = 0.0
    spread_pcts: list[float] = []
    ois: list[int] = []
    for idx, leg in enumerate(legs):
        sign = 1.0 if leg.action.lower() in ("buy", "long") else -1.0
        if is_cash_equity or (is_future_hybrid and idx == 0):
            # Linear equity / futures leg: exact delta = +/-1.0, zero gamma/theta/vega
            greeks_list.append(OptionGreeks(delta=sign, gamma=0.0, theta=0.0, vega=0.0, rho=0.0))
            leg_ivs.append(None)
        else:
            is_call = leg.right == OptionRight.CALL
            mq = matched_quotes[idx] if use_chain_pricing else None
            leg_vol = (mq.iv / 100.0) if (mq is not None and mq.iv is not None and mq.iv > 0.0) else vol
            leg_ivs.append(mq.iv if (mq is not None and mq.iv is not None and mq.iv > 0.0) else None)
            if mq is not None and mq.mid is not None:
                px = mq.mid
                if mq.spread_pct is not None:
                    spread_pcts.append(mq.spread_pct)
                if mq.oi is not None:
                    ois.append(mq.oi)
            else:
                px = calculate_option_price(
                    spot_price, leg.strike, days_to_expiry, leg_vol, is_call=is_call, risk_free_rate=rfr
                )
            g = calculate_greeks(
                spot_price, leg.strike, days_to_expiry, leg_vol, is_call=is_call, risk_free_rate=rfr
            )
            greeks_list.append(g)
            net_premium += sign * px

    pricing_source = "option_chain" if use_chain_pricing else "bs_theoretical"
    lot_size = active_chain.lot_size if (active_chain is not None and use_chain_pricing) else None
    max_leg_spread_pct = max(spread_pcts) if spread_pcts else None
    min_leg_open_interest = min(ois) if ois else None
    chain_is_live = bool(active_chain is not None and use_chain_pricing and active_chain.is_live)

    net_premium = round(net_premium, 2)
    legs_with_greeks = tuple(
        TradeLeg(
            action=leg.action,
            right=leg.right,
            strike=leg.strike,
            delta=(greeks_list[i].delta if not is_cash_equity else greeks_list[i].delta),
        )
        for i, leg in enumerate(legs)
    )

    def _leg_sign(idx: int, leg: TradeLeg) -> float:
        if is_cash_equity or (is_future_hybrid and idx == 0):
            return 1.0  # sign already embedded in linear leg delta
        return 1.0 if leg.action.lower() in ("buy", "long") else -1.0

    net_delta = round(sum(greeks_list[i].delta * _leg_sign(i, leg) for i, leg in enumerate(legs)), 3)
    net_gamma = round(sum(greeks_list[i].gamma * _leg_sign(i, leg) for i, leg in enumerate(legs)), 5)
    net_theta = round(sum(greeks_list[i].theta * _leg_sign(i, leg) for i, leg in enumerate(legs)), 3)
    net_vega = round(sum(greeks_list[i].vega * _leg_sign(i, leg) for i, leg in enumerate(legs)), 3)

    # Calculate Capital at Risk, Credit/Width, Breakeven Win Rate, ROC %, and Stop/Target Levels
    payout_ratio: float | None = None
    credit_to_width_ratio: float | None = None
    breakeven_win_rate: float | None = None
    actual_wing_width = _compute_actual_wing_width(recommendation.strategy, legs_with_greeks)
    if recommendation.strategy in (StrategyType.CALL_DEBIT_SPREAD, StrategyType.PUT_DEBIT_SPREAD):
        debit = max(0.01, net_premium)
        margin_req = round(debit, 2)
        max_gain = max(0.0, width - debit)
        roc_pct = round((max_gain / debit) * 100.0, 1)
        payout_ratio = round(max_gain / debit, 3) if max_gain > 0 else 0.01
        actual_wing_width = round(width, 2)
        breakeven_win_rate = round((debit / width) * 100.0, 1) if width > 0 else None
        if recommendation.strategy == StrategyType.CALL_DEBIT_SPREAD:
            stop_loss = round(spot_price * 0.98, 2)
            take_profit = round(atm_strike + width, 2)
        else:
            stop_loss = round(spot_price * 1.02, 2)
            take_profit = round(atm_strike - width, 2)
    elif recommendation.strategy in (StrategyType.CASH_SWING_LONG, StrategyType.CASH_SWING_SHORT):
        _atr = atr14 if atr14 and atr14 > 0 else spot_price * 0.015
        _ema_low = min(ema20 or spot_price * 0.98, ema50 or spot_price * 0.95)
        _ema_high = max(ema20 or spot_price * 0.98, ema50 or spot_price * 0.95)
        if recommendation.strategy == StrategyType.CASH_SWING_LONG:
            stop_loss = round(max(spot_price - 1.5 * _atr, _ema_low * 0.995), 2)
            take_profit = round(spot_price + 3.0 * _atr, 2)
        else:
            stop_loss = round(min(spot_price + 1.5 * _atr, _ema_high * 1.005), 2)
            take_profit = round(spot_price - 3.0 * _atr, 2)
        risk = max(0.01, abs(spot_price - stop_loss))
        reward = abs(take_profit - spot_price)
        margin_req = round(risk, 2)
        roc_pct = round((reward / spot_price) * 100.0, 1)
        payout_ratio = round(reward / risk, 3)
        breakeven_win_rate = round((risk / (risk + reward)) * 100.0, 1) if (risk + reward) > 0 else None
    else:
        spread_width = actual_wing_width if (actual_wing_width is not None and actual_wing_width > 0) else credit_wing_width
        est_credit = max(0.0, -net_premium)
        if actual_wing_width is not None and actual_wing_width > 0 and est_credit > 0:
            credit_to_width_ratio = round(est_credit / actual_wing_width, 4)
            breakeven_win_rate = round(max(0.0, (1.0 - credit_to_width_ratio) * 100.0), 1)
        if est_credit > 0 and spread_width > est_credit:
            margin_req = round(spread_width - est_credit, 2)
            roc_pct = round((est_credit / margin_req) * 100.0, 1)
            payout_ratio = round(est_credit / margin_req, 3)
        else:
            margin_req = round(max(spread_width, width), 2)
            roc_pct = round((est_credit / max(0.01, margin_req)) * 100.0, 1) if est_credit > 0 else 0.0
            payout_ratio = round(est_credit / max(0.01, margin_req), 3) if est_credit > 0 else None
        if is_bearish_trade:
            stop_loss = round(spot_price * 1.03, 2)
            take_profit = round(spot_price * 0.97, 2)
        else:
            stop_loss = round(spot_price * 0.97, 2)
            take_profit = round(spot_price * 1.03, 2)

    fit_score = recommendation.fit_scores.get(recommendation.strategy.value, 50.0)
    lot_multiplier = lot_size if (lot_size is not None and lot_size > 0) else 1
    kelly = calculate_kelly_sizing(
        fit_score,
        recommendation.strategy,
        payout_ratio=payout_ratio,
        max_loss_per_lot=(margin_req * lot_multiplier) if margin_req > 0 else None,
    )

    # Feature 1: PnL Payoff Diagram (real signed net_premium)
    payoff_diag = calculate_payoff_diagram(spot_price, legs_with_greeks, net_premium=net_premium)
    payoff_pts = tuple({"price": pt.price, "pnl": pt.pnl} for pt in payoff_diag.points)

    # Feature 2: Monte Carlo 10k Simulation (uses live leg IVs when option chain matched)
    sim_res = run_monte_carlo_simulation(
        spot_price,
        annualized_vix,
        days_to_expiry,
        legs_with_greeks,
        risk_free_rate=rfr,
        net_premium=net_premium,
        leg_ivs=leg_ivs if use_chain_pricing else None,
        volatility_source=vix_source,
    )

    # Feature 3: Volatility Skew (prefer real 25-delta IV skew from option chain)
    vol_skew_25d: float | None = None
    skew_source: str | None = None
    if active_chain is not None:
        chain_skew = calculate_option_chain_skew(active_chain, risk_free_rate=rfr, as_of=today)
        if chain_skew.valid and chain_skew.skew_25_delta is not None:
            vol_skew_25d = chain_skew.skew_25_delta
            skew_source = chain_skew.source
    elif option_chain is None and (rsi is not None or pct_b is not None):
        skew_res = calculate_volatility_skew(spot_price, annualized_vix, rsi=rsi, pct_b=pct_b)
        vol_skew_25d = skew_res.skew_25_delta
        skew_source = skew_res.source

    # Feature 4: Backtest Sharpe ONLY when actual historical returns are supplied (never fake)
    bt_sharpe: float | None = None
    if historical_returns:
        bt_sharpe = run_walk_forward_backtest(historical_returns, risk_free_rate=rfr).sharpe_ratio

    disclaimer = (
        (
            f"Priced from option-chain mid quotes ({active_chain.source if active_chain else 'option_chain'}); "
            "slippage, brokerage commissions, taxes, and assignment fees are not included."
        )
        if use_chain_pricing
        else (
            "Estimated using Black-Scholes theoretical pricing from spot and annualized VIX only; "
            "live bid/ask, option-chain IV skew, liquidity, taxes, and slippage are not included."
        )
    )

    return EstimatedTrade(
        strategy=recommendation.strategy,
        expiration=expiration,
        spot_price=spot_price,
        annualized_vix=annualized_vix,
        vix_source=vix_source,
        expected_move=round(expected_move, 2),
        legs=legs_with_greeks,
        exit_strategy=exit_strategy,
        disclaimer=disclaimer,
        kelly_sizing=kelly,
        roc_percentage=roc_pct,
        margin_required=margin_req,
        stop_loss_price=stop_loss,
        take_profit_price=take_profit,
        net_delta=net_delta,
        net_gamma=net_gamma,
        net_theta=net_theta,
        net_vega=net_vega,
        net_premium=net_premium,
        probability_of_profit=sim_res.probability_of_profit,
        var_95=sim_res.var_95,
        cvar_95=sim_res.cvar_95,
        has_unlimited_loss=payoff_diag.has_unlimited_loss,
        vol_skew_25d=vol_skew_25d,
        backtest_sharpe=bt_sharpe,
        risk_free_rate=rfr,
        credit_to_width_ratio=credit_to_width_ratio,
        breakeven_win_rate=breakeven_win_rate,
        actual_wing_width=actual_wing_width,
        payoff_points=payoff_pts,
        pricing_source=pricing_source,
        skew_source=skew_source,
        lot_size=lot_size,
        max_leg_spread_pct=max_leg_spread_pct,
        min_leg_open_interest=min_leg_open_interest,
        chain_is_live=chain_is_live,
        spot_divergence_pct=spot_divergence_pct,
        chain_skipped_reason=chain_skipped_reason,
        take_profit_rule=(
            "25% Max Profit (Iron Fly Target)"
            if recommendation.strategy == StrategyType.IRON_BUTTERFLY
            else "50% Max Profit"
        ),
        stop_loss_rule=(
            "50% of Debit Paid or Underlying Close Beyond EMA50"
            if recommendation.strategy in (StrategyType.CALL_DEBIT_SPREAD, StrategyType.PUT_DEBIT_SPREAD)
            else "100% Credit Loss (1:1 Risk Limit) or EMA20 Breach"
        ),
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
    allow_nifty_weekly: bool = False,
) -> date:
    cfg = STRATEGY_DTE_CONFIGS.get(strategy, {"target": 37, "min": 30, "max": 60})
    target_dte = int(str(cfg["target"]))
    min_dte = int(str(cfg["min"]))
    max_dte = int(str(cfg["max"]))

    sym_upper = symbol.upper()
    is_nifty = sym_upper in {"^NSEI", "NIFTY", "NIFTY 50", "NIFTY50"}

    # Weekly NIFTY DTE override is opt-in (default False) so entries honor the 30-60 DTE
    # policy and do not violate the 21 DTE exit gate immediately upon entry.
    if is_nifty and allow_nifty_weekly:
        if annualized_vix > 18.0 or (atr14 is not None and spot_price > 0 and (atr14 / spot_price) > 0.015):
            target_dte, min_dte, max_dte = 14, 7, 24
        elif annualized_vix < 13.0:
            target_dte, min_dte, max_dte = 35, 21, 45
        else:
            target_dte, min_dte, max_dte = 21, 10, 35

    is_bse = symbol.endswith(".BO") or sym_upper.startswith("^BSE")
    is_nse = symbol.endswith(".NS") or sym_upper.startswith("^NSE") or "NIFTY" in sym_upper
    is_us = not is_bse and not is_nse

    if is_us:
        # U.S. Equity & ETF Options: 3rd Friday of every month
        expirations = [_third_friday(today.year + y, month) for y in range(3) for month in range(1, 13)]
    elif is_bse:
        # India (BSE): Last Thursday of every month
        expirations = [_last_thursday(today.year + y, month) for y in range(3) for month in range(1, 13)]
    else:
        # India (NSE): Last Tuesday of every month (effective Sep 1, 2025 per NSE/FAOP/68747)
        if is_nifty and allow_nifty_weekly:
            expirations = [
                today + timedelta(days=offset)
                for offset in range(1, 121)
                if (today + timedelta(days=offset)).weekday() == 1
            ]
        else:
            expirations = [_last_tuesday(today.year + y, month) for y in range(3) for month in range(1, 13)]

    eligible = [
        expiration
        for expiration in expirations
        if min_dte <= (expiration - today).days <= max_dte
    ]
    if eligible:
        return min(eligible, key=lambda expiration: abs((expiration - today).days - target_dte))
    target = today + timedelta(days=target_dte)
    for exp in sorted(expirations):
        if exp >= target:
            return exp
    future = [exp for exp in sorted(expirations) if exp > today]
    if future:
        return future[-1]
    raise ValueError(f"No future option expiration found for {symbol!r} after {today.isoformat()}.")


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
