"""Multi-timeframe 200 SMA lookback, resampling, and alignment analysis."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

import polars as pl
import structlog

from pie.market.indicators.sma import SMA
from pie.market_data.exceptions import MarketDataError
from pie.providers.interfaces import MarketDataProvider

logger = structlog.get_logger(__name__)

INDIAN_SESSION_MINUTES = 375  # 6 hours 15 minutes (09:15 - 15:30 IST)
US_SESSION_MINUTES = 390      # 6 hours 30 minutes (09:30 - 16:00 EST)
SMA_PERIOD = 200


@dataclass(frozen=True, slots=True)
class TimeframeSpec:
    """Definition of a chart timeframe and its resampling / fetch source."""

    code: str
    label: str
    category: str  # "intraday" or "positional"
    minutes_per_bar: int | None
    base_interval: str
    fetch_period: str
    resample_every: str | None
    india_lookback: str
    india_horizon: str


TIMEFRAME_SPECS: tuple[TimeframeSpec, ...] = (
    TimeframeSpec("1m", "1 minute", "intraday", 1, "1m", "7d", None, "3h 20m", "Half a session"),
    TimeframeSpec("2m", "2 minutes", "intraday", 2, "1m", "7d", "2m", "6h 40m", "~1 day"),
    TimeframeSpec("3m", "3 minutes", "intraday", 3, "1m", "7d", "3m", "10 hours", "~1.6 days"),
    TimeframeSpec("4m", "4 minutes", "intraday", 4, "1m", "7d", "4m", "13h 20m", "~2.1 days"),
    TimeframeSpec("5m", "5 minutes", "intraday", 5, "5m", "1mo", None, "16h 40m", "~2.7 days"),
    TimeframeSpec(
        "10m", "10 minutes", "intraday", 10, "5m", "1mo", "10m", "33h 20m", "~5.3 days"
    ),
    TimeframeSpec("15m", "15 minutes", "intraday", 15, "15m", "60d", None, "50 hours", "8 days"),
    TimeframeSpec(
        "30m", "30 minutes", "intraday", 30, "15m", "60d", "30m", "100 hours", "~16 days"
    ),
    TimeframeSpec("1h", "1 hour", "intraday", 60, "1h", "730d", None, "200 hours", "~32 days"),
    TimeframeSpec("2h", "2 hours", "intraday", 120, "1h", "730d", "2h", "400 hours", "~64 days"),
    TimeframeSpec("4h", "4 hours", "intraday", 240, "1h", "730d", "4h", "800 hours", "~128 days"),
    TimeframeSpec(
        "1d", "1 day", "positional", None, "1d", "2y", None, "200 sessions", "~9.5 months"
    ),
    TimeframeSpec(
        "1wk", "1 week", "positional", None, "1wk", "5y", None, "200 weeks", "~3.8 years"
    ),
    TimeframeSpec(
        "1mo", "1 month", "positional", None, "1mo", "max", None, "200 months", "~16.7 years"
    ),
)

# Unique base fetches needed alongside the already-fetched 1d history
BASE_FETCH_SPECS: tuple[tuple[str, str], ...] = (
    ("1m", "7d"),
    ("5m", "1mo"),
    ("15m", "60d"),
    ("1h", "730d"),
    ("1wk", "5y"),
    ("1mo", "max"),
)


def is_indian_symbol(symbol: str) -> bool:
    """Return True when the symbol belongs to Indian markets (NSE/BSE)."""
    sym = symbol.strip().upper()
    return (
        sym.endswith(".NS")
        or sym.endswith(".BO")
        or sym.startswith("^NSE")
        or sym.startswith("^BSE")
        or "NIFTY" in sym
    )


def _format_duration_minutes(total_minutes: int) -> str:
    """Format an integer minute count into a concise hours/minutes label."""
    hours, minutes = divmod(total_minutes, 60)
    if minutes == 0:
        return f"{hours} hours"
    return f"{hours}h {minutes}m"


def format_lookback_and_horizon(spec: TimeframeSpec, *, is_india: bool) -> tuple[str, str]:
    """Return (lookback, trading_horizon) strings calibrated to market session hours."""
    if is_india:
        return spec.india_lookback, spec.india_horizon

    if spec.minutes_per_bar is None:
        return spec.india_lookback, spec.india_horizon

    total_minutes = SMA_PERIOD * spec.minutes_per_bar
    lookback = _format_duration_minutes(total_minutes)
    days = total_minutes / US_SESSION_MINUTES
    if abs(days - 0.5) < 0.05:
        horizon = "Half a session"
    elif abs(days - round(days)) < 0.03:
        rounded = round(days)
        horizon = "1 day" if rounded == 1 else f"{rounded} days"
    else:
        horizon = f"~{days:.1f} days"
    return lookback, horizon


def _session_offset_for_every(every: str, *, is_india: bool) -> str | None:
    """Return exchange session-open offset for intraday dynamic resampling."""
    if every in {"1d", "1w", "1mo"}:
        return None
    # NSE opens 09:15 IST (offset 15m from hour boundary); US opens 09:30 ET (offset 30m)
    if every in {"10m", "30m", "1h", "2h", "4h"}:
        return "15m" if is_india else "30m"
    return None


def resample_ohlcv(data: pl.DataFrame, every: str, *, is_india: bool = False) -> pl.DataFrame:
    """Resample canonical OHLCV bars aligned to exchange session open without zero-filling."""
    if data.is_empty() or "timestamp" not in data.columns:
        return pl.DataFrame()

    frame = data
    if frame.schema["timestamp"] == pl.Utf8:
        frame = frame.with_columns(pl.col("timestamp").str.strptime(pl.Datetime, strict=False))

    frame = (
        frame.drop_nulls(subset=["timestamp", "open", "high", "low", "close"])
        .filter(
            (pl.col("open") > 0)
            & (pl.col("high") > 0)
            & (pl.col("low") > 0)
            & (pl.col("close") > 0)
        )
        .sort("timestamp")
    )
    if frame.is_empty():
        return frame

    aggs = [
        pl.col("open").first().alias("open"),
        pl.col("high").max().alias("high"),
        pl.col("low").min().alias("low"),
        pl.col("close").last().alias("close"),
    ]
    if "volume" in frame.columns:
        # Preserve null volume when all bars in the bucket are null (no zero-fill)
        aggs.append(
            pl.when(pl.col("volume").count() > 0)
            .then(pl.col("volume").sum())
            .otherwise(None)
            .alias("volume")
        )

    offset = _session_offset_for_every(every, is_india=is_india)
    grouped = (
        frame.group_by_dynamic("timestamp", every=every, offset=offset)
        if offset is not None
        else frame.group_by_dynamic("timestamp", every=every)
    )
    return (
        grouped.agg(aggs)
        .drop_nulls(subset=["open", "high", "low", "close"])
        .sort("timestamp")
    )


def _evaluate_timeframe_frame(
    spec: TimeframeSpec,
    frame: pl.DataFrame | None,
    spot_price: float,
    *,
    is_india: bool,
    source: str,
) -> dict[str, Any]:
    """Evaluate 200 SMA and price position on a single timeframe DataFrame."""
    lookback, horizon = format_lookback_and_horizon(spec, is_india=is_india)
    bars_available = frame.height if frame is not None else 0

    sma200_val: float | None = None
    slope_val: float | None = None
    distance_pct: float | None = None
    position = "Unavailable"
    status = "Insufficient Data"

    if frame is not None and bars_available >= SMA_PERIOD:
        result = SMA(SMA_PERIOD).calculate(frame)
        if result.valid and result.value is not None and result.value > 0:
            sma200_val = round(float(result.value), 2)
            raw_slope = result.metadata.get("slope_5d")
            if isinstance(raw_slope, (int, float)):
                slope_val = round(float(raw_slope), 3)
            if spot_price > 0:
                distance_pct = round(((spot_price - sma200_val) / sma200_val) * 100.0, 2)
                if spot_price >= sma200_val:
                    position = "Above"
                    status = "Bullish"
                else:
                    position = "Below"
                    status = "Bearish"

    return {
        "timeframe": spec.code,
        "label": spec.label,
        "category": spec.category,
        "lookback": lookback,
        "horizon": horizon,
        "sma200": sma200_val,
        "slope_5_bars_pct": slope_val,
        "distance_pct": distance_pct,
        "position": position,
        "status": status,
        "bars_available": bars_available,
        "bars_required": SMA_PERIOD,
        "source": source if sma200_val is not None else "unavailable",
    }


def _summarize_rows(rows: list[dict[str, Any]], *, symbol: str, is_india: bool) -> dict[str, Any]:
    """Aggregate alignment statistics across all evaluated timeframes."""
    available = [row for row in rows if row["sma200"] is not None]
    bullish = [row for row in available if row["status"] == "Bullish"]
    bearish = [row for row in available if row["status"] == "Bearish"]

    intraday_avail = [row for row in available if row["category"] == "intraday"]
    intraday_bull = [row for row in intraday_avail if row["status"] == "Bullish"]

    pos_avail = [row for row in available if row["category"] == "positional"]
    pos_bull = [row for row in pos_avail if row["status"] == "Bullish"]

    # Hierarchical weighting: positional (1d/1wk/1mo) and intraday each contribute 50%
    # when both are available, preventing 11 correlated intraday bars from drowning out 3 positional bars.
    if intraday_avail and pos_avail:
        intraday_ratio = len(intraday_bull) / len(intraday_avail)
        pos_ratio = len(pos_bull) / len(pos_avail)
        alignment_pct: float | None = round(((intraday_ratio * 0.5) + (pos_ratio * 0.5)) * 100.0, 1)
    elif available:
        alignment_pct = round((len(bullish) / len(available)) * 100.0, 1)
    else:
        alignment_pct = None

    if alignment_pct is None:
        alignment_label = "Insufficient Data"
    elif alignment_pct >= 80.0:
        alignment_label = "Strong Bullish Alignment"
    elif alignment_pct >= 60.0:
        alignment_label = "Bullish Bias"
    elif alignment_pct >= 40.0:
        alignment_label = "Mixed / Transitional"
    elif alignment_pct >= 20.0:
        alignment_label = "Bearish Bias"
    else:
        alignment_label = "Strong Bearish Alignment"

    def _bias_label(bull_list: list[dict[str, Any]], avail_list: list[dict[str, Any]]) -> str:
        if not avail_list:
            return "Unavailable"
        ratio = len(bull_list) / len(avail_list)
        if ratio >= 0.65:
            return f"Bullish ({len(bull_list)}/{len(avail_list)})"
        if ratio <= 0.35:
            return f"Bearish ({len(bull_list)}/{len(avail_list)})"
        return f"Mixed ({len(bull_list)}/{len(avail_list)})"

    session_basis = (
        "NSE/BSE (6h 15m/day)" if is_india else "NYSE/NASDAQ (6h 30m/day)"
    )

    return {
        "symbol": symbol,
        "session_basis": session_basis,
        "session_minutes": INDIAN_SESSION_MINUTES if is_india else US_SESSION_MINUTES,
        "sma_period": SMA_PERIOD,
        "bullish_count": len(bullish),
        "bearish_count": len(bearish),
        "available_count": len(available),
        "total_count": len(rows),
        "alignment_pct": alignment_pct,
        "alignment_label": alignment_label,
        "intraday_bias": _bias_label(intraday_bull, intraday_avail),
        "positional_bias": _bias_label(pos_bull, pos_avail),
        "timeframes": rows,
    }


def build_mtf_sma200_from_daily(
    symbol: str,
    spot_price: float,
    daily_history: pl.DataFrame | None = None,
    *,
    daily_sma200: float | None = None,
    daily_slope_5d: float | None = None,
) -> dict[str, Any]:
    """Build the 14-timeframe 200 SMA matrix using only daily data (offline/fallback mode)."""
    is_india = is_indian_symbol(symbol)
    rows: list[dict[str, Any]] = []
    for spec in TIMEFRAME_SPECS:
        if spec.code == "1d":
            if daily_history is not None and daily_history.height >= SMA_PERIOD:
                rows.append(
                    _evaluate_timeframe_frame(
                        spec,
                        daily_history,
                        spot_price,
                        is_india=is_india,
                        source="cached",
                    )
                )
            elif daily_sma200 is not None and daily_sma200 > 0 and spot_price > 0:
                lookback, horizon = format_lookback_and_horizon(spec, is_india=is_india)
                distance_pct = round(((spot_price - daily_sma200) / daily_sma200) * 100.0, 2)
                is_above = spot_price >= daily_sma200
                rows.append(
                    {
                        "timeframe": spec.code,
                        "label": spec.label,
                        "category": spec.category,
                        "lookback": lookback,
                        "horizon": horizon,
                        "sma200": round(float(daily_sma200), 2),
                        "slope_5_bars_pct": daily_slope_5d,
                        "distance_pct": distance_pct,
                        "position": "Above" if is_above else "Below",
                        "status": "Bullish" if is_above else "Bearish",
                        "bars_available": SMA_PERIOD,
                        "bars_required": SMA_PERIOD,
                        "source": "cached",
                    }
                )
            else:
                rows.append(
                    _evaluate_timeframe_frame(
                        spec, None, spot_price, is_india=is_india, source="unavailable"
                    )
                )
        else:
            rows.append(
                _evaluate_timeframe_frame(
                    spec, None, spot_price, is_india=is_india, source="unavailable"
                )
            )
    return _summarize_rows(rows, symbol=symbol, is_india=is_india)


class MultiTimeframeSMA200Analyzer:
    """Fetch, resample, and evaluate 200 SMA across all 14 intraday & positional timeframes."""

    def __init__(self, provider_factory: Callable[[], MarketDataProvider]) -> None:
        self._provider_factory = provider_factory

    def analyze(
        self,
        symbol: str,
        spot_price: float,
        *,
        daily_history: pl.DataFrame | None = None,
        fetch_remote: bool = True,
    ) -> dict[str, Any]:
        """Compute the 14-timeframe 200 SMA matrix for a symbol."""
        is_india = is_indian_symbol(symbol)
        base_frames: dict[str, pl.DataFrame] = {}
        if daily_history is not None and not daily_history.is_empty():
            base_frames["1d"] = daily_history

        if fetch_remote:
            def _fetch(interval: str, period: str) -> tuple[str, pl.DataFrame | None]:
                try:
                    provider = self._provider_factory()
                    df = provider.fetch_history(symbol, period=period, interval=interval)
                    return interval, df
                except (MarketDataError, Exception) as exc:
                    logger.debug(
                        "mtf_sma_fetch_skipped",
                        symbol=symbol,
                        interval=interval,
                        reason=str(exc),
                    )
                    return interval, None

            with ThreadPoolExecutor(max_workers=4) as executor:
                futures = [
                    executor.submit(_fetch, interval, period)
                    for interval, period in BASE_FETCH_SPECS
                ]
                for future in as_completed(futures):
                    interval, df = future.result()
                    if df is not None and not df.is_empty():
                        base_frames[interval] = df

        # Fallback: derive weekly/monthly from daily_history if remote fetch unavailable
        if "1d" in base_frames:
            if "1wk" not in base_frames:
                wk = resample_ohlcv(base_frames["1d"], "1w", is_india=is_india)
                if not wk.is_empty():
                    base_frames["1wk"] = wk
            if "1mo" not in base_frames:
                mo = resample_ohlcv(base_frames["1d"], "1mo", is_india=is_india)
                if not mo.is_empty():
                    base_frames["1mo"] = mo

        rows: list[dict[str, Any]] = []
        resampled_cache: dict[tuple[str, str], pl.DataFrame] = {}

        for spec in TIMEFRAME_SPECS:
            base_df = base_frames.get(spec.base_interval)
            if base_df is None or base_df.is_empty():
                rows.append(
                    _evaluate_timeframe_frame(
                        spec, None, spot_price, is_india=is_india, source="unavailable"
                    )
                )
                continue

            if spec.resample_every:
                cache_key = (spec.base_interval, spec.resample_every)
                if cache_key not in resampled_cache:
                    resampled_cache[cache_key] = resample_ohlcv(
                        base_df, spec.resample_every, is_india=is_india
                    )
                target_df = resampled_cache[cache_key]
                source = "resampled"
            else:
                target_df = base_df
                source = "cached" if (spec.code == "1d" and not fetch_remote) else "live"

            rows.append(
                _evaluate_timeframe_frame(
                    spec,
                    target_df,
                    spot_price,
                    is_india=is_india,
                    source=source,
                )
            )

        return _summarize_rows(rows, symbol=symbol, is_india=is_india)
