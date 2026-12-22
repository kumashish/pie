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
from pie.market.strategy import StrategyRecommendation, select_strategy
from pie.market.trade_estimate import EstimatedTrade, estimate_trade
from pie.market.trend.engine import TrendEngine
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
) -> CoreAnalysisResult:
    """Run the single canonical quantitative pipeline for a symbol."""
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
