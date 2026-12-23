"""Typer command-line interface."""

from datetime import UTC, datetime
from decimal import Decimal
import os
from pathlib import Path
from typing import Annotated

import polars as pl
import typer
from rich.console import Console
from rich.table import Table

from pie.cli.readme import readme_app
from pie.config.loader import load_config
from pie.config.models import TrendWeights
from pie.core.signal_state import SignalStateManager
from pie.market.backtest.engine import TrendBacktester
from pie.market.indicators.engine import IndicatorEngine
from pie.market.indicators.multi_timeframe_sma import MultiTimeframeSMA200Analyzer
from pie.market.strategy import StrategyRecommendation
from pie.market.trade_estimate import EstimatedTrade, TradeLeg, estimate_trade
from pie.market.trend.engine import TrendEngine
from pie.market_data.csv_loader import load_cached_market_data, load_ohlcv_csv, save_market_data
from pie.market_data.exceptions import MarketDataError
from pie.market_data.snapshots import SnapshotBuilder
from pie.providers.yahoo import UrllibHTTPClient, YahooFinanceProvider
from pie.reporting.market import write_market_report
from pie.reporting.snapshot import upsert_snapshot_entry

from pie.market.exit_rules import evaluate_exit_condition
from pie.reporting.notifications import NotificationDispatcher

app = typer.Typer(help="Portfolio Intelligence Engine.", no_args_is_help=True)
app.add_typer(readme_app, name="readme")
console = Console()

MARKET_NAMES = {
    "^NSEI": "NIFTY 50",
    "^NSEBANK": "BANKNIFTY",
    "NIFTY_FIN_SERVICE.NS": "FINNIFTY",
    "^NSEMDCP50": "MIDCAPNIFTY",
    "^BSESN": "SENSEX",
    "SPY": "SPY",
    "QQQ": "QQQ",
}
OPTION_SYMBOL_NAMES = {
    "^NSEI": "NIFTY",
    "^NSEBANK": "BANKNIFTY",
    "NIFTY_FIN_SERVICE.NS": "FINNIFTY",
    "^NSEMDCP50": "MIDCAPNIFTY",
    "^BSESN": "SENSEX",
    "SPY": "SPY",
    "QQQ": "QQQ",
}
REGIME_LABELS = {
    "strong_bull": "🟢 Strong Bull",
    "bull": "🟢 Bull",
    "neutral": "🟡 Neutral",
    "bear": "🔴 Bear",
    "strong_bear": "🔴 Strong Bear",
    "unknown": "⚪ Unknown",
}

VIX_SYMBOLS = {
    "^NSEI": "^INDIAVIX",
    "^NSEBANK": "^INDIAVIX",
    "NIFTY_FIN_SERVICE.NS": "^INDIAVIX",
    "^NSEMDCP50": "^INDIAVIX",
    "^BSESN": "^INDIAVIX",
    "SPY": "^VIX",
    "QQQ": "^VIX",
}
FALLBACK_VIX = {
    "^NSEI": 15.0,
    "^NSEBANK": 15.0,
    "NIFTY_FIN_SERVICE.NS": 15.0,
    "^NSEMDCP50": 15.0,
    "^BSESN": 15.0,
    "SPY": 20.0,
    "QQQ": 20.0,
}


def _format_strike(strike: float) -> str:
    return str(int(strike)) if strike == int(strike) else str(strike)


def format_trade_legs(symbol: str, estimated_trade: EstimatedTrade | None) -> str:
    """Render an estimated trade as option-symbol-style leg lines.

    e.g. "Buy 1x NIFTY 28-Jul-2026 23600 Put<br> Sell 1x NIFTY 28-Jul-2026 23000 Put"
    or Butterfly: "Buy 1x HINDALCO 25-Aug-2026 920 Call<br> Sell 2x HINDALCO 25-Aug-2026 940 Call<br> Buy 1x HINDALCO 25-Aug-2026 970 Call"
    """
    if estimated_trade is None:
        return "No Trade"
    display_symbol = OPTION_SYMBOL_NAMES.get(symbol, symbol)
    clean_symbol = display_symbol.replace(".NS", "").replace(".ns", "").strip()
    expiry = estimated_trade.expiration.strftime("%d-%b-%Y")
    right_suffix = {"put": "Put", "call": "Call"}

    grouped: list[tuple[TradeLeg, int]] = []
    for leg in estimated_trade.legs:
        if (
            grouped
            and grouped[-1][0].action == leg.action
            and grouped[-1][0].right == leg.right
            and grouped[-1][0].strike == leg.strike
        ):
            prev_leg, count = grouped[-1]
            grouped[-1] = (prev_leg, count + 1)
        else:
            grouped.append((leg, 1))

    lines = []
    for leg, count in grouped:
        strike_str = _format_strike(leg.strike)
        right_str = right_suffix[leg.right.value]
        qty_str = f" {count}x" if count > 1 else ""
        lines.append(f"{leg.action.title()}{qty_str} {clean_symbol} {expiry} {strike_str} {right_str}")

    return "<br> ".join(lines)



@app.command("analyze-market")
def analyze_market(
    symbol: str,
    config: Annotated[
        Path | None, typer.Option(help="Optional YAML indicator configuration.")
    ] = None,
    output_dir: Annotated[
        Path, typer.Option(help="Directory for the timestamped text analysis report.")
    ] = Path("reports/market"),
    mtf: Annotated[
        bool, typer.Option("--mtf/--no-mtf", help="Evaluate 200 SMA across 1m-1mo timeframes.")
    ] = True,
    defer_alerts: Annotated[
        bool,
        typer.Option(
            "--defer-alerts",
            help="Queue alerts instead of sending immediately (or set PIE_DEFER_ALERTS=1).",
        ),
    ] = False,
    auto_select: Annotated[
        bool,
        typer.Option(
            "--auto-select",
            help="Evaluate top candidate strategies through RiskPolicy and auto-select the best approved trade.",
        ),
    ] = False,
    min_fit_score: Annotated[
        float,
        typer.Option(
            "--min-fit-score",
            help="Minimum strategy fit score (0-100) required for --auto-select (default 40.0).",
        ),
    ] = 40.0,
    allowed_strategies: Annotated[
        str | None,
        typer.Option(
            "--allowed-strategies",
            help="Optional comma-separated strategy filter for --auto-select (e.g. credit_spread).",
        ),
    ] = None,
    credit_watchlist: Annotated[
        bool,
        typer.Option(
            "--credit-watchlist",
            help="Display non-invasive IVR sleeve & 5-rule credit-spread overlay summary.",
        ),
    ] = False,
) -> None:
    """Fetch market data, persist/append to local CSV cache, and calculate indicators."""
    used_cached_daily = False
    try:
        fetched_data = YahooFinanceProvider(UrllibHTTPClient()).fetch_history(
            symbol,
            period="2y",
            interval="1d",
        )
        data = save_market_data(symbol, fetched_data)
    except MarketDataError as error:
        cached_data = load_cached_market_data(symbol)
        if cached_data is not None and cached_data.height >= 200:
            console.print(
                f"[yellow]Live fetch unavailable for {symbol}. Reusing local cached data ({cached_data.height} rows).[/yellow]"
            )
            data = cached_data
            used_cached_daily = True
        else:
            console.print(f"Unable to analyze {symbol}: {error}", style="red")
            raise typer.Exit(code=1) from error
    application_config = load_config(config) if config is not None else None
    configurations = application_config.indicators if application_config is not None else []
    engine = (
        IndicatorEngine.from_config(configurations) if configurations else IndicatorEngine.default()
    )
    results = engine.calculate(data)
    snapshots = SnapshotBuilder().build(symbol, data)
    snapshot = snapshots[-1]
    trend = TrendEngine.from_weights(
        application_config.trend.weights.as_mapping()
        if application_config is not None
        else TrendWeights().as_mapping()
    ).analyze(snapshot, results, data)
    from pie.market.analysis import analyze_symbol_core, auto_select_best_trade
    from pie.providers.earnings import (
        CompositeEarningsCalendarProvider,
        StaticEarningsCalendarProvider,
    )
    from pie.providers.option_chain import fetch_option_chain

    vix, vix_source = _fetch_vix(symbol)
    app_weights = (
        application_config.trend.weights if application_config is not None else TrendWeights()
    )
    live_chain = None if used_cached_daily else fetch_option_chain(symbol)
    earnings_provider = (
        StaticEarningsCalendarProvider()
        if used_cached_daily
        else CompositeEarningsCalendarProvider()
    )
    earnings_ev = earnings_provider.fetch_next_earnings(symbol)
    if auto_select:
        from pie.market.strategy import StrategyType as _StrategyType

        parsed_allowed: frozenset[_StrategyType] | None = None
        if allowed_strategies:
            tokens = [t.strip().lower() for t in allowed_strategies.split(",") if t.strip()]
            parsed_allowed = frozenset(_StrategyType(t) for t in tokens)
        auto_res = auto_select_best_trade(
            symbol,
            snapshot,
            data,
            index_vix=vix,
            index_vix_source=vix_source,
            indicator_engine=engine,
            weights=app_weights,
            option_chain=live_chain,
            earnings_event=earnings_ev,
            min_fit_score=min_fit_score,
            allowed_strategies=parsed_allowed,
        )
        core = auto_res.selected
        cand_table = Table(title=f"Auto-Select Candidates — {symbol}")
        for col in ("Strategy", "Expiry", "Fit", "Composite", "C/W", "Approved", "Reason / Breaches"):
            cand_table.add_column(col)
        for ev in auto_res.candidates:
            exp_s = ev.estimated_trade.expiration.isoformat() if ev.estimated_trade else "-"
            cw_s = (
                f"{ev.estimated_trade.credit_to_width_ratio:.3f}"
                if (ev.estimated_trade and ev.estimated_trade.credit_to_width_ratio is not None)
                else "-"
            )
            detail = (
                "; ".join(ev.notes) if ev.notes else "OK"
            ) if ev.risk_check.approved else "; ".join(ev.risk_check.breaches)
            cand_table.add_row(
                ev.strategy.value,
                exp_s,
                f"{ev.fit_score:.1f}",
                f"{ev.composite_score:.1f}",
                cw_s,
                "YES" if ev.risk_check.approved else "NO",
                detail,
            )
        console.print(cand_table)
        console.print(f"[bold]{auto_res.selection_reason}[/bold]")
    else:
        core = analyze_symbol_core(
            symbol,
            snapshot,
            data,
            index_vix=vix,
            index_vix_source=vix_source,
            indicator_engine=engine,
            weights=app_weights,
            option_chain=live_chain,
            earnings_event=earnings_ev,
            min_fit_score=min_fit_score,
        )
    trend = core.trend
    recommendation = core.recommendation
    estimated_trade = core.estimated_trade
    if credit_watchlist:
        from pie.market.credit_overlay import evaluate_credit_spread_candidate

        cs_item = evaluate_credit_spread_candidate(
            core,
            option_chain=live_chain,
            earnings_event=earnings_ev,
        )
        console.print(f"[cyan]IVR Sleeve:[/cyan] {cs_item.sleeve.rationale}")
        cs_cw = (
            f"{cs_item.trade.credit_to_width_ratio:.3f}"
            if (cs_item.trade and cs_item.trade.credit_to_width_ratio is not None)
            else "N/A"
        )
        status_txt = (
            "PASS (all 5 market rules)"
            if cs_item.market_rules_pass
            else f"SKIP ({'; '.join(cs_item.notes)})"
        )
        console.print(
            f"[cyan]Credit Watchlist ({symbol}):[/cyan] {status_txt} | C/W={cs_cw} | "
            f"TP50%={cs_item.tp_50_btc} | SL2x={cs_item.sl_2x_btc} | "
            f"Review={cs_item.review_date.isoformat() if cs_item.review_date else '-'}"
        )
    _ema20_key = next((k for k in results if k.upper() in ("EMA20", "EMA(20)")), None)
    _ema20_raw = results[_ema20_key].value if _ema20_key else None
    _ema20_val = float(_ema20_raw) if _ema20_raw is not None else None
    mtf_sma200 = None
    if mtf:
        mtf_sma200 = MultiTimeframeSMA200Analyzer(
            lambda: YahooFinanceProvider(UrllibHTTPClient(timeout_seconds=6.0))
        ).analyze(
            symbol,
            float(snapshot.last_price),
            daily_history=data,
            fetch_remote=not used_cached_daily,
        )
    report_path = write_market_report(
        output_dir,
        snapshot,
        results,
        trend,
        recommendation,
        estimated_trade,
        mtf_sma200=mtf_sma200,
    )
    generated_at = datetime.now(UTC)
    prev_state = SignalStateManager().load_state(symbol)
    prev_regime = prev_state.last_regime if prev_state else trend.regime.value
    prev_strategy = prev_state.last_strategy if prev_state else recommendation.strategy.value

    state, status = SignalStateManager().update_state(
        symbol=symbol,
        strategy=recommendation.strategy.value,
        regime=trend.regime.value,
    )

    # Evaluate quantitative exit rules for active trade
    should_exit = False
    exit_reason = ""
    if estimated_trade is not None:
        should_exit, exit_reason = evaluate_exit_condition(
            symbol=symbol,
            spot_price=float(snapshot.last_price),
            expiration=estimated_trade.expiration.isoformat(),
            current_regime=trend.regime.value,
            current_score=trend.trend_score.value,
            previous_regime=prev_regime,
            previous_strategy=prev_strategy,
            estimated_trade=estimated_trade,
            current_time=generated_at,
            ema20=_ema20_val,
        )

    if should_exit:
        signal_label = exit_reason
    elif not recommendation.actionable:
        signal_label = "Hold"
    elif status in {"NEW", "CHANGED"}:
        signal_label = "New"
    else:
        signal_label = "Active"

    best_score = float(recommendation.fit_scores.get(recommendation.strategy.value, 0.0))
    market_row = {
        "symbol": symbol,
        "market": MARKET_NAMES.get(symbol, symbol),
        "last_updated": generated_at.isoformat(),
        "trend": REGIME_LABELS.get(trend.regime.value, trend.regime.value),
        "strategy": format_trade_legs(symbol, estimated_trade),
        "strategy_type": recommendation.strategy.value,
        "fit_score": best_score,
        "signal": signal_label,
        "signal_since": state.trend_started_at.isoformat(),
    }
    upsert_snapshot_entry(Path("reports/market/snapshot.json"), market_row)

    # Dispatch or queue real-time Telegram alert if signal is NEW or an EXIT/REVIEW trigger
    if signal_label == "New" or should_exit:
        should_defer = defer_alerts or os.environ.get("PIE_DEFER_ALERTS", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        dispatcher = NotificationDispatcher()
        if should_defer:
            dispatcher.queue_high_conviction_alert(market_row, is_exit=should_exit)
        else:
            dispatcher.dispatch_high_conviction_alert(market_row)
    table = Table(title=f"Market Snapshot: {symbol}")
    table.add_column("Indicator")
    table.add_column("Value", justify="right")
    table.add_row("Last Price", f"{float(snapshot.last_price):,.2f}")
    for result in results.values():
        value = f"{result.value:,.2f}" if result.valid and result.value is not None else "N/A"
        table.add_row(result.name, value)
    console.print(table)
    if mtf_sma200 is not None:
        mtf_table = Table(
            title=f"Multi-Timeframe 200 SMA Matrix: {symbol} ({mtf_sma200['session_basis']})"
        )
        mtf_table.add_column("Timeframe")
        mtf_table.add_column("200 SMA Lookback")
        mtf_table.add_column("Trading Horizon")
        mtf_table.add_column("200 SMA", justify="right")
        mtf_table.add_column("Vs Price", justify="right")
        mtf_table.add_column("Signal")
        for row in mtf_sma200["timeframes"]:
            sma_str = f"{row['sma200']:,.2f}" if row["sma200"] is not None else "N/A"
            dist_str = f"{row['distance_pct']:+.2f}%" if row["distance_pct"] is not None else "N/A"
            sig_str = (
                f"{row['position']} ({row['status']})"
                if row["sma200"] is not None
                else "Insufficient Data"
            )
            mtf_table.add_row(
                row["label"],
                row["lookback"],
                row["horizon"],
                sma_str,
                dist_str,
                sig_str,
            )
        console.print(mtf_table)
        console.print(
            f"MTF 200 SMA Alignment: {mtf_sma200['alignment_label']} "
            f"({mtf_sma200['bullish_count']}/{mtf_sma200['available_count']} Bullish | "
            f"Intraday: {mtf_sma200['intraday_bias']} | Positional: {mtf_sma200['positional_bias']})"
        )
    console.print(f"Market Regime: {trend.regime.replace('_', ' ').title()}")
    console.print(f"Trend Score: {trend.trend_score.value:.1f}")
    console.print(f"Confidence: {trend.confidence.value:.0%} [Grade: {trend.confidence.grade}]")
    console.print(trend.explanation)
    console.print(f"Recommendation: {recommendation.strategy.replace('_', ' ').title()}")
    if estimated_trade is not None:
        console.print(f"Suggested expiry: {estimated_trade.expiration.isoformat()}")
    console.print(f"Report saved: {report_path}")


@app.command("backtest-market")
def backtest_market(
    symbol: str,
    config: Annotated[
        Path | None, typer.Option(help="Optional YAML indicator and trend configuration.")
    ] = None,
    data_path: Annotated[
        Path | None, typer.Option(help="Optional local Date/Open/High/Low/Close/Volume CSV file.")
    ] = None,
) -> None:
    """Backtest directional trend signals against historical index returns."""
    if data_path is not None:
        data = load_ohlcv_csv(data_path)
    else:
        try:
            data = YahooFinanceProvider(UrllibHTTPClient()).fetch_history(
                symbol,
                period="5y",
                interval="1d",
            )
        except MarketDataError as error:
            console.print(f"Unable to backtest {symbol}: {error}", style="red")
            raise typer.Exit(code=1) from error
    application_config = load_config(config) if config is not None else None
    configurations = application_config.indicators if application_config is not None else []
    indicator_engine = (
        IndicatorEngine.from_config(configurations) if configurations else IndicatorEngine.default()
    )
    weights = (
        application_config.trend.weights.as_mapping()
        if application_config is not None
        else TrendWeights().as_mapping()
    )
    report = TrendBacktester(indicator_engine, TrendEngine.from_weights(weights)).run(symbol, data)
    table = Table(title=f"Trend Signal Backtest: {symbol}")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Closed signals", str(len(report.trades)))
    table.add_row("Win rate", f"{report.win_rate:.1%}")
    table.add_row("Average move", f"{report.average_return_percent:.2f}%")
    table.add_row("Cumulative return", f"{report.cumulative_return_percent:.2f}%")
    table.add_row("Maximum drawdown", f"{report.maximum_drawdown_percent:.2f}%")
    console.print(table)
    for assumption in report.assumptions:
        console.print(f"- {assumption}")


@app.command()
def portfolio(account_id: str) -> None:
    """Placeholder command for inspecting a portfolio."""
    console.print(f"Portfolio inspection for {account_id} is not implemented yet.")


@app.command()
def recommend(account_id: str) -> None:
    """Placeholder command for producing a recommendation."""
    console.print(f"Recommendation generation for {account_id} is not implemented yet.")


@app.command("config-check")
def config_check(path: Path) -> None:
    """Validate a configuration file."""
    load_config(path)
    console.print(f"Configuration is valid: {path}")


@app.command("serve")
def serve(
    port: int = typer.Option(8090, "--port", "-p", help="Port to run the web UI server on."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open browser automatically."),
) -> None:
    """Launch the interactive web UI dashboard server."""
    import webbrowser
    from pie.web.server import start_web_server

    url = f"http://localhost:{port}"
    console.print(f"[bold green]Starting Portfolio Intelligence Web Engine at {url}[/bold green]")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    start_web_server(port=port)


@app.command("dispatch-alerts")
def dispatch_alerts(
    queue_path: Annotated[
        Path | None, typer.Option(help="Path to the queued alerts JSON file.")
    ] = None,
    max_messages: Annotated[
        int, typer.Option(help="Maximum number of Telegram alert messages to send.")
    ] = 3,
) -> None:
    """Flush queued high-conviction alerts, sending at most max_messages top-ranked alerts."""
    dispatched = NotificationDispatcher(max_telegram_messages=max_messages).flush_queued_alerts(
        queue_path=queue_path,
        max_messages=max_messages,
    )
    console.print(f"Dispatched {len(dispatched)} high-conviction alert(s).")


def main() -> None:
    """Run the CLI application."""
    app()


def _calculate_iv_rank(data: pl.DataFrame, vix: float) -> float:
    """Calculate stock volatility rank from rolling Historical Volatility (HV) percentile combined with VIX."""
    vix_rank = min(100.0, max(0.0, ((vix - 12.0) / (30.0 - 12.0)) * 100.0))
    if "close" not in data.columns or data.height < 30:
        return vix_rank
    try:
        close = data.get_column("close")
        returns = (close / close.shift(1)).log()
        hv20 = (returns.rolling_std(window_size=20) * (252.0 ** 0.5)).drop_nulls()
        if hv20.is_empty():
            return vix_rank
        current_hv = float(hv20.tail(1).item())
        min_hv = float(hv20.min())
        max_hv = float(hv20.max())
        hv_rank = min(100.0, max(0.0, ((current_hv - min_hv) / (max_hv - min_hv + 1e-6)) * 100.0))
        return round(hv_rank * 0.65 + vix_rank * 0.35, 1)
    except Exception:
        return vix_rank


def _fetch_vix(symbol: str) -> tuple[float, str]:
    """Fetch live VIX value or fallback assumption for a given symbol."""
    vix_symbol = VIX_SYMBOLS.get(symbol, "^VIX")
    try:
        vix_data = YahooFinanceProvider(UrllibHTTPClient()).fetch_history(
            vix_symbol,
            period="5d",
            interval="1d",
        )
        vix = float(vix_data.get_column("close").tail(1).item())
        return vix, f"live {vix_symbol}"
    except (IndexError, MarketDataError, TypeError, ValueError):
        return FALLBACK_VIX.get(symbol, 20.0), "fallback assumption"


def _estimate_trade(
    symbol: str, spot_price: Decimal, recommendation: StrategyRecommendation
) -> EstimatedTrade | None:
    if not recommendation.actionable:
        return None
    vix, vix_source = _fetch_vix(symbol)
    return estimate_trade(symbol, float(spot_price), vix, recommendation, vix_source)
