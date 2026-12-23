"""Shared deterministic market-analysis orchestrator used by CLI, Web, and batch runners.

Eliminates drift in trend weights, IV rank, effective volatility (HV30 floor),
strategy selection, trade estimation, and hard risk-policy evaluation.
"""

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

from pie.config.models import TrendWeights
from pie.core.models import MarketSnapshot
from pie.market.indicators.base import IndicatorResult
from pie.market.indicators.engine import IndicatorEngine
from pie.market.strategy import (
    MINIMUM_CONFIDENCE,
    StrategyRecommendation,
    StrategyType,
    score_all_strategies,
    select_strategy,
)
from pie.market.trade_estimate import EstimatedTrade, estimate_trade
from pie.market.trend.engine import TrendEngine
from pie.market.trend.matrix import evaluate_regime_confluence
from pie.market.trend.models import TrendAnalysis
from pie.market.vix import (
    calculate_vix_rank_and_percentile,
    compute_vix_change_20d,
    infer_vix_symbol,
    load_vix_history,
    resolve_effective_volatility,
)
from pie.providers.earnings import EarningsEvent
from pie.providers.option_chain import OptionChainSnapshot
from pie.risk.policy import PortfolioRiskState, RiskCheckResult, RiskPolicy, evaluate_trade_risk


@dataclass(frozen=True, slots=True)
class CoreAnalysisResult:
    """Unified output of one deterministic single-symbol analysis pass."""

    symbol: str
    snapshot: MarketSnapshot
    indicators: dict[str, IndicatorResult]
    trend: TrendAnalysis
    index_vix: float
    index_vix_source: str
    pricing_volatility: float
    pricing_volatility_source: str
    iv_rank: float
    recommendation: StrategyRecommendation
    estimated_trade: EstimatedTrade | None
    risk_check: RiskCheckResult


@dataclass(frozen=True, slots=True)
class CandidateEvaluation:
    """One candidate strategy evaluated through estimate_trade + hard RiskPolicy."""

    strategy: StrategyType
    fit_score: float
    composite_score: float
    recommendation: StrategyRecommendation
    estimated_trade: EstimatedTrade | None
    risk_check: RiskCheckResult
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AutoSelectResult:
    """Result of risk-gated automatic strategy & expiry selection for one symbol."""

    selected: CoreAnalysisResult
    candidates: tuple[CandidateEvaluation, ...]
    selection_reason: str


_FUTURE_HYBRID_STRATEGIES = frozenset({
    StrategyType.COVERED_FUTURE,
    StrategyType.PROTECTED_FUTURE,
})
_SHORT_PREMIUM_STRATEGIES = frozenset({
    StrategyType.CREDIT_SPREAD,
    StrategyType.IRON_CONDOR,
    StrategyType.IRON_BUTTERFLY,
    StrategyType.BROKEN_WING_BUTTERFLY,
    StrategyType.JADE_LIZARD,
    StrategyType.NIFTY_MEAN_REVERSION,
})
_AUTO_EXCLUDED_STRATEGIES = frozenset({
    StrategyType.NO_TRADE,
    StrategyType.CASH_SWING_LONG,
    StrategyType.CASH_SWING_SHORT,
})


def _score_candidate(
    strategy: StrategyType,
    fit_score: float,
    trade: EstimatedTrade | None,
    *,
    iv_rank: float,
) -> tuple[float, tuple[str, ...]]:
    """Compute a transparent 0-100 risk-adjusted composite score for one candidate."""
    notes: list[str] = []
    if trade is None:
        return 0.0, ("No trade estimate generated.",)

    # 1. Reward/risk & capital efficiency (0-100)
    if trade.credit_to_width_ratio is not None:
        efficiency = min(100.0, max(0.0, (trade.credit_to_width_ratio / 0.40) * 100.0))
    elif trade.roc_percentage > 0.0:
        efficiency = min(100.0, max(0.0, trade.roc_percentage * 0.8))
    else:
        efficiency = 35.0

    # Penalize full-future hybrid structures when per-unit downside risk > 3% of spot
    capital_penalty = 0.0
    if strategy in _FUTURE_HYBRID_STRATEGIES and trade.spot_price > 0.0:
        max_loss_pct = (
            max(0.0, trade.spot_price - min((leg.strike for leg in trade.legs if leg.right.value == "put"), default=trade.spot_price))
            / trade.spot_price
            * 100.0
        )
        if max_loss_pct > 3.0:
            capital_penalty = 15.0
            notes.append(
                f"Capital-risk penalty (-15): defined floor is {max_loss_pct:.1f}% below spot (full futures margin)."
            )

    # 2. Liquidity & pricing provenance (0-100)
    if trade.pricing_source == "option_chain" and trade.max_leg_spread_pct is not None:
        liquidity = max(10.0, min(100.0, 100.0 - trade.max_leg_spread_pct * 8.0))
        if trade.chain_is_live:
            liquidity = min(100.0, liquidity + 10.0)
    else:
        liquidity = 55.0

    # 3. Volatility regime alignment (0-100)
    if iv_rank < 30.0:
        iv_align = 75.0 if strategy not in _SHORT_PREMIUM_STRATEGIES else 55.0
    elif iv_rank >= 45.0:
        iv_align = 85.0 if strategy in _SHORT_PREMIUM_STRATEGIES else 55.0
    else:
        iv_align = 65.0

    composite = (
        0.50 * fit_score
        + 0.25 * efficiency
        + 0.15 * liquidity
        + 0.10 * iv_align
        - capital_penalty
    )
    return round(max(0.0, min(100.0, composite)), 2), tuple(notes)


def compute_iv_rank(
    history: pl.DataFrame,
    index_vix: float,
    *,
    vix_history: list[float] | None = None,
) -> float:
    """Compute IV Rank using true 252-day VIX history when available, else HV20/VIX blend."""
    if vix_history:
        true_ivr, _ = calculate_vix_rank_and_percentile(vix_history, current_vix=index_vix)
        if true_ivr is not None:
            return true_ivr

    vix_rank = min(100.0, max(0.0, ((index_vix - 12.0) / (30.0 - 12.0)) * 100.0))
    if "close" not in history.columns or history.height < 30:
        return round(vix_rank, 1)
    try:
        close = history.get_column("close").cast(pl.Float64, strict=False)
        valid_close = close.filter(close.is_finite() & (close > 0.0))
        if valid_close.len() < 25:
            return round(vix_rank, 1)
        returns = (valid_close / valid_close.shift(1)).log()
        hv20 = (returns.rolling_std(window_size=20) * (252.0 ** 0.5)).drop_nulls()
        hv20 = hv20.filter(hv20.is_finite())
        if hv20.is_empty():
            return round(vix_rank, 1)
        current_hv = float(hv20.tail(1).item())
        min_hv = float(hv20.min())
        max_hv = float(hv20.max())
        if max_hv <= min_hv:
            return round(vix_rank, 1)
        hv_rank = min(100.0, max(0.0, ((current_hv - min_hv) / (max_hv - min_hv)) * 100.0))
        return round(hv_rank * 0.65 + vix_rank * 0.35, 1)
    except (TypeError, ValueError, pl.exceptions.PolarsError):
        return round(vix_rank, 1)


def _extract_indicator(indicators: dict[str, IndicatorResult], *names: str) -> float | None:
    upper_targets = {n.upper() for n in names}
    for key, res in indicators.items():
        if key.upper() in upper_targets and res.valid and res.value is not None:
            return float(res.value)
    return None


def analyze_symbol_core(
    symbol: str,
    snapshot: MarketSnapshot,
    history: pl.DataFrame,
    *,
    index_vix: float,
    index_vix_source: str,
    indicator_engine: IndicatorEngine | None = None,
    weights: TrendWeights | None = None,
    vix_history: list[float] | None = None,
    vix_change_20d: float | None = None,
    benchmark_regime: str | None = None,
    news_headlines: str = "",
    extra_indicators: dict[str, float | None] | None = None,
    portfolio: PortfolioRiskState | None = None,
    policy: RiskPolicy | None = None,
    as_of: date | None = None,
    option_chain: OptionChainSnapshot | None = None,
    earnings_event: EarningsEvent | None = None,
    vix_history_dir: Path | None = Path("data/market"),
    auto_select: bool = False,
    min_fit_score: float = 40.0,
) -> CoreAnalysisResult:
    """Run the single canonical quantitative pipeline for a symbol."""
    if auto_select:
        return auto_select_best_trade(
            symbol,
            snapshot,
            history,
            index_vix=index_vix,
            index_vix_source=index_vix_source,
            indicator_engine=indicator_engine,
            weights=weights,
            vix_history=vix_history,
            vix_change_20d=vix_change_20d,
            benchmark_regime=benchmark_regime,
            news_headlines=news_headlines,
            extra_indicators=extra_indicators,
            portfolio=portfolio,
            policy=policy,
            as_of=as_of,
            option_chain=option_chain,
            earnings_event=earnings_event,
            vix_history_dir=vix_history_dir,
            min_fit_score=min_fit_score,
        ).selected

    ie = indicator_engine or IndicatorEngine.default()
    tw = weights or TrendWeights()
    indicators = ie.calculate(history)
    trend = TrendEngine.from_weights(tw.as_mapping()).analyze(snapshot, indicators, history)
    if extra_indicators:
        for k, v in extra_indicators.items():
            trend.indicator_values[k] = v
    if news_headlines:
        trend.indicator_values["news_headlines"] = news_headlines  # type: ignore[assignment]

    resolved_vix_history = vix_history
    if resolved_vix_history is None and vix_history_dir is not None:
        loaded = load_vix_history(infer_vix_symbol(symbol), storage_dir=vix_history_dir)
        resolved_vix_history = loaded if loaded else None
    resolved_vix_change = vix_change_20d
    resolved_is_ratio: bool | None = None
    if resolved_vix_change is None and resolved_vix_history:
        resolved_vix_change = compute_vix_change_20d(resolved_vix_history)
        resolved_is_ratio = False

    iv_rank = compute_iv_rank(history, index_vix, vix_history=resolved_vix_history)
    recommendation = select_strategy(
        trend,
        iv_rank=iv_rank,
        benchmark_regime=benchmark_regime,
        vix=index_vix,
        vix_change_20d=resolved_vix_change,
        vix_change_is_ratio=resolved_is_ratio,
    )

    pricing_vol, pricing_src = resolve_effective_volatility(
        symbol, history, index_vix, index_vix_source
    )
    atr14 = _extract_indicator(indicators, "ATR(14)")
    ema20 = _extract_indicator(indicators, "EMA20", "EMA(20)")
    ema50 = _extract_indicator(indicators, "EMA50", "EMA(50)")
    rsi14 = _extract_indicator(indicators, "RSI(14)")
    pct_b = _extract_indicator(indicators, "BB(20,2)")

    trade_est = estimate_trade(
        symbol=symbol,
        spot_price=float(snapshot.last_price),
        annualized_vix=pricing_vol,
        recommendation=recommendation,
        vix_source=pricing_src,
        as_of=as_of,
        atr14=atr14,
        ema20=ema20,
        ema50=ema50,
        trend_score=trend.trend_score.value,
        rsi=rsi14,
        pct_b=pct_b,
        option_chain=option_chain,
    )
    risk_check = evaluate_trade_risk(
        symbol,
        trade_est,
        vix=index_vix,
        portfolio=portfolio,
        policy=policy,
        as_of=as_of,
        earnings_event=earnings_event,
    )

    return CoreAnalysisResult(
        symbol=symbol.strip().upper(),
        snapshot=snapshot,
        indicators=indicators,
        trend=trend,
        index_vix=index_vix,
        index_vix_source=index_vix_source,
        pricing_volatility=pricing_vol,
        pricing_volatility_source=pricing_src,
        iv_rank=iv_rank,
        recommendation=recommendation,
        estimated_trade=trade_est,
        risk_check=risk_check,
    )


def auto_select_best_trade(
    symbol: str,
    snapshot: MarketSnapshot,
    history: pl.DataFrame,
    *,
    index_vix: float,
    index_vix_source: str,
    indicator_engine: IndicatorEngine | None = None,
    weights: TrendWeights | None = None,
    vix_history: list[float] | None = None,
    vix_change_20d: float | None = None,
    benchmark_regime: str | None = None,
    news_headlines: str = "",
    extra_indicators: dict[str, float | None] | None = None,
    portfolio: PortfolioRiskState | None = None,
    policy: RiskPolicy | None = None,
    as_of: date | None = None,
    option_chain: OptionChainSnapshot | None = None,
    earnings_event: EarningsEvent | None = None,
    vix_history_dir: Path | None = Path("data/market"),
    max_candidates: int = 8,
    include_cash: bool = False,
    min_fit_score: float = 40.0,
    allowed_strategies: frozenset[StrategyType] | None = None,
) -> AutoSelectResult:
    """Evaluate top scored strategies through RiskPolicy and auto-select the best approved trade.

    Never weakens or bypasses ``RiskPolicy``. Returns ``StrategyType.NO_TRADE`` (with a full
    ranked audit trail of candidates and rejection reasons) if zero candidates are approved.
    """
    ie = indicator_engine or IndicatorEngine.default()
    tw = weights or TrendWeights()
    indicators = ie.calculate(history)
    trend = TrendEngine.from_weights(tw.as_mapping()).analyze(snapshot, indicators, history)
    if extra_indicators:
        for k, v in extra_indicators.items():
            trend.indicator_values[k] = v
    if news_headlines:
        trend.indicator_values["news_headlines"] = news_headlines  # type: ignore[assignment]

    resolved_vix_history = vix_history
    if resolved_vix_history is None and vix_history_dir is not None:
        loaded = load_vix_history(infer_vix_symbol(symbol), storage_dir=vix_history_dir)
        resolved_vix_history = loaded if loaded else None
    resolved_vix_change = vix_change_20d
    resolved_is_ratio: bool | None = None
    if resolved_vix_change is None and resolved_vix_history:
        resolved_vix_change = compute_vix_change_20d(resolved_vix_history)
        resolved_is_ratio = False

    iv_rank = compute_iv_rank(history, index_vix, vix_history=resolved_vix_history)
    pricing_vol, pricing_src = resolve_effective_volatility(
        symbol, history, index_vix, index_vix_source
    )
    sym_upper = symbol.strip().upper()

    confluence = evaluate_regime_confluence(
        analysis=trend,
        benchmark_regime=benchmark_regime,
        vix=index_vix,
        vix_change_20d=resolved_vix_change,
        vix_change_is_ratio=resolved_is_ratio,
    )
    if trend.confidence.value < MINIMUM_CONFIDENCE or confluence.is_vix_spiking:
        reason = (
            "Confidence is below the minimum threshold for auto-selection."
            if trend.confidence.value < MINIMUM_CONFIDENCE
            else "VIX spiking / volatility expansion panic active — auto-selection returned NO_TRADE."
        )
        no_trade_rec = StrategyRecommendation(
            strategy=StrategyType.NO_TRADE,
            actionable=False,
            rationale=reason,
        )
        risk_check = evaluate_trade_risk(
            sym_upper, None, vix=index_vix, portfolio=portfolio, policy=policy, as_of=as_of
        )
        core = CoreAnalysisResult(
            symbol=sym_upper,
            snapshot=snapshot,
            indicators=indicators,
            trend=trend,
            index_vix=index_vix,
            index_vix_source=index_vix_source,
            pricing_volatility=pricing_vol,
            pricing_volatility_source=pricing_src,
            iv_rank=iv_rank,
            recommendation=no_trade_rec,
            estimated_trade=None,
            risk_check=risk_check,
        )
        return AutoSelectResult(selected=core, candidates=(), selection_reason=reason)

    all_scores = score_all_strategies(
        trend,
        iv_rank=iv_rank,
        benchmark_regime=benchmark_regime,
        vix=index_vix,
        vix_change_20d=resolved_vix_change,
        vix_change_is_ratio=resolved_is_ratio,
    )
    fit_map = {stype.value: fit.score for stype, fit in all_scores.items()}
    excluded = frozenset({StrategyType.NO_TRADE}) if include_cash else _AUTO_EXCLUDED_STRATEGIES
    ordered = sorted(
        (
            fit
            for stype, fit in all_scores.items()
            if stype not in excluded
            and fit.score > 0.0
            and (allowed_strategies is None or stype in allowed_strategies)
        ),
        key=lambda f: f.score,
        reverse=True,
    )[: max(1, max_candidates)]

    atr14 = _extract_indicator(indicators, "ATR(14)")
    ema20 = _extract_indicator(indicators, "EMA20", "EMA(20)")
    ema50 = _extract_indicator(indicators, "EMA50", "EMA(50)")
    rsi14 = _extract_indicator(indicators, "RSI(14)")
    pct_b = _extract_indicator(indicators, "BB(20,2)")

    evaluations: list[CandidateEvaluation] = []
    for fit in ordered:
        rec = StrategyRecommendation(
            strategy=fit.strategy,
            actionable=True,
            rationale=fit.rationale,
            fit_scores=fit_map,
        )
        est = estimate_trade(
            symbol=sym_upper,
            spot_price=float(snapshot.last_price),
            annualized_vix=pricing_vol,
            recommendation=rec,
            vix_source=pricing_src,
            as_of=as_of,
            atr14=atr14,
            ema20=ema20,
            ema50=ema50,
            trend_score=trend.trend_score.value,
            rsi=rsi14,
            pct_b=pct_b,
            option_chain=option_chain,
        )
        rc = evaluate_trade_risk(
            sym_upper,
            est,
            vix=index_vix,
            portfolio=portfolio,
            policy=policy,
            as_of=as_of,
            earnings_event=earnings_event,
        )
        if fit.score < min_fit_score:
            rc = rc.model_copy(
                update={
                    "approved": False,
                    "breaches": (
                        *rc.breaches,
                        f"Fit score ({fit.score:.1f}) is below minimum {min_fit_score:.1f}.",
                    ),
                }
            )
        comp, notes = _score_candidate(fit.strategy, fit.score, est, iv_rank=iv_rank)
        evaluations.append(
            CandidateEvaluation(
                strategy=fit.strategy,
                fit_score=fit.score,
                composite_score=comp,
                recommendation=rec,
                estimated_trade=est,
                risk_check=rc,
                notes=notes,
            )
        )

    evaluations.sort(
        key=lambda ev: (
            ev.risk_check.approved,
            ev.composite_score if ev.risk_check.approved else -len(ev.risk_check.breaches),
            ev.fit_score,
        ),
        reverse=True,
    )

    approved = [ev for ev in evaluations if ev.risk_check.approved]
    if approved:
        winner = approved[0]
        exp_txt = winner.estimated_trade.expiration.isoformat() if winner.estimated_trade else "N/A"
        reason = (
            f"Auto-selected {winner.strategy.value} ({exp_txt}) — "
            f"passed all RiskPolicy gates (composite {winner.composite_score:.1f}, "
            f"fit {winner.fit_score:.1f}, {len(approved)}/{len(evaluations)} approved)."
        )
        core = CoreAnalysisResult(
            symbol=sym_upper,
            snapshot=snapshot,
            indicators=indicators,
            trend=trend,
            index_vix=index_vix,
            index_vix_source=index_vix_source,
            pricing_volatility=pricing_vol,
            pricing_volatility_source=pricing_src,
            iv_rank=iv_rank,
            recommendation=winner.recommendation,
            estimated_trade=winner.estimated_trade,
            risk_check=winner.risk_check,
        )
        return AutoSelectResult(
            selected=core,
            candidates=tuple(evaluations),
            selection_reason=reason,
        )

    closest = evaluations[0] if evaluations else None
    closest_txt = (
        f" Closest candidate: {closest.strategy.value} ({len(closest.risk_check.breaches)} breach(es): "
        f"{'; '.join(closest.risk_check.breaches)})."
        if closest is not None
        else ""
    )
    reason = f"No candidate passed all hard RiskPolicy gates (0/{len(evaluations)} approved).{closest_txt}"
    no_trade_rec = StrategyRecommendation(
        strategy=StrategyType.NO_TRADE,
        actionable=False,
        rationale=reason,
        fit_scores=fit_map,
    )
    no_trade_rc = evaluate_trade_risk(
        sym_upper, None, vix=index_vix, portfolio=portfolio, policy=policy, as_of=as_of
    )
    core = CoreAnalysisResult(
        symbol=sym_upper,
        snapshot=snapshot,
        indicators=indicators,
        trend=trend,
        index_vix=index_vix,
        index_vix_source=index_vix_source,
        pricing_volatility=pricing_vol,
        pricing_volatility_source=pricing_src,
        iv_rank=iv_rank,
        recommendation=no_trade_rec,
        estimated_trade=None,
        risk_check=no_trade_rc,
    )
    return AutoSelectResult(
        selected=core,
        candidates=tuple(evaluations),
        selection_reason=reason,
    )
