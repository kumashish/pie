"""Zero-dependency HTTP web server for interactive Portfolio Intelligence option trade analysis."""

import json
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
import urllib.parse

from pie.market.indicators.engine import IndicatorEngine
from pie.market.indicators.multi_timeframe_sma import MultiTimeframeSMA200Analyzer
from pie.market.strategy import StrategyRecommendation, StrategyType, score_all_strategies, select_strategy
from pie.market.trade_estimate import estimate_trade
from pie.market.trend.engine import TrendEngine
from pie.market_data.csv_loader import load_cached_market_data, save_market_data
from pie.market_data.exceptions import MarketDataError
from pie.market_data.snapshots import SnapshotBuilder
from pie.providers.news import StockNewsProvider
from pie.providers.search import TickerSearchProvider
from pie.providers.yahoo import UrllibHTTPClient, YahooFinanceProvider
from pie.reporting.readme_update import format_short_indian_strategy, get_trade_profile


def _format_strike(strike: float) -> str:
    """Format strike prices as integer if whole, else decimal."""
    return f"{int(strike)}" if strike.is_integer() else f"{strike:.1f}"


# Indices and broad ETFs → options category (most liquid options market)
_OPTIONS_INSTRUMENTS = {
    "^NSEI", "^NSEBANK", "NIFTY_FIN_SERVICE.NS", "^BSESN",
    "SPY", "QQQ", "IWM", "DIA", "VTI", "VOO",
    "XLF", "XLE", "XLK", "XLV", "XLI", "XLY", "XLP", "XLB", "XLU", "XLRE",
    "SOXX", "SMH", "ARKK", "GLD", "SLV", "TLT", "HYG", "LQD",
    "GDX", "GDXJ", "LABU", "SOXL", "TQQQ", "SPXL", "UVXY", "VXX",
    "EEM", "EFA", "FXI", "EWJ",
}


def _get_trade_category(symbol: str, strategy_type: str = "") -> str:
    """Classify recommendation into 'options' (derivatives strategies) or 'cash' (equity swing setups)."""
    strat = (strategy_type or "").lower()
    if strat in {"cash_swing_long", "cash_swing_short"}:
        return "cash"
    if strat in {
        "call_debit_spread", "put_debit_spread", "naked_put", "naked_call",
        "butterfly", "broken_wing_butterfly", "iron_condor", "iron_butterfly",
        "jade_lizard", "credit_spread", "poor_mans_covered_call", "short_strangle", "collar",
        "nifty_mean_reversion",
    }:
        return "options"

    sym = symbol.strip().upper()
    _CASH_OVERRIDES = {"^NSEMDCP50"}
    if sym in _CASH_OVERRIDES:
        return "cash"
    if sym in _OPTIONS_INSTRUMENTS or sym.startswith("^"):
        return "options"
    return "cash"


def _compute_cash_trade_setup(
    last_price: float,
    indicators: dict,
    regime: str,
) -> dict:
    """Compute entry/stop/target levels for cash equity trades using ATR14 + EMA20."""
    atr_key  = next((k for k in indicators if "ATR" in k.upper()), None)
    ema20_key = next((k for k in indicators if k.upper() in ("EMA20", "EMA(20)")), None)
    ema50_key = next((k for k in indicators if k.upper() in ("EMA50", "EMA(50)")), None)

    atr  = float(indicators[atr_key].value)  if atr_key  and indicators[atr_key].value  else last_price * 0.015
    ema20 = float(indicators[ema20_key].value) if ema20_key and indicators[ema20_key].value else last_price * 0.98
    ema50 = float(indicators[ema50_key].value) if ema50_key and indicators[ema50_key].value else last_price * 0.95

    is_bearish = regime in ("bear", "strong_bear")
    entry = round(last_price, 2)

    if is_bearish:
        sl_atr  = round(entry + 2.0 * atr, 2)
        sl_ema  = round(max(ema20, ema50) * 1.01, 2)
        stop    = round(min(sl_atr, sl_ema), 2)
        target1 = round(entry * 0.85, 2)  # -15% Medium-Term Target
        target2 = round(entry * 0.75, 2)  # -25% Macro Target (20-30% range)
        direction = "Short / Sell"
    else:
        sl_atr  = round(entry - 2.0 * atr, 2)
        sl_ema  = round(min(ema20, ema50) * 0.99, 2)
        stop    = round(max(sl_atr, sl_ema), 2)
        target1 = round(entry * 1.15, 2)  # +15% Medium-Term Target 1
        target2 = round(entry * 1.25, 2)  # +25% Macro Target 2 (20-30% range)
        direction = "Long / Buy"

    risk   = round(abs(entry - stop), 2)
    reward = round(abs(target2 - entry), 2)
    rr     = round(reward / risk, 1) if risk > 0 else 3.5
    holding_days = 90  # 3-Month Medium-Term Structural Hold Window

    return {
        "direction": direction,
        "entry": entry,
        "stop_loss": stop,
        "target_1": target1,
        "target_2": target2,
        "risk_per_share": risk,
        "risk_reward": rr,
        "atr14": round(atr, 2),
        "holding_period_days": holding_days,
        "horizon": "Medium-Term (2-6 Months / Trend Ride)",
    }


def analyze_symbol(symbol: str, *, include_mtf_sma: bool = True) -> dict[str, Any]:
    """Execute complete end-to-end market analysis and option trade structuring for a symbol."""
    sym_upper = symbol.strip().upper()
    if not sym_upper:
        raise ValueError("Symbol cannot be empty.")

    # Determine provider & VIX symbol
    is_us = sym_upper in {"SPY", "QQQ"} or (not sym_upper.endswith(".NS") and not sym_upper.endswith(".BO") and not sym_upper.startswith("^NSE") and not sym_upper.startswith("^BSE"))
    vix_symbol = "^VIX" if is_us else "^INDIAVIX"
    fallback_vix = 20.0 if is_us else 15.0

    provider = YahooFinanceProvider(UrllibHTTPClient())
    
    # 1. Fetch OHLCV price history & save to local cache (fallback to local CSV if offline)
    used_cached_daily = False
    try:
        fetched_data = provider.fetch_history(sym_upper, period="2y", interval="1d")
        history = save_market_data(sym_upper, fetched_data)
    except MarketDataError:
        cached_data = load_cached_market_data(sym_upper)
        if cached_data is None or cached_data.height < 200:
            raise
        history = cached_data
        used_cached_daily = True
    
    # 2. Fetch VIX data (track truthful provenance)
    annualized_vix = fallback_vix
    vix_source = "fallback assumption"
    try:
        vix_df = provider.fetch_history(vix_symbol, period="5d", interval="1d")
        if vix_df.height > 0 and "close" in vix_df.columns:
            vix_val = vix_df["close"][-1]
            if vix_val is not None and float(vix_val) > 0.0:
                annualized_vix = float(vix_val)
                vix_source = f"live {vix_symbol}"
    except Exception:
        pass

    # 3. Calculate technical indicators
    indicator_engine = IndicatorEngine.default()
    indicators = indicator_engine.calculate(history)

    # Calculate HMM Regime Transition Probabilities
    from pie.market.indicators.hmm import calculate_hmm_regime
    hmm_probs = calculate_hmm_regime(history)
    
    # 4. Evaluate trend & regime
    weights = {
        "ema200": 20.0,
        "ema_cross": 15.0,
        "ema_stack": 15.0,
        "rsi": 10.0,
        "adx": 10.0,
        "volume": 7.5,
        "relative_strength": 7.5,
        "atr": 5.0,
        "structure": 5.0,
        "bb_exhaustion": 5.0,
    }
    trend_engine = TrendEngine.from_weights(weights)

    snapshot = SnapshotBuilder().build(sym_upper, history)[-1]
    trend_analysis = trend_engine.analyze(snapshot, indicators, history)
    
    # Inject HMM transition probabilities into trend analysis indicator_values
    trend_analysis.indicator_values["HMM_BULL_PROB"] = hmm_probs["hmm_bull_prob"]
    trend_analysis.indicator_values["HMM_BEAR_PROB"] = hmm_probs["hmm_bear_prob"]
    trend_analysis.indicator_values["HMM_NEUTRAL_PROB"] = hmm_probs["hmm_neutral_prob"]

    # Fetch news headlines once for both Earnings Event Risk Guardrail & response payload
    news_articles: tuple[Any, ...] = ()
    try:
        news_articles = StockNewsProvider.fetch_news(sym_upper)
        headlines_combined = " ".join([a.title for a in news_articles])
        trend_analysis.indicator_values["news_headlines"] = headlines_combined
    except Exception:
        trend_analysis.indicator_values["news_headlines"] = ""

    # 5. Select strategy & estimate option trade structure (pass VIX to confluence matrix)
    iv_rank_val = min(100.0, max(0.0, ((annualized_vix - 12.0) / 18.0) * 100.0))
    recommendation = select_strategy(
        trend_analysis,
        iv_rank=iv_rank_val,
        vix=annualized_vix,
    )
    # Extract ATR14 / EMA20 / EMA50 / RSI14 / BB%B for trade estimation
    _atr_key = next((k for k in indicators if "ATR" in k.upper()), None)
    _ema20_key = next((k for k in indicators if k.upper() in ("EMA20", "EMA(20)")), None)
    _ema50_key = next((k for k in indicators if k.upper() in ("EMA50", "EMA(50)")), None)
    _rsi_key = next((k for k in indicators if k.upper() == "RSI(14)"), None)
    _bb_key = next((k for k in indicators if "BB(" in k.upper()), None)
    _atr14_val = float(indicators[_atr_key].value) if _atr_key and indicators[_atr_key].value is not None else None
    _ema20_val = float(indicators[_ema20_key].value) if _ema20_key and indicators[_ema20_key].value is not None else None
    _ema50_val = float(indicators[_ema50_key].value) if _ema50_key and indicators[_ema50_key].value is not None else None
    _rsi14_val = float(indicators[_rsi_key].value) if _rsi_key and indicators[_rsi_key].value is not None else None
    _pct_b_val = float(indicators[_bb_key].value) if _bb_key and indicators[_bb_key].value is not None else None

    # Resolve single-stock realized HV30 floor for option pricing (macro VIX stays for panic filter)
    from pie.market.vix import resolve_effective_volatility
    pricing_vol, pricing_vol_source = resolve_effective_volatility(
        sym_upper, history, annualized_vix, vix_source
    )

    trade_est = estimate_trade(
        symbol=sym_upper,
        spot_price=float(snapshot.last_price),
        annualized_vix=pricing_vol,
        recommendation=recommendation,
        vix_source=pricing_vol_source,
        atr14=_atr14_val,
        ema20=_ema20_val,
        ema50=_ema50_val,
        trend_score=trend_analysis.trend_score.value,
        rsi=_rsi14_val,
        pct_b=_pct_b_val,
    )

    from pie.risk.policy import evaluate_trade_risk
    risk_check = evaluate_trade_risk(
        sym_upper,
        trade_est,
        vix=annualized_vix,
    )

    # 6. Evaluate Playbook v1.4 NIFTY Mean-Reversion Signal & IV Regime
    from pie.market.nifty_income import evaluate_nifty_mean_reversion, classify_iv_regime
    iv_analysis = classify_iv_regime(vix=annualized_vix, iv_rank=iv_rank_val)

    day_low_val = None
    try:
        if "low" in history.columns:
            day_low_val = float(history.select("low").tail(1).item())
    except Exception:
        pass

    # Estimate actual trade legs shorthand for NIFTY Mean-Reversion Bull Put Spread
    pb_actual_trade = ""
    try:
        pb_trade = estimate_trade(
            symbol=sym_upper,
            spot_price=float(snapshot.last_price),
            annualized_vix=annualized_vix,
            recommendation=StrategyRecommendation(
                strategy=StrategyType.NIFTY_MEAN_REVERSION,
                actionable=True,
                rationale="Playbook v1.4 NIFTY Mean-Reversion Bull Put Spread",
            ),
            vix_source="live",
            atr14=_atr14_val,
            ema20=_ema20_val,
            ema50=_ema50_val,
            trend_score=trend_analysis.trend_score.value,
        )
        if pb_trade and pb_trade.legs:
            exp_str = pb_trade.expiration.strftime("%d-%b-%Y")
            raw_legs = " / ".join([
                f"{'Buy' if (leg.action.value if hasattr(leg.action, 'value') else str(leg.action)).upper() in {'BUY','LONG'} else 'Sell'} 1x {sym_upper} {exp_str} {_format_strike(leg.strike)} {'Call' if (leg.right.value if hasattr(leg.right, 'value') else str(leg.right)).upper() in {'CALL','CE','C'} else 'Put'}"
                for leg in pb_trade.legs
            ])
            pb_actual_trade = format_short_indian_strategy(raw_legs)
    except Exception:
        pb_actual_trade = ""

    # Calculate 52-Week High and Distance %
    high_52w = None
    dist_52w_pct = None
    try:
        col = "high" if "high" in history.columns else "close"
        tail_len = min(len(history), 252)
        high_52w = float(history.select(col).tail(tail_len).max().item())
        last_px = float(snapshot.last_price)
        if high_52w > 0:
            dist_52w_pct = round(((last_px - high_52w) / high_52w) * 100.0, 2)
    except Exception:
        pass

    playbook_signal = evaluate_nifty_mean_reversion(
        symbol=sym_upper,
        last_price=float(snapshot.last_price),
        indicators=indicators,
        day_low=day_low_val,
        vix=annualized_vix,
        iv_rank=iv_rank_val,
        actual_trade=pb_actual_trade,
        high_52w=high_52w,
        dist_52w_pct=dist_52w_pct,
    )

    # Format indicators
    indicator_summary = {
        name: f"{res.value:.2f}"
        for name, res in indicators.items()
        if res.value is not None
    }

    mtf_sma200: dict[str, Any] | None = None
    if include_mtf_sma:
        mtf_analyzer = MultiTimeframeSMA200Analyzer(
            lambda: YahooFinanceProvider(UrllibHTTPClient(timeout_seconds=6.0))
        )
        mtf_sma200 = mtf_analyzer.analyze(
            sym_upper,
            float(snapshot.last_price),
            daily_history=history,
            fetch_remote=not used_cached_daily,
        )

    # Format rules (passed vs failed)
    rules_eval = []
    for rule_name in trend_analysis.passed_rules:
        rules_eval.append({"name": rule_name, "passed": True, "score": 1.0, "max_score": 1.0, "explanation": "Condition met"})
    for rule_name in trend_analysis.failed_rules:
        rules_eval.append({"name": rule_name, "passed": False, "score": 0.0, "max_score": 1.0, "explanation": "Condition unfulfilled"})

    # Format trade legs (combining identical strikes/actions into multiples e.g. Sell 2x)
    legs_data = []
    if trade_est:
        grouped_legs = []
        for leg in trade_est.legs:
            action_val = leg.action.value if hasattr(leg.action, "value") else str(leg.action)
            right_val = leg.right.value if hasattr(leg.right, "value") else str(leg.right)
            action_str = "Buy" if action_val.upper() in {"BUY", "LONG"} else "Sell"
            opt_type_str = "Call" if right_val.upper() in {"CALL", "CE", "C"} else "Put"

            if (
                grouped_legs
                and grouped_legs[-1]["action"] == action_str
                and grouped_legs[-1]["strike"] == leg.strike
                and grouped_legs[-1]["option_type"] == opt_type_str
            ):
                grouped_legs[-1]["quantity"] += 1
            else:
                grouped_legs.append({
                    "action": action_str,
                    "quantity": 1,
                    "strike": leg.strike,
                    "strike_formatted": _format_strike(leg.strike),
                    "option_type": opt_type_str,
                    "delta": getattr(leg, "delta", None),
                    "expiration": trade_est.expiration.strftime("%Y-%m-%d"),
                    "expiration_display": trade_est.expiration.strftime("%d-%b-%Y"),
                    "dte": (trade_est.expiration - date.today()).days,
                })
        
        for item in grouped_legs:
            item["summary"] = f"{item['action']} {item['quantity']}x {sym_upper} {item['expiration_display']} {item['strike_formatted']} {item['option_type']}"
            legs_data.append(item)

    return {
        "symbol": sym_upper,
        "last_price": round(float(snapshot.last_price), 2),
        "high_52w": round(high_52w, 2) if high_52w is not None else None,
        "dist_52w_pct": round(dist_52w_pct, 2) if dist_52w_pct is not None else None,
        "as_of": snapshot.observed_at.strftime("%Y-%m-%d %H:%M:%S"),
        "regime": trend_analysis.regime.value,
        "regime_display": trend_analysis.regime.value.replace("_", " ").title(),
        "trend_score": round(trend_analysis.trend_score.value, 1),
        "fit_score": round(trend_analysis.trend_score.value * 10.0, 1),
        "confidence_grade": "A+" if trend_analysis.trend_score.value >= 9.5 else ("A" if trend_analysis.trend_score.value >= 8.0 else ("B" if trend_analysis.trend_score.value >= 6.0 else "C")),
        "confidence_percentage": round(trend_analysis.trend_score.value * 10.0, 1),
        "vix": round(annualized_vix, 2),
        "vix_source": vix_source,
        "pricing_volatility": round(pricing_vol, 2),
        "pricing_volatility_source": pricing_vol_source,
        "data_source": "cache" if used_cached_daily else "live",
        "risk_gate": {
            "approved": risk_check.approved,
            "book": risk_check.book.value,
            "volatility_tier": risk_check.volatility_tier,
            "max_allowed_trade_loss_pct": risk_check.max_allowed_trade_loss_pct,
            "breaches": list(risk_check.breaches),
            "warnings": list(risk_check.warnings),
        },
        "strategy_type": recommendation.strategy.value,
        "strategy_display": recommendation.strategy.value.replace("_", " ").title(),
        "trade_profile": get_trade_profile(recommendation.strategy.value),
        "trade_category": _get_trade_category(sym_upper, recommendation.strategy.value),
        "recommendation_reason": recommendation.rationale,
        "cash_trade_setup": _compute_cash_trade_setup(
            float(snapshot.last_price),
            indicators,
            trend_analysis.regime.value,
        ),
        "estimated_trade": {
            "legs": legs_data,
            "max_gain": "Unlimited" if (trade_est.strategy == StrategyType.CASH_SWING_LONG) else "Defined Risk / Reward",
            "max_loss": "Unlimited" if trade_est.has_unlimited_loss else "Defined Risk Limit",
            "roc_percentage": trade_est.roc_percentage,
            "margin_required": trade_est.margin_required,
            "stop_loss_price": trade_est.stop_loss_price,
            "take_profit_price": trade_est.take_profit_price,
            "net_delta": trade_est.net_delta,
            "net_gamma": trade_est.net_gamma,
            "net_theta": trade_est.net_theta,
            "net_vega": trade_est.net_vega,
            "net_premium": trade_est.net_premium,
            "credit_to_width_ratio": trade_est.credit_to_width_ratio,
            "breakeven_win_rate": trade_est.breakeven_win_rate,
            "actual_wing_width": trade_est.actual_wing_width,
            "probability_of_profit": trade_est.probability_of_profit,
            "var_95": trade_est.var_95,
            "cvar_95": trade_est.cvar_95,
            "vol_skew_25d": trade_est.vol_skew_25d,
            "backtest_sharpe": trade_est.backtest_sharpe,
            "payoff_points": trade_est.payoff_points,
            "kelly_sizing": {
                "win_probability": trade_est.kelly_sizing.win_probability,
                "payout_ratio": trade_est.kelly_sizing.payout_ratio,
                "half_kelly_fraction": trade_est.kelly_sizing.half_kelly_fraction,
                "recommended_allocation_pct": trade_est.kelly_sizing.recommended_allocation_pct,
                "suggested_lots": trade_est.kelly_sizing.suggested_lots,
                "max_risk_amount": trade_est.kelly_sizing.max_risk_amount,
            } if trade_est and trade_est.kelly_sizing else None,
        } if trade_est else None,
        "ranked_strategies": [
            {
                "strategy_type": stype,
                "strategy_display": stype.replace("_", " ").title(),
                "score": fit.score,
                "grade": fit.grade,
                "rationale": fit.rationale,
                "trade_profile": get_trade_profile(stype),
                "legs_summary": (
                    lambda alt_rec: (
                        lambda alt_trade: (
                            format_short_indian_strategy(
                                "<br> ".join([
                                    f"{'Buy' if (leg.action.value if hasattr(leg.action, 'value') else str(leg.action)).upper() in {'BUY','LONG'} else 'Sell'} 1x {sym_upper} {alt_trade.expiration.strftime('%d-%b-%Y')} {_format_strike(leg.strike)} {'Call' if (leg.right.value if hasattr(leg.right, 'value') else str(leg.right)).upper() in {'CALL','CE','C'} else 'Put'}"
                                    for leg in alt_trade.legs
                                ])
                            ) if (sym_upper.endswith(".NS") or sym_upper.endswith(".BO") or sym_upper.startswith("^NSE") or sym_upper.startswith("^BSE")) else "<br> ".join([
                                f"{'Buy' if (leg.action.value if hasattr(leg.action, 'value') else str(leg.action)).upper() in {'BUY','LONG'} else 'Sell'} 1x {sym_upper} {alt_trade.expiration.strftime('%d-%b-%Y')} {_format_strike(leg.strike)} {'Call' if (leg.right.value if hasattr(leg.right, 'value') else str(leg.right)).upper() in {'CALL','CE','C'} else 'Put'}"
                                for leg in alt_trade.legs
                            ])
                        ) if alt_trade else None
                    )(
                        estimate_trade(
                            symbol=sym_upper,
                            spot_price=float(snapshot.last_price),
                            annualized_vix=annualized_vix,
                            recommendation=alt_rec,
                            vix_source="live",
                            atr14=_atr14_val,
                            ema20=_ema20_val,
                            ema50=_ema50_val,
                            trend_score=trend_analysis.trend_score.value,
                        )
                    )
                )(StrategyRecommendation(strategy=stype, actionable=True, rationale=fit.rationale)),
            }
            for stype, fit in sorted(
                score_all_strategies(
                    trend_analysis,
                    iv_rank=min(100.0, max(0.0, ((annualized_vix - 12.0) / 18.0) * 100.0)),
                    vix=annualized_vix
                ).items(),
                key=lambda item: item[1].score,
                reverse=True
            )
            if fit.score >= 40.0
        ],
        "indicators": indicator_summary,
        "multi_timeframe_sma200": mtf_sma200,
        "rules": rules_eval,
        "news": [
            {
                "title": item.title,
                "publisher": item.publisher,
                "link": item.link,
                "published_at": item.published_at,
                "sentiment": item.sentiment,
            }
            for item in news_articles
        ],
        "playbook_mean_reversion": {
            "status": playbook_signal.status.value,
            "is_triggered": playbook_signal.is_triggered,
            "close_price": playbook_signal.close_price,
            "sma200": playbook_signal.sma200,
            "sma20": playbook_signal.sma20,
            "sma20_slope": playbook_signal.sma20_slope,
            "lower_bb": playbook_signal.lower_bb,
            "upper_bb": playbook_signal.upper_bb,
            "pct_b": playbook_signal.pct_b,
            "rsi2": playbook_signal.rsi2,
            "rsi14": playbook_signal.rsi14,
            "atr14": playbook_signal.atr14,
            "close_above_sma200": playbook_signal.close_above_sma200,
            "close_below_lower_bb": playbook_signal.close_below_lower_bb,
            "rsi2_below_10": playbook_signal.rsi2_below_10,
            "adequate_liquidity": playbook_signal.adequate_liquidity,
            "risk_limits_pass": playbook_signal.risk_limits_pass,
            "target_exit_price": playbook_signal.target_exit_price,
            "stop_loss_spot_price": playbook_signal.stop_loss_spot_price,
            "strategy_name": playbook_signal.strategy_name,
            "suggested_structure": playbook_signal.suggested_structure,
            "actual_trade": playbook_signal.actual_trade or playbook_signal.suggested_structure,
            "target_dte_range": playbook_signal.target_dte_range,
            "target_short_delta": playbook_signal.target_short_delta,
            "exit_rules": playbook_signal.exit_rules,
            "rationale": playbook_signal.rationale,
            "warnings": playbook_signal.warnings,
            "iv_regime": iv_analysis.regime.value,
            "iv_recommendations": iv_analysis.recommended_strategies,
            "iv_guidance": iv_analysis.guidance,
            "high_52w": round(high_52w, 2) if high_52w is not None else None,
            "dist_52w_pct": round(dist_52w_pct, 2) if dist_52w_pct is not None else None,
        },
    }


class OptionIntelligenceHandler(BaseHTTPRequestHandler):
    """HTTP Handler serving static Web UI files and REST API endpoints."""

    web_dir = Path(__file__).parent.parent.parent / "web"

    def log_message(self, format: str, *args: Any) -> None:
        """Silence standard request logging to keep console clean."""
        pass

    def do_GET(self) -> None:
        import sys
        print(f"REQUEST RECEIVED: {self.path}")
        sys.stdout.flush()
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/search":
            query_params = urllib.parse.parse_qs(parsed.query)
            q = query_params.get("q", [""])[0]
            results = TickerSearchProvider.search_tickers(q)
            self._send_json([{"symbol": r.symbol, "name": r.name, "exch": r.exch_disp} for r in results])
            return

        if path == "/api/analyze":
            query = urllib.parse.parse_qs(parsed.query)
            symbol_raw = query.get("symbol", ["SPY"])[0]
            symbol = TickerSearchProvider.resolve_ticker(symbol_raw)
            try:
                result = analyze_symbol(symbol)
                self._send_json(result)
            except Exception as e:
                import sys, traceback
                traceback.print_exc()
                sys.stdout.flush()
                sys.stderr.flush()
                self._send_json({"error": str(e)}, status=400)
            return

        if path == "/api/popular":
            self._send_json({
                "us": ["SPY", "QQQ", "AAPL", "NVDA", "TSLA", "MSFT", "AMZN"],
                "indian": ["NIFTY 50", "BANKNIFTY", "FINNIFTY", "MIDCAPNIFTY", "SENSEX", "TITAN.NS", "SUNPHARMA.NS", "ICICIBANK.NS", "RELIANCE.NS"],
            })
            return

        # Serve static assets from web/ directory
        relative_path = path.lstrip("/")
        if not relative_path:
            relative_path = "index.html"

        file_path = (self.web_dir / relative_path).resolve()
        if not file_path.is_relative_to(self.web_dir.resolve()):
            self._send_json({"error": "Forbidden"}, status=403)
            return
        if file_path.exists() and file_path.is_file():
            self._send_file(file_path)
        else:
            self._send_file(self.web_dir / "index.html")

    def _send_json(self, data: Any, status: int = 200) -> None:
        content = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _send_file(self, file_path: Path) -> None:
        mime_types = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".png": "image/png",
            ".svg": "image/svg+xml",
        }
        content_type = mime_types.get(file_path.suffix.lower(), "application/octet-stream")
        content = file_path.read_bytes()

        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


from socketserver import ThreadingMixIn


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """Multi-threaded HTTP server handling concurrent requests in separate worker threads."""

    daemon_threads = True


def start_web_server(port: int = 8090, host: str = "127.0.0.1") -> None:
    """Launch the option intelligence web server (defaults to localhost)."""
    server_address = (host, port)
    httpd = ThreadedHTTPServer(server_address, OptionIntelligenceHandler)
    print(f"Starting Portfolio Intelligence Web Engine at http://{host}:{port}")
    httpd.serve_forever()
