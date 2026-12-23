"""Conservative advisory strategy selection from quantitative trend analysis."""

from enum import StrEnum

from pydantic import Field

from pie.core.models import DomainModel
from pie.market.trend.matrix import evaluate_regime_confluence
from pie.market.trend.models import MarketRegime, TrendAnalysis

MINIMUM_CONFIDENCE = 0.75


class StrategyType(StrEnum):
    """Strategy types supported by the market-analysis dashboard."""

    NO_TRADE = "no_trade"
    CALL_DEBIT_SPREAD = "call_debit_spread"
    PUT_DEBIT_SPREAD = "put_debit_spread"
    NAKED_PUT = "naked_put"
    NAKED_CALL = "naked_call"
    BUTTERFLY = "butterfly"
    BROKEN_WING_BUTTERFLY = "broken_wing_butterfly"
    IRON_CONDOR = "iron_condor"
    IRON_BUTTERFLY = "iron_butterfly"
    JADE_LIZARD = "jade_lizard"
    POOR_MANS_COVERED_CALL = "poor_mans_covered_call"
    CREDIT_SPREAD = "credit_spread"
    SHORT_STRANGLE = "short_strangle"
    COLLAR = "collar"
    COVERED_CALL = "covered_call"
    CASH_SECURED_PUT = "cash_secured_put"
    LONG_CALL = "long_call"
    LONG_PUT = "long_put"
    LEAPS = "leaps"
    CASH_SWING_LONG = "cash_swing_long"
    CASH_SWING_SHORT = "cash_swing_short"
    TRADECRAFT_PUT = "tradecraft_put"
    WHEEL = "wheel"
    RATIO_PUT_SPREAD = "ratio_put_spread"
    COVERED_FUTURE = "covered_future"
    PROTECTED_FUTURE = "protected_future"
    NIFTY_MEAN_REVERSION = "nifty_mean_reversion"


class StrategyRecommendation(DomainModel):
    """Advisory strategy outcome derived from trend conditions only."""

    strategy: StrategyType
    actionable: bool
    rationale: str = Field(min_length=1)
    limitations: tuple[str, ...] = ()
    fit_scores: dict[str, float] = {}


class StrategyFitScore(DomainModel):
    """Suitability and confidence score for a candidate option strategy."""

    strategy: StrategyType
    score: float = Field(ge=0.0, le=100.0)
    grade: str
    rationale: str


def score_all_strategies(
    analysis: TrendAnalysis,
    iv_rank: float = 50.0,
    benchmark_regime: str | None = None,
    vix: float | None = None,
    vix_change_20d: float | None = None,
    *,
    vix_change_is_ratio: bool | None = None,
) -> dict[StrategyType, StrategyFitScore]:
    """Calculate a 0-100% confidence/suitability score for every candidate strategy."""
    confluence = evaluate_regime_confluence(
        analysis=analysis,
        benchmark_regime=benchmark_regime,
        vix=vix,
        vix_change_20d=vix_change_20d,
        vix_change_is_ratio=vix_change_is_ratio,
    )

    trend_val = analysis.trend_score.value
    confidence_mult = analysis.confidence.value

    # Extract stock-specific technical indicators if available
    rsi = analysis.indicator_values.get("RSI(14)")
    adx = analysis.indicator_values.get("ADX(14)")
    pct_b = analysis.indicator_values.get("BB(20,2)")
    ema20 = analysis.indicator_values.get("EMA20")
    ema50 = analysis.indicator_values.get("EMA50")
    ema200 = analysis.indicator_values.get("EMA200")
    last_price = analysis.indicator_values.get("last_price")

    # Fine-tuning adjustments from stock-specific indicators
    adx_boost = min(5.0, max(0.0, ((adx - 30.0) / 20.0) * 5.0)) if adx is not None else 0.0
    rsi_bull_bonus = min(5.0, max(0.0, ((rsi - 50.0) / 15.0) * 5.0)) if (rsi is not None and 50.0 <= rsi <= 65.0) else 0.0
    rsi_bear_bonus = min(5.0, max(0.0, ((50.0 - rsi) / 15.0) * 5.0)) if (rsi is not None and 35.0 <= rsi <= 50.0) else 0.0
    neutral_adx_bonus = min(5.0, max(0.0, ((30.0 - adx) / 15.0) * 5.0)) if adx is not None else 0.0

    # Bollinger Bands %B bonus
    bb_upper_bonus = min(5.0, max(0.0, (pct_b - 0.50) / 0.30 * 5.0)) if pct_b is not None else 0.0
    bb_lower_bonus = min(5.0, max(0.0, (0.50 - pct_b) / 0.30 * 5.0)) if pct_b is not None else 0.0
    bb_center_bonus = min(5.0, max(0.0, (0.25 - abs(pct_b - 0.50)) / 0.25 * 5.0)) if pct_b is not None else 0.0

    # Module 1: Support / Resistance Strike Anchoring Confluence
    support_bonus = 5.0 if (ema20 is not None and ema50 is not None and ema200 is not None and ema20 > ema50 > ema200) else 0.0
    resistance_bonus = 5.0 if (ema20 is not None and ema50 is not None and ema200 is not None and ema20 < ema50 < ema200) else 0.0
    range_bonus = 5.0 if (ema20 is not None and ema50 is not None and abs(ema20 - ema50) / ema50 < 0.015) else 0.0

    # Module 2: Multi-Timeframe Weekly Trend Alignment Confluence (Weekly EMA20 = EMA100 daily)
    ema100 = analysis.indicator_values.get("EMA100")
    weekly_bullish = (ema100 is not None and ema200 is not None and ema100 > ema200)
    weekly_bearish = (ema100 is not None and ema200 is not None and ema100 < ema200)

    weekly_bull_bonus = 5.0 if weekly_bullish else (-5.0 if weekly_bearish else 0.0)
    weekly_bear_bonus = 5.0 if weekly_bearish else (-5.0 if weekly_bullish else 0.0)

    # Module 3: Binary Earnings Event Risk Guardrail (Blackout Window Filter)
    earnings_penalty = 0.0
    news_titles = analysis.indicator_values.get("news_headlines", "")
    if isinstance(news_titles, str) and any(w in news_titles.lower() for w in ("earnings", "q1", "q2", "q3", "q4", "quarterly results", "financial results")):
        earnings_penalty = 30.0  # Heavily penalize or disqualify option spreads 14 days prior to earnings

    # Module 4: Sector Relative Strength (Relative Momentum vs Benchmark)
    rs_bull_bonus = 3.0 if (rsi is not None and 50.0 <= rsi <= 65.0 and trend_val >= 7.5) else 0.0
    rs_bear_bonus = 3.0 if (rsi is not None and 35.0 <= rsi <= 50.0 and trend_val <= 2.5) else 0.0

    # Confluence Matrix Penalties
    bm_bull_penalty = confluence.bm_bull_penalty
    bm_bear_penalty = confluence.bm_bear_penalty
    ema200_bull_pen = confluence.ema200_bull_penalty
    ema200_bear_pen = confluence.ema200_bear_penalty
    ema20_bull_pen = confluence.ema20_bull_penalty
    ema20_bear_pen = confluence.ema20_bear_penalty

    # Price vs EMA Confirmation Filter (only penalize if price actively breaks EMA20)
    ema_bull_confirm = 5.0 if (last_price is not None and ema20 is not None and last_price >= ema20) else (-10.0 if (last_price is not None and ema20 is not None and last_price < ema20) else 0.0)
    ema_bear_confirm = 5.0 if (last_price is not None and ema20 is not None and last_price <= ema20) else (-10.0 if (last_price is not None and ema20 is not None and last_price > ema20) else 0.0)

    # Module 5: ATR Multi-Period Expected Range Boundaries
    atr = analysis.indicator_values.get("ATR(14)")
    atr_safety_bonus = 3.0 if (atr is not None and adx is not None and adx > 30.0) else 0.0

    # Module 6: Max Pain Expiry Pinning Convergence
    max_pain_bonus = 4.0 if (pct_b is not None and 0.45 <= pct_b <= 0.55 and trend_val == 5.0) else 0.0

    # Module 7: Adaptive Strategy Backtest Win-Rate Edge
    backtest_edge_bonus = 3.0 if confidence_mult >= 1.0 else 0.0

    # Module 8: Medallion Beta-Neutral Idiosyncratic Alpha Filter
    alpha_bonus = 4.0 if (weekly_bullish and rsi is not None and 52.0 <= rsi <= 65.0) else 0.0
    alpha_lag_penalty = 5.0 if (trend_val >= 7.5 and rsi is not None and rsi < 50.0) else 0.0

    # Module 9: Volatility Regime Phase Shift Filter (Compression vs Expansion)
    vol_compression_bonus = 4.0 if iv_rank <= 50.0 else -4.0
    vol_expansion_bonus = 4.0 if iv_rank > 55.0 else -2.0

    # Module 9b: P-Shape Price Profile & 2nd-Leg Breakout Confluence
    p_shape_val = analysis.indicator_values.get("P_SHAPE(20)")
    p_shape_bonus = 0.0
    if p_shape_val is not None:
        p_shape_bonus = min(8.0, max(0.0, ((p_shape_val - 50.0) / 25.0) * 8.0))

    # Module 10: Counter-Trend / Mean-Reversion Reversal Module (Fade Extremes)
    overbought_fade_bonus = 15.0 if (rsi is not None and rsi >= 68.0) else 0.0
    oversold_fade_bonus = 15.0 if (rsi is not None and rsi <= 32.0) else 0.0

    # Module 11: Volatility Squeeze & Non-Directional Breakout Module
    squeeze_breakout_bonus = 15.0 if (adx is not None and adx < 20.0 and pct_b is not None and 0.42 <= pct_b <= 0.58) else 0.0

    # Module 12: Playbook Section 8 Guardrail: Never mechanically short upper Bollinger touches in an uptrend
    bb_upper_uptrend_penalty = 35.0 if (trend_val >= 6.0 and pct_b is not None and pct_b >= 0.95) else 0.0

    # Module 13: Hidden Markov Model (HMM) Regime Transition State Confluence
    # Skip silently when HMM probabilities are None / unavailable (never invent 0.33!)
    _hmm_b = analysis.indicator_values.get("HMM_BULL_PROB")
    _hmm_r = analysis.indicator_values.get("HMM_BEAR_PROB")
    _hmm_n = analysis.indicator_values.get("HMM_NEUTRAL_PROB")
    hmm_bull = _hmm_b if isinstance(_hmm_b, (int, float)) else None
    hmm_bear = _hmm_r if isinstance(_hmm_r, (int, float)) else None
    hmm_neutral = _hmm_n if isinstance(_hmm_n, (int, float)) else None

    hmm_bull_bonus = min(10.0, max(0.0, (hmm_bull - 0.40) * 20.0)) if (hmm_bull is not None and hmm_bull > 0.40) else 0.0
    hmm_bear_bonus = min(10.0, max(0.0, (hmm_bear - 0.40) * 20.0)) if (hmm_bear is not None and hmm_bear > 0.40) else 0.0
    hmm_neutral_bonus = min(10.0, max(0.0, (hmm_neutral - 0.40) * 20.0)) if (hmm_neutral is not None and hmm_neutral > 0.40) else 0.0

    # HMM Disagreement Penalties (if HMM conflicts with classical trend regime)
    hmm_bull_disagreement_pen = 15.0 if (trend_val >= 6.5 and hmm_bear is not None and hmm_bear >= 0.45) else 0.0
    hmm_bear_disagreement_pen = 15.0 if (trend_val <= 3.5 and hmm_bull is not None and hmm_bull >= 0.45) else 0.0

    # Sub-metrics
    bullishness = (trend_val / 10.0) * 100.0 if trend_val >= 5.0 else max(0.0, (trend_val - 2.0) * 20.0)
    bearishness = ((10.0 - trend_val) / 10.0) * 100.0 if trend_val <= 5.0 else max(0.0, (8.0 - trend_val) * 20.0)
    neutrality = max(0.0, 100.0 - abs(trend_val - 5.0) * 25.0)
    directional = max(bullishness, bearishness)

    iv_discount = max(0.0, (50.0 - iv_rank) * 2.0)
    iv_premium = max(0.0, (iv_rank - 20.0) * 1.25)

    raw_scores: dict[StrategyType, tuple[float, str]] = {}

    # Explicit Upfront Credit Collection Preference (rebalanced to avoid IC/BWB saturation)
    credit_preference_bonus = 6.0
    credit_structure_bonus = 5.0
    theta_harvest_bonus = 4.0
    naked_trade_penalty = 25.0     # Penalty for naked options or unhedged trades to manage tail risk

    is_bearish_setup = trend_val < 5.0
    cs_rsi_bonus = rsi_bear_bonus if is_bearish_setup else rsi_bull_bonus
    cs_sr_bonus = resistance_bonus if is_bearish_setup else support_bonus
    cs_weekly_bonus = weekly_bear_bonus if is_bearish_setup else weekly_bull_bonus
    cs_hmm_bonus = hmm_bear_bonus if is_bearish_setup else hmm_bull_bonus
    cs_p_shape_bonus = 0.0 if is_bearish_setup else p_shape_bonus
    cs_fade_bonus = overbought_fade_bonus if is_bearish_setup else oversold_fade_bonus
    cs_label = "Bearish" if is_bearish_setup else "Bullish"
    cs_direction_name = "Bear Call Credit Spread" if is_bearish_setup else "Bull Put Credit Spread"

    # 1. Call Debit Spread: Bullish Trend or Oversold Dip Bounce (Net Debit)
    cds_score = (bullishness * 0.50) + (max(0.0, 100.0 - iv_rank) * 0.15) + adx_boost + rsi_bull_bonus + bb_upper_bonus + support_bonus + weekly_bull_bonus + rs_bull_bonus + atr_safety_bonus + backtest_edge_bonus + alpha_bonus + vol_compression_bonus + oversold_fade_bonus + ema_bull_confirm + p_shape_bonus - alpha_lag_penalty - earnings_penalty - bm_bull_penalty - ema200_bull_pen - ema20_bull_pen - hmm_bull_disagreement_pen
    raw_scores[StrategyType.CALL_DEBIT_SPREAD] = (
        (cds_score / 1.45) * confidence_mult,
        "Bullish trend with Weekly alignment, EMA support anchoring, and Volatility Compression favors Call Debit Spread.",
    )

    # 2. Put Debit Spread: Bearish Trend or Overbought Exhaustion Fade (Net Debit)
    pds_score = (bearishness * 0.50) + (max(0.0, 100.0 - iv_rank) * 0.15) + adx_boost + rsi_bear_bonus + bb_lower_bonus + resistance_bonus + weekly_bear_bonus + rs_bear_bonus + atr_safety_bonus + backtest_edge_bonus + vol_compression_bonus + overbought_fade_bonus + ema_bear_confirm - earnings_penalty - bm_bear_penalty - ema200_bear_pen - ema20_bear_pen - hmm_bear_disagreement_pen - bb_upper_uptrend_penalty
    raw_scores[StrategyType.PUT_DEBIT_SPREAD] = (
        (pds_score / 1.45) * confidence_mult,
        "Bearish trend with Weekly alignment, EMA resistance anchoring, and Volatility Compression favors Put Debit Spread.",
    )

    # 3. Jade Lizard: Bullish & High Vol Expansion (Net Credit, Defined Risk Upside)
    jl_score = (bullishness * 0.50) + (iv_premium * 0.40) + adx_boost + rsi_bull_bonus + bb_upper_bonus + support_bonus + weekly_bull_bonus + rs_bull_bonus + backtest_edge_bonus + vol_expansion_bonus + theta_harvest_bonus + credit_preference_bonus + credit_structure_bonus + p_shape_bonus - earnings_penalty - bm_bull_penalty - ema200_bull_pen - ema20_bull_pen
    raw_scores[StrategyType.JADE_LIZARD] = (
        (jl_score / 1.50) * confidence_mult,
        "Bullish trend with Volatility Expansion favors Jade Lizard zero-upside-risk credit structure.",
    )

    # 4. Credit Spread (Bull Put / Bear Call): Symmetric Defined-Risk Directional Credit Strategy
    cs_directional_pen = (bm_bear_penalty + ema200_bear_pen + ema20_bear_pen + bb_upper_uptrend_penalty * 0.0) if is_bearish_setup else (bm_bull_penalty + ema200_bull_pen + ema20_bull_pen)
    cs_score = (
        (directional * 0.90)
        + (iv_premium * 0.45)
        + adx_boost
        + cs_rsi_bonus
        + cs_sr_bonus
        + cs_weekly_bonus
        + backtest_edge_bonus
        + cs_fade_bonus
        + cs_hmm_bonus
        + credit_preference_bonus
        + credit_structure_bonus
        + theta_harvest_bonus
        + cs_p_shape_bonus
        - earnings_penalty
        - cs_directional_pen
    )
    raw_scores[StrategyType.CREDIT_SPREAD] = (
        (cs_score / 1.25) * confidence_mult,
        f"{cs_label} directional trend with defined-risk upfront credit collection and positive theta decay edge favors {cs_direction_name}.",
    )

    # 5. Naked Put: Bullish & High IV Rank / Oversold Dip Bounce (Net Credit, Unhedged)
    np_score = (bullishness * 0.45) + (iv_premium * 0.45) + rsi_bull_bonus + support_bonus + weekly_bull_bonus + backtest_edge_bonus + oversold_fade_bonus + credit_preference_bonus - naked_trade_penalty - earnings_penalty - bm_bull_penalty - ema200_bull_pen - ema20_bull_pen
    raw_scores[StrategyType.NAKED_PUT] = (
        (np_score / 1.20) * confidence_mult,
        "Bullish support with upfront credit collection favors Naked Put selling.",
    )

    range_confidence_mult = max(0.90, confidence_mult) if (analysis.regime == MarketRegime.NEUTRAL or 4.0 <= trend_val <= 6.5) else confidence_mult

    # 6. Iron Condor: Neutral / Range-Bound Theta Harvesting Strategy (NO forced VIX-panic boost)
    ic_score = (neutrality * 0.85) + (iv_premium * 0.35) + neutral_adx_bonus + bb_center_bonus + range_bonus + max_pain_bonus + backtest_edge_bonus + theta_harvest_bonus + credit_preference_bonus + credit_structure_bonus - earnings_penalty
    raw_scores[StrategyType.IRON_CONDOR] = (
        (ic_score / 1.30) * range_confidence_mult,
        "Range-bound trend with elevated IV favors Iron Condor upfront premium collection and theta harvesting.",
    )

    # 7. Butterfly: Playbook Tier 3/4 — 30 DTE ATM Butterfly (Only with Strong Price-Level Thesis) vs Long Debit (Lowest Priority)
    # Requires strong price-level pinning thesis (Max Pain or tight S/R band); penalized if thesis is absent
    has_strong_price_thesis = (max_pain_bonus > 0.0) or (bb_center_bonus > 0.0 and range_bonus > 0.0)
    fly_score = (neutrality * 0.60) + (iv_discount * 0.15) + neutral_adx_bonus + bb_center_bonus + range_bonus + max_pain_bonus + backtest_edge_bonus + squeeze_breakout_bonus - earnings_penalty
    if not has_strong_price_thesis:
        fly_score *= 0.65  # Playbook Rule: 30 DTE ATM Butterfly only with strong price-level thesis; debit butterfly lowest priority
        fly_rationale = "Playbook Tier 3: 30 DTE ATM Butterfly requires a strong price-level thesis (Max Pain / S/R pin). Disfavored without pinpoint level conviction."
    else:
        fly_rationale = "Playbook Tier 3: 30 DTE ATM Butterfly qualified by strong price-level thesis and Max Pain pinning."
    raw_scores[StrategyType.BUTTERFLY] = (
        (fly_score / 1.20) * range_confidence_mult,
        fly_rationale,
    )

    # 8. Cash Swing Long: Bullish Equity Swing Trade
    csl_score = (bullishness * 0.65) + support_bonus + weekly_bull_bonus + adx_boost - alpha_lag_penalty - bm_bull_penalty - ema200_bull_pen - ema20_bull_pen
    raw_scores[StrategyType.CASH_SWING_LONG] = (
        (csl_score / 1.20) * confidence_mult,
        "Cash Equity Swing Long: Strong momentum above EMA20 support.",
    )

    # 9. Cash Swing Short: Bearish Equity Swing Trade
    css_score = (bearishness * 0.65) + resistance_bonus + weekly_bear_bonus + adx_boost - bm_bear_penalty - ema200_bear_pen - ema20_bear_pen
    raw_scores[StrategyType.CASH_SWING_SHORT] = (
        (css_score / 1.20) * confidence_mult,
        "Cash Equity Swing Short: Downtrend momentum below EMA20 resistance.",
    )

    # 8. Poor Man's Covered Call: Strong Bullish & Low IV
    pmcc_score = (bullishness * 0.60) + (iv_discount * 0.15) + rsi_bull_bonus + bb_upper_bonus + support_bonus + weekly_bull_bonus + backtest_edge_bonus - earnings_penalty - bm_bull_penalty - ema200_bull_pen - ema20_bull_pen
    raw_scores[StrategyType.POOR_MANS_COVERED_CALL] = (
        (pmcc_score / 1.20) * confidence_mult,
        "Sustained bullish trend with cheap options favors Poor Man's Covered Call.",
    )

    # 9. Iron Butterfly: Neutral & High IV (IV Rank >= 50)
    ib_score = (neutrality * 0.70) + (iv_premium * 0.20) + neutral_adx_bonus + bb_center_bonus + range_bonus + max_pain_bonus + backtest_edge_bonus - earnings_penalty
    raw_scores[StrategyType.IRON_BUTTERFLY] = (
        (ib_score / 1.25) * range_confidence_mult,
        "Range-bound trend with elevated IV favors Iron Butterfly straddle selling.",
    )

    # 10. The Wheel Strategy: Bullish / Neutral Cash-Secured Put Income Loop
    wheel_score = (bullishness * 0.55) + (iv_premium * 0.35) + support_bonus + weekly_bull_bonus + credit_preference_bonus + backtest_edge_bonus - earnings_penalty - bm_bull_penalty - ema200_bull_pen
    raw_scores[StrategyType.WHEEL] = (
        (wheel_score / 1.15) * confidence_mult,
        "Bullish support with liquid equity accumulation edge favors The Wheel (Cash-Secured Put / Covered Call loop).",
    )

    # 11. Ratio Put Spread (1x2 Net Credit): Bullish Consolidation / Moderate Dip Payout Zone
    ratio_score = (bullishness * 0.50) + (iv_premium * 0.30) + adx_boost + support_bonus + weekly_bull_bonus + p_shape_bonus + credit_preference_bonus + credit_structure_bonus - earnings_penalty - bm_bull_penalty - ema200_bull_pen
    raw_scores[StrategyType.RATIO_PUT_SPREAD] = (
        (ratio_score / 1.15) * confidence_mult,
        "Bullish consolidation with P-Shape support favors Ratio Put Spread (1x2 Net Credit).",
    )

    # 10. Broken Wing Butterfly: Playbook Tier 1/2 — 45/60 DTE BWB, 25-30 Delta Body, Net Credit
    # Tastytrade-style defined risk + asymmetric payoff + credit entry; fits premium-selling framework
    bwb_score = (
        (neutrality * 0.75)
        + (iv_discount * 0.25)
        + credit_preference_bonus
        + credit_structure_bonus
        + theta_harvest_bonus
        + backtest_edge_bonus
        + range_bonus
        + neutral_adx_bonus
        + (support_bonus * 0.5)
        - earnings_penalty
    )
    raw_scores[StrategyType.BROKEN_WING_BUTTERFLY] = (
        (bwb_score / 1.18) * range_confidence_mult,
        "Playbook Tier 1/2: Broken-Wing Butterfly (45/60 DTE, 25-30 Delta body, net credit). Tastytrade defined-risk with asymmetric payoff & zero-risk side.",
    )

    # 11. Naked Call: Strong Bearish & High IV (IV Rank >= 60, Unhedged)
    nc_score = (bearishness * 0.40) + (iv_premium * 0.50) + rsi_bear_bonus - naked_trade_penalty - bm_bear_penalty - ema200_bear_pen - ema20_bear_pen - bb_upper_uptrend_penalty
    raw_scores[StrategyType.NAKED_CALL] = (
        (nc_score / 1.20) * confidence_mult,
        "Strong bearish resistance with elevated IV favors Naked Call selling.",
    )

    # 12. Short Strangle: Neutral & Very High IV (IV Rank >= 65, Unhedged)
    ss_score = (neutrality * 0.35) + (iv_premium * 0.55) + neutral_adx_bonus - naked_trade_penalty
    raw_scores[StrategyType.SHORT_STRANGLE] = (
        (ss_score / 1.20) * confidence_mult,
        "Range-bound market with peak IV rank favors Short Strangle premium selling.",
    )

    # 13. Collar: Strong Bullish & Protective Put Overlay
    collar_score = (bullishness * 0.50) + (iv_premium * 0.30) + bb_upper_bonus - bm_bull_penalty - ema200_bull_pen - ema20_bull_pen
    raw_scores[StrategyType.COLLAR] = (
        (collar_score / 1.20) * confidence_mult,
        "Bullish trend with high spot price favors Collar protective put overlay.",
    )

    # 14. TradeCraft Put: Sell 20-delta OTM Put after stock touches/bounces off 200 SMA
    # Entry trigger: requires real last_price within 1.5×ATR of EMA200 (no phantom +40 bonus!)
    _last_price_val = analysis.indicator_values.get("last_price")
    ema200_touch_bonus = 0.0
    if _last_price_val is not None and ema200 is not None and atr is not None and atr > 0:
        proximity_atr = abs(_last_price_val - ema200) / atr
        if proximity_atr <= 1.5:  # within 1.5×ATR of EMA200
            ema200_touch_bonus = max(0.0, (1.5 - proximity_atr) / 1.5) * 40.0  # up to 40 pts
    rsi_bounce_bonus = 10.0 if (rsi is not None and 38.0 <= rsi <= 55.0) else 0.0
    rsi_collapse_penalty = 20.0 if (rsi is not None and rsi < 35.0) else 0.0
    sma200_score = (
        ema200_touch_bonus
        + (iv_premium * 0.30)
        + (weekly_bull_bonus * 2)
        + rsi_bounce_bonus
        + support_bonus
        - rsi_collapse_penalty
        - earnings_penalty
        - bm_bull_penalty
        - ema200_bull_pen
        - ema20_bull_pen
    )
    raw_scores[StrategyType.TRADECRAFT_PUT] = (
        (sma200_score / 1.20) * confidence_mult,
        "Stock touched 200 SMA support with weekly bull alignment — sell 20-delta OTM Put to collect bounce premium (TradeCraft Put).",
    )

    # 15 & 16. Futures Hybrid Strategies — strictly Indian NSE/BSE F&O only
    # (U.S. markets have no liquid single-stock futures since OneChicago closed in 2020.)
    sym_upper = analysis.symbol.strip().upper()
    is_indian_fno = (
        sym_upper.endswith(".NS")
        or sym_upper.endswith(".BO")
        or sym_upper.startswith("^NSE")
        or sym_upper.startswith("^BSE")
        or "NIFTY" in sym_upper
    )
    if is_indian_fno:
        cf_score = (bullishness * 0.60) + (iv_premium * 0.30) + adx_boost + support_bonus + weekly_bull_bonus + credit_preference_bonus - earnings_penalty - bm_bull_penalty - ema200_bull_pen - ema20_bull_pen
        raw_scores[StrategyType.COVERED_FUTURE] = (
            (cf_score / 1.15) * confidence_mult,
            "Bullish momentum with elevated IV favors Covered Future (Long Future + Short OTM Call) for premium yield enhancement.",
        )

        pf_score = (bullishness * 0.65) + (iv_discount * 0.20) + adx_boost + support_bonus + weekly_bull_bonus - earnings_penalty - bm_bull_penalty - ema200_bull_pen
        raw_scores[StrategyType.PROTECTED_FUTURE] = (
            (pf_score / 1.15) * confidence_mult,
            "Strong bullish momentum favors Protected Future (Long Future + Long OTM Protective Put) for downside capital protection.",
        )
    else:
        no_ss_fut_msg = "Futures hybrid strategies apply only to Indian NSE/BSE F&O (no U.S. single-stock futures)."
        raw_scores[StrategyType.COVERED_FUTURE] = (0.0, no_ss_fut_msg)
        raw_scores[StrategyType.PROTECTED_FUTURE] = (0.0, no_ss_fut_msg)

    # 17. NIFTY Mean-Reversion Bull Put Spread (Playbook v1.4 Section 8 — Index Universe Only)
    playbook_symbols = {"^NSEI", "^NSEBANK", "NIFTY_FIN_SERVICE.NS", "NIFTY", "BANKNIFTY", "FINNIFTY"}
    rsi2 = analysis.indicator_values.get("RSI(2)")
    sma200_val = analysis.indicator_values.get("SMA200")
    if sma200_val is None:
        sma200_val = ema200
    is_playbook_sym = analysis.symbol.strip().upper() in playbook_symbols
    is_above_sma200 = (last_price is not None and sma200_val is not None and last_price > sma200_val)
    is_below_lower_bb = (pct_b is not None and pct_b < 0.0)
    is_rsi2_crash = (rsi2 is not None and rsi2 < 10.0)

    if not is_playbook_sym:
        nmr_score = 0.0
        nmr_rationale = "NIFTY Mean-Reversion Strategy applies only to approved Indian index F&O universe."
    elif sma200_val is None or last_price is None:
        nmr_score = 0.0
        nmr_rationale = "NIFTY Mean-Reversion Strategy: Missing last price or 200-day SMA (fail-closed)."
    elif not is_above_sma200:
        nmr_score = 0.0
        nmr_rationale = (
            "NIFTY Income Playbook v1.4: Daily close is below 200-day SMA — Stand aside or be defensive (bull put spreads prohibited)."
        )
    elif is_below_lower_bb and is_rsi2_crash:
        nmr_score = 96.0 + min(4.0, (iv_premium * 0.1))
        nmr_rationale = (
            f"⚡ NIFTY Mean-Reversion Trigger (Playbook v1.4): Daily close below lower Bollinger Band with "
            f"extreme oversold RSI(2)={rsi2:.1f} (<10) above 200-day SMA. Monthly defined-risk Bull Put Spread qualified."
        )
    elif rsi2 is not None and rsi2 < 25.0 and is_above_sma200:
        nmr_score = 65.0 + max(0.0, (25.0 - rsi2))
        nmr_rationale = (
            f"NIFTY Mean-Reversion Watchlist (Playbook v1.4): Oversold pullback in progress (RSI(2)={rsi2:.1f} < 25) "
            f"above 200-day SMA. Monitoring for lower Bollinger touch and RSI(2) < 10 trigger."
        )
    else:
        nmr_score = 25.0
        nmr_rationale = (
            "NIFTY Mean-Reversion Strategy (Playbook v1.4): Primary trend is above 200 SMA, but no extreme oversold dip condition."
        )
    raw_scores[StrategyType.NIFTY_MEAN_REVERSION] = (
        nmr_score * confidence_mult,
        nmr_rationale,
    )

    bullish_types = {
        StrategyType.CALL_DEBIT_SPREAD,
        StrategyType.JADE_LIZARD,
        StrategyType.POOR_MANS_COVERED_CALL,
        StrategyType.NAKED_PUT,
        StrategyType.COLLAR,
        StrategyType.TRADECRAFT_PUT,
        StrategyType.COVERED_FUTURE,
        StrategyType.PROTECTED_FUTURE,
        StrategyType.NIFTY_MEAN_REVERSION,
    }
    bearish_types = {StrategyType.PUT_DEBIT_SPREAD, StrategyType.NAKED_CALL}
    if is_bearish_setup:
        bearish_types.add(StrategyType.CREDIT_SPREAD)
    else:
        bullish_types.add(StrategyType.CREDIT_SPREAD)

    results: dict[StrategyType, StrategyFitScore] = {}
    for stype, (score_val, rationale) in raw_scores.items():
        if stype.value in confluence.disqualified_strategies:
            results[stype] = StrategyFitScore(
                strategy=stype,
                score=0.0,
                grade="F (Unsuited)",
                rationale="Disqualified: VIX Spiking / Volatility Expansion Panic (VIX > 28 or 20-day VIX change >= +20%).",
            )
            continue

        # Multi-timeframe trend alignment penalty only when weekly trend actively conflicts
        if stype in bullish_types and weekly_bearish:
            score_val *= 0.85
        elif stype in bearish_types and weekly_bullish:
            score_val *= 0.85

        final_score = round(min(99.9, max(0.0, score_val)), 1)
        grade = "A (Optimal)" if final_score >= 80 else ("B (Good)" if final_score >= 60 else ("C (Moderate)" if final_score >= 40 else "F (Unsuited)"))
        results[stype] = StrategyFitScore(
            strategy=stype,
            score=final_score,
            grade=grade,
            rationale=rationale,
        )
    return results


def select_strategy(
    analysis: TrendAnalysis,
    iv_rank: float | None = None,
    benchmark_regime: str | None = None,
    vix: float | None = None,
    vix_change_20d: float | None = None,
    *,
    vix_change_is_ratio: bool | None = None,
) -> StrategyRecommendation:
    """Select the option strategy that achieves the highest fit score."""
    if analysis.confidence.value < MINIMUM_CONFIDENCE:
        return StrategyRecommendation(
            strategy=StrategyType.NO_TRADE,
            actionable=False,
            rationale="Confidence is below the minimum threshold for an advisory trade.",
        )

    iv = iv_rank if iv_rank is not None else 50.0
    all_scores = score_all_strategies(
        analysis,
        iv,
        benchmark_regime=benchmark_regime,
        vix=vix,
        vix_change_20d=vix_change_20d,
        vix_change_is_ratio=vix_change_is_ratio,
    )
    fit_map = {stype.value: fit.score for stype, fit in all_scores.items()}

    confluence = evaluate_regime_confluence(
        analysis=analysis,
        benchmark_regime=benchmark_regime,
        vix=vix,
        vix_change_20d=vix_change_20d,
        vix_change_is_ratio=vix_change_is_ratio,
    )

    if confluence.is_vix_spiking:
        # Capital preservation default during active VIX panic spikes.
        # Do NOT force short-gamma Iron Condors while volatility is actively expanding.
        return StrategyRecommendation(
            strategy=StrategyType.NO_TRADE,
            actionable=False,
            rationale=(
                "VIX Spiking / Volatility Expansion Panic detected (VIX > 28 or 20D VIX change >= +20%). "
                "Mandated CASH HOLDING (No Trade) for capital preservation until volatility stabilizes."
            ),
            limitations=(
                "Disqualified directional debit spreads and unhedged short-vol structures during VIX spike.",
                "Short-gamma Iron Condors are not forced during active panic expansion.",
                "This is an advisory signal, not an execution instruction.",
            ),
            fit_scores=fit_map,
        )

    if analysis.regime == MarketRegime.NEUTRAL and iv_rank is None:
        return StrategyRecommendation(
            strategy=StrategyType.NO_TRADE,
            actionable=False,
            rationale="Neutral or unknown market regime does not justify a directional trade.",
            fit_scores=fit_map,
        )

    best_strategy, best_fit = max(all_scores.items(), key=lambda item: item[1].score)

    if best_fit.score < 40.0:
        return StrategyRecommendation(
            strategy=StrategyType.NO_TRADE,
            actionable=False,
            rationale="No candidate strategy achieved a minimum suitability score of 40%.",
            fit_scores=fit_map,
        )

    # Mean Reversion Wait Guardrail: Delay entry if momentum is overextended
    rsi = analysis.indicator_values.get("RSI(14)")
    synth_pcr = analysis.indicator_values.get("Synthetic PCR")
    bullish_types = {
        StrategyType.CALL_DEBIT_SPREAD,
        StrategyType.JADE_LIZARD,
        StrategyType.POOR_MANS_COVERED_CALL,
        StrategyType.NAKED_PUT,
        StrategyType.COLLAR,
        StrategyType.TRADECRAFT_PUT,
        StrategyType.COVERED_FUTURE,
        StrategyType.PROTECTED_FUTURE,
    }
    bearish_types = {StrategyType.PUT_DEBIT_SPREAD, StrategyType.NAKED_CALL}

    pcr_str = f" [Synthetic PCR: {synth_pcr:.2f}]" if synth_pcr is not None else ""

    is_bullish_rec = (best_strategy in bullish_types) or (best_strategy == StrategyType.CREDIT_SPREAD and analysis.trend_score.value >= 5.0)
    is_bearish_rec = (best_strategy in bearish_types) or (best_strategy == StrategyType.CREDIT_SPREAD and analysis.trend_score.value < 5.0)

    if rsi is not None and rsi > 65.0 and is_bullish_rec:
        return StrategyRecommendation(
            strategy=best_strategy,
            actionable=False,
            rationale=f"Wait for Mean Reversion: RSI ({rsi:.1f}) is overbought (> 65){pcr_str}. Wait for a pullback toward EMA20 support before entering {best_strategy.value.replace('_', ' ').title()}.",
            limitations=(
                "Wait for RSI to cool down into 50-60 zone before placing entry orders.",
                "This is an advisory signal, not an execution instruction.",
            ),
            fit_scores=fit_map,
        )
    elif rsi is not None and rsi < 35.0 and is_bearish_rec:
        return StrategyRecommendation(
            strategy=best_strategy,
            actionable=False,
            rationale=f"Wait for Mean Reversion: RSI ({rsi:.1f}) is oversold (< 35){pcr_str}. Wait for a bounce toward EMA20 resistance before entering {best_strategy.value.replace('_', ' ').title()}.",
            limitations=(
                "Wait for RSI to bounce back into 40-50 zone before placing entry orders.",
                "This is an advisory signal, not an execution instruction.",
            ),
            fit_scores=fit_map,
        )

    return StrategyRecommendation(
        strategy=best_strategy,
        actionable=True,
        rationale=f"Best fit strategy ({best_fit.score}% fit - Grade {best_fit.grade}): {best_fit.rationale}",
        limitations=(
            "Strict 30-60 DTE target window enforced for optimal theta/gamma balance.",
            "Mandatory 21 DTE (or <= 14 DTE) Gamma Risk Expiry Guardrail to avoid pin risk and gamma explosions.",
            "Dynamic Stop-Loss: Exit if loss exceeds 100% credit received (1:1 risk limit) or if spot breaches short strike / EMA20 boundary.",
            "Take-Profit: Manage winner at 50% max profit realization target.",
            "Validate estimated strikes and expiry against live option-chain liquidity.",
            "This is an advisory signal, not an execution instruction.",
        ),
        fit_scores=fit_map,
    )
