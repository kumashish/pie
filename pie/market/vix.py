"""VIX index calculation algorithms (Option chain CBOE methodology & Realized Volatility estimator)."""

from collections.abc import Sequence
from dataclasses import dataclass
import math
from pathlib import Path

import polars as pl


@dataclass(frozen=True, slots=True)
class OptionContract:
    """Option contract snapshot for VIX calculation."""

    strike: float
    option_type: str  # "call" or "put"
    bid: float
    ask: float

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0


@dataclass(frozen=True, slots=True)
class VIXCalculationResult:
    """Calculated VIX index result."""

    vix: float
    forward_price: float
    strike_k0: float
    time_to_expiration_years: float
    risk_free_rate: float
    valid: bool
    reason: str | None = None


def calculate_cboe_vix(
    options: Sequence[OptionContract],
    time_to_expiration_years: float,
    risk_free_rate: float,
) -> VIXCalculationResult:
    """
    Calculate the VIX index using the CBOE model/formula from an option chain.

    Formula:
    VIX = 100 * sqrt( (2 / T) * sum( (delta_K_i / K_i^2) * e^(r*T) * Q(K_i) ) - (1 / T) * (F / K_0 - 1)^2 )
    
    where:
    - T: Time to expiration in years
    - r: Risk-free interest rate
    - F: Forward index price derived from min |Call_mid - Put_mid|
    - K_0: Strike price strictly below forward price F
    - Q(K_i): Option mid price (Put if K_i < K_0, Call if K_i > K_0, average of Call & Put at K_0)
    - delta_K_i: Half the distance between adjacent strikes
    """
    if time_to_expiration_years <= 0:
        return VIXCalculationResult(
            vix=0.0,
            forward_price=0.0,
            strike_k0=0.0,
            time_to_expiration_years=time_to_expiration_years,
            risk_free_rate=risk_free_rate,
            valid=False,
            reason="Time to expiration must be positive.",
        )

    if not options:
        return VIXCalculationResult(
            vix=0.0,
            forward_price=0.0,
            strike_k0=0.0,
            time_to_expiration_years=time_to_expiration_years,
            risk_free_rate=risk_free_rate,
            valid=False,
            reason="No options data provided.",
        )

    # Group valid positive-strike, non-crossed quotes by strike
    strikes_map: dict[float, dict[str, OptionContract]] = {}
    for opt in options:
        if opt.strike <= 0.0 or opt.bid < 0.0 or opt.ask < opt.bid or opt.mid <= 0.0:
            continue
        opt_type = opt.option_type.lower()
        if opt_type not in ("call", "put"):
            continue
        strikes_map.setdefault(opt.strike, {})[opt_type] = opt

    sorted_strikes = sorted(strikes_map.keys())
    if not sorted_strikes:
        return VIXCalculationResult(
            vix=0.0,
            forward_price=0.0,
            strike_k0=0.0,
            time_to_expiration_years=time_to_expiration_years,
            risk_free_rate=risk_free_rate,
            valid=False,
            reason="No valid option quotes with positive strikes and valid bid/ask.",
        )

    # Step 1: Determine forward index price F by finding min |Call_mid - Put_mid|
    min_diff = float("inf")
    f_strike: float | None = None
    call_put_diff = 0.0

    for k in sorted_strikes:
        quotes = strikes_map[k]
        if "call" in quotes and "put" in quotes:
            diff = abs(quotes["call"].mid - quotes["put"].mid)
            if diff < min_diff:
                min_diff = diff
                f_strike = k
                call_put_diff = quotes["call"].mid - quotes["put"].mid

    if f_strike is None:
        return VIXCalculationResult(
            vix=0.0,
            forward_price=0.0,
            strike_k0=0.0,
            time_to_expiration_years=time_to_expiration_years,
            risk_free_rate=risk_free_rate,
            valid=False,
            reason="No strike contains both call and put quotes for forward price.",
        )

    t = time_to_expiration_years
    r = risk_free_rate
    ert = math.exp(r * t)
    forward_price = f_strike + ert * call_put_diff

    # Step 2: Determine K_0 (first strike <= F)
    k_0_candidates = [k for k in sorted_strikes if k <= forward_price]
    k_0 = max(k_0_candidates) if k_0_candidates else sorted_strikes[0]

    # Step 3: CBOE two-consecutive-zero-bid truncation walking outward from K_0
    selected_quotes: dict[float, float] = {}
    if k_0 in strikes_map:
        q0 = strikes_map[k_0]
        c0 = q0["call"].mid if "call" in q0 else None
        p0 = q0["put"].mid if "put" in q0 else None
        if c0 is not None and p0 is not None:
            selected_quotes[k_0] = (c0 + p0) / 2.0
        elif c0 is not None:
            selected_quotes[k_0] = c0
        elif p0 is not None:
            selected_quotes[k_0] = p0

    # Walk down puts (K < K_0)
    consec_zero = 0
    for k in reversed([s for s in sorted_strikes if s < k_0]):
        p_opt = strikes_map[k].get("put")
        if p_opt is None:
            continue
        if p_opt.bid <= 0.0:
            consec_zero += 1
            if consec_zero >= 2:
                break
            continue
        consec_zero = 0
        selected_quotes[k] = p_opt.mid

    # Walk up calls (K > K_0)
    consec_zero = 0
    for k in [s for s in sorted_strikes if s > k_0]:
        c_opt = strikes_map[k].get("call")
        if c_opt is None:
            continue
        if c_opt.bid <= 0.0:
            consec_zero += 1
            if consec_zero >= 2:
                break
            continue
        consec_zero = 0
        selected_quotes[k] = c_opt.mid

    kept_strikes = sorted(selected_quotes.keys())
    num_strikes = len(kept_strikes)
    total_sum = 0.0

    for i, k in enumerate(kept_strikes):
        if num_strikes == 1:
            delta_k = 1.0
        elif i == 0:
            delta_k = kept_strikes[1] - kept_strikes[0]
        elif i == num_strikes - 1:
            delta_k = kept_strikes[-1] - kept_strikes[-2]
        else:
            delta_k = (kept_strikes[i + 1] - kept_strikes[i - 1]) / 2.0

        q_k = selected_quotes[k]
        if q_k > 0.0:
            total_sum += (delta_k / (k**2)) * ert * q_k

    # Step 4: Calculate variance sigma^2 and VIX
    variance = (2.0 / t) * total_sum - (1.0 / t) * ((forward_price / k_0 - 1.0) ** 2)

    if variance <= 0:
        return VIXCalculationResult(
            vix=0.0,
            forward_price=forward_price,
            strike_k0=k_0,
            time_to_expiration_years=t,
            risk_free_rate=r,
            valid=False,
            reason="Calculated variance is non-positive.",
        )

    vix = 100.0 * math.sqrt(variance)

    return VIXCalculationResult(
        vix=round(vix, 2),
        forward_price=round(forward_price, 4),
        strike_k0=k_0,
        time_to_expiration_years=t,
        risk_free_rate=r,
        valid=True,
    )


INDEX_OR_BROAD_ETF_SYMBOLS = frozenset({
    "^NSEI",
    "^NSEBANK",
    "NIFTY_FIN_SERVICE.NS",
    "^NSEMDCP50",
    "^BSESN",
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "VTI",
    "VOO",
})

# Sector, thematic, commodity, bond, and crypto ETFs: no corporate earnings
# reports, yet still retain the realized HV30 volatility floor when priced.
NON_EARNINGS_ETF_SYMBOLS = frozenset({
    "XLF",
    "XLE",
    "XLK",
    "XLV",
    "XLI",
    "XLP",
    "XLU",
    "XLY",
    "XLB",
    "XLRE",
    "XLC",
    "SOXX",
    "SOXL",
    "SMH",
    "UVXY",
    "IBIT",
    "FBTC",
    "GLD",
    "SLV",
    "TLT",
    "HYG",
    "EEM",
})


def calculate_realized_vix(
    data: pl.DataFrame,
    window: int = 30,
    annualization_factor: float = 252.0,
) -> float | None:
    """Calculate annualized realized volatility (%) from closing log returns.

    Never fills missing data with 0. Preserves row spacing before ``shift(1)``
    so multi-day gaps do not collapse into fake single-day returns, and excludes
    non-positive, NaN, and infinite values.
    """
    if "close" not in data.columns or data.height < window + 1 or window <= 0:
        return None

    close_col = pl.col("close").cast(pl.Float64, strict=False)
    valid_close = pl.when(close_col.is_finite() & (close_col > 0.0)).then(close_col).otherwise(None)

    log_returns = (
        data.select(valid_close.alias("_close"))
        .with_columns(log_return=(pl.col("_close") / pl.col("_close").shift(1)).log())
        .select(pl.col("log_return").filter(pl.col("log_return").is_finite()))
        .get_column("log_return")
    )

    if log_returns.len() < window:
        return None

    recent_returns = log_returns.tail(window)
    std_dev = recent_returns.std()

    if std_dev is None or not isinstance(std_dev, (int, float)):
        return None
    std_val = float(std_dev)
    if not math.isfinite(std_val) or std_val <= 0.0:
        return None

    realized_vol = std_val * math.sqrt(annualization_factor) * 100.0
    return round(realized_vol, 2)


def resolve_effective_volatility(
    symbol: str,
    history: pl.DataFrame,
    index_vix: float,
    index_vix_source: str,
    *,
    window: int = 30,
) -> tuple[float, str]:
    """Return effective annualized volatility (%) and provenance for option pricing.

    - Benchmark indices & broad ETFs use market index VIX directly.
    - Single stocks use ``max(index_vix, realized_HV30)`` as a conservative floor so
      high-beta equities are never underpriced using flat macro VIX.
    """
    sym = symbol.strip().upper()
    if sym in INDEX_OR_BROAD_ETF_SYMBOLS or sym.startswith("^"):
        return index_vix, index_vix_source

    hv30 = calculate_realized_vix(history, window=window)
    if hv30 is not None and hv30 > index_vix:
        return hv30, f"stock HV{window} ({hv30:.1f}% > {index_vix_source} {index_vix:.1f}%)"
    return index_vix, index_vix_source


def interpolate_cboe_vix_30d(
    near_vix: float,
    near_t_years: float,
    next_vix: float,
    next_t_years: float,
) -> float | None:
    """Interpolate near- and next-term variances to a constant 30-day CBOE VIX."""
    if near_vix <= 0.0 or next_vix <= 0.0 or near_t_years <= 0.0 or next_t_years <= near_t_years:
        return None
    n_30 = 30.0 / 365.0
    var1 = (near_vix / 100.0) ** 2
    var2 = (next_vix / 100.0) ** 2
    term1 = near_t_years * var1 * ((next_t_years - n_30) / (next_t_years - near_t_years))
    term2 = next_t_years * var2 * ((n_30 - near_t_years) / (next_t_years - near_t_years))
    interp_var = (term1 + term2) * (365.0 / 30.0)
    if interp_var <= 0.0 or not math.isfinite(interp_var):
        return None
    return round(100.0 * math.sqrt(interp_var), 2)


def calculate_vix_rank_and_percentile(
    vix_history: Sequence[float],
    current_vix: float | None = None,
    lookback: int = 252,
) -> tuple[float | None, float | None]:
    """Compute true rolling 252-day (IV Rank, IV Percentile) from historical VIX values.

    Returns ``(None, None)`` when history is insufficient or flat (never fabricates 0/50).
    """
    clean = [float(v) for v in vix_history if v is not None and math.isfinite(float(v)) and float(v) > 0.0]
    if len(clean) < 20:
        return None, None
    window = clean[-lookback:]
    cur = float(current_vix) if (current_vix is not None and math.isfinite(current_vix) and current_vix > 0.0) else window[-1]
    v_min = min(window)
    v_max = max(window)
    if v_max <= v_min:
        return None, None
    iv_rank = round(min(100.0, max(0.0, ((cur - v_min) / (v_max - v_min)) * 100.0)), 1)
    below = sum(1 for v in window if v <= cur)
    iv_pct = round((below / len(window)) * 100.0, 1)
    return iv_rank, iv_pct


def infer_vix_symbol(symbol: str) -> str:
    """Map an equity/index symbol strictly to its regional volatility index."""
    sym = symbol.strip().upper()
    is_indian = (
        sym.endswith(".NS")
        or sym.endswith(".BO")
        or sym.startswith("^NSE")
        or sym.startswith("^BSE")
        or "NIFTY" in sym
    )
    return "^INDIAVIX" if is_indian else "^VIX"


def load_vix_history(
    vix_symbol: str,
    storage_dir: Path = Path("data/market"),
) -> list[float]:
    """Load historical daily VIX closes from local CSV cache (never fills nulls with 0)."""
    from pie.market_data.csv_loader import load_cached_market_data

    df = load_cached_market_data(vix_symbol, storage_dir=storage_dir)
    if df is None or "close" not in df.columns or df.height == 0:
        return []
    out: list[float] = []
    for raw in df.get_column("close").to_list():
        if raw is None:
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(val) and val > 0.0:
            out.append(val)
    return out


def compute_vix_change_20d(vix_history: Sequence[float]) -> float | None:
    """Return 20-trading-day VIX percentage change (e.g. ``25.0`` = +25%), else None."""
    clean = [
        float(v)
        for v in vix_history
        if v is not None and math.isfinite(float(v)) and float(v) > 0.0
    ]
    if len(clean) < 21:
        return None
    prev = clean[-21]
    cur = clean[-1]
    if prev <= 0.0:
        return None
    return round(((cur - prev) / prev) * 100.0, 2)


def fetch_live_vix(symbol: str = "^INDIAVIX") -> float | None:
    """
    Fetch the live VIX value directly from market data provider for a given ticker symbol.

    Defaults to "^INDIAVIX" for Indian markets. Returns None if provider fails.
    """
    from pie.providers.yahoo import UrllibHTTPClient, YahooFinanceProvider

    try:
        provider = YahooFinanceProvider(UrllibHTTPClient())
        df = provider.fetch_history(symbol, period="5d", interval="1d")
        if df.height > 0 and "close" in df.columns:
            val = float(df.get_column("close").tail(1).item())
            return round(val, 2)
    except Exception:
        pass
    return None

