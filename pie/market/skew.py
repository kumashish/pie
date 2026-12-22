"""Implied Volatility Skew & Smile Optimizer Engine.

Supports exact 25-Delta Put/Call IV skew from live option-chain quotes
(``calculate_option_chain_skew``) as well as a clearly labeled oscillator-based
fallback proxy (``calculate_volatility_skew``) for offline research without chains.
"""

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from pie.market.greeks import calculate_greeks, default_risk_free_rate

if TYPE_CHECKING:
    from pie.providers.option_chain import OptionChainSnapshot


@dataclass(frozen=True, slots=True)
class VolatilitySkewAnalysis:
    """Analysis of options volatility skew and strike placement optimization."""

    skew_25_delta: float | None
    skew_regime: str
    optimal_short_strike_offset_pct: float
    skew_adjustment_rationale: str
    source: str = "oscillator_proxy"
    valid: bool = True
    put_25d_iv: float | None = None
    call_25d_iv: float | None = None


def _interpolate_iv_at_delta(
    points: list[tuple[float, float]],
    target_abs_delta: float = 0.25,
) -> float | None:
    """Linearly interpolate IV (%) at ``target_abs_delta`` from ``(|delta|, iv_pct)`` pairs."""
    if not points:
        return None
    pts = sorted(points, key=lambda p: p[0])
    # Exact match
    for d, iv in pts:
        if abs(d - target_abs_delta) < 1e-4:
            return round(iv, 2)
    # Find bracketing pair
    below = [p for p in pts if p[0] < target_abs_delta]
    above = [p for p in pts if p[0] > target_abs_delta]
    if below and above:
        d0, iv0 = below[-1]
        d1, iv1 = above[0]
        if d1 > d0:
            w = (target_abs_delta - d0) / (d1 - d0)
            return round(iv0 + w * (iv1 - iv0), 2)
    # Fallback only if a quote sits within 0.05 delta of 0.25 (never extrapolate wildly)
    nearest_d, nearest_iv = min(pts, key=lambda p: abs(p[0] - target_abs_delta))
    if abs(nearest_d - target_abs_delta) <= 0.05:
        return round(nearest_iv, 2)
    return None


def _classify_skew(
    skew_val: float,
    source_label: str,
) -> tuple[str, float, str]:
    if skew_val > 2.0:
        return (
            "Heavy Downside Put Skew",
            0.03,
            f"Heavy Put Skew (+{skew_val:.2f} vol pts, {source_label}): Option market is "
            "pricing elevated downside tail risk. Shift short put strike down ~3% to capture peak Put IV.",
        )
    if skew_val < -1.5:
        return (
            "Upside Call Skew",
            -0.02,
            f"Upside Call Skew ({skew_val:.2f} vol pts, {source_label}): Option market is "
            "bidding upside calls. Shift short call strike up ~2% to sell peak Call IV.",
        )
    return (
        "Symmetrical Skew",
        0.0,
        f"Symmetrical Skew ({skew_val:+.2f} vol pts, {source_label}): Balanced IV surface across wings.",
    )


def calculate_option_chain_skew(
    chain: "OptionChainSnapshot",
    *,
    risk_free_rate: float | None = None,
    as_of: date | None = None,
) -> VolatilitySkewAnalysis:
    """Compute true 25-Delta Put IV - Call IV skew from a structured option chain.

    Fails closed (``valid=False``, ``skew_25_delta=None``) when quotes lack valid
    positive IVs to bracket or sit near +/-0.25 delta.
    """
    today = as_of or date.today()
    dte = (chain.expiration - today).days
    spot = chain.underlying_price
    if dte <= 0 or spot <= 0.0 or not chain.quotes:
        return VolatilitySkewAnalysis(
            skew_25_delta=None,
            skew_regime="Unavailable",
            optimal_short_strike_offset_pct=0.0,
            skew_adjustment_rationale="Insufficient option-chain data (invalid DTE, spot, or empty quotes).",
            source="option_chain",
            valid=False,
        )

    rfr = risk_free_rate if risk_free_rate is not None else default_risk_free_rate(chain.symbol)
    put_pts: list[tuple[float, float]] = []
    call_pts: list[tuple[float, float]] = []

    for q in chain.quotes:
        if q.iv is None or q.iv <= 0.0 or q.strike <= 0.0:
            continue
        # Skip completely dead quotes when OI is reported as 0
        if q.oi is not None and q.oi <= 0 and (q.volume is None or q.volume <= 0):
            continue
        abs_delta: float | None
        if q.delta is not None and 0.0 < abs(q.delta) < 1.0:
            abs_delta = abs(q.delta)
        else:
            try:
                g = calculate_greeks(
                    spot=spot,
                    strike=q.strike,
                    dte=dte,
                    volatility=q.iv / 100.0,
                    is_call=(q.right == "call"),
                    risk_free_rate=rfr,
                )
                abs_delta = abs(g.delta)
            except ValueError:
                continue
        if q.right == "put" and q.strike <= spot:
            put_pts.append((abs_delta, q.iv))
        elif q.right == "call" and q.strike >= spot:
            call_pts.append((abs_delta, q.iv))

    put_25 = _interpolate_iv_at_delta(put_pts, 0.25)
    call_25 = _interpolate_iv_at_delta(call_pts, 0.25)
    if put_25 is None or call_25 is None:
        return VolatilitySkewAnalysis(
            skew_25_delta=None,
            skew_regime="Unavailable",
            optimal_short_strike_offset_pct=0.0,
            skew_adjustment_rationale=(
                f"Option chain ({chain.source}) lacks liquid quotes near 25-delta "
                f"(put_25d={put_25}, call_25d={call_25})."
            ),
            source="option_chain",
            valid=False,
            put_25d_iv=put_25,
            call_25d_iv=call_25,
        )

    skew_val = round(put_25 - call_25, 2)
    regime, offset, rationale = _classify_skew(skew_val, f"{chain.source} 25Δ IV")
    return VolatilitySkewAnalysis(
        skew_25_delta=skew_val,
        skew_regime=regime,
        optimal_short_strike_offset_pct=offset,
        skew_adjustment_rationale=rationale,
        source="option_chain",
        valid=True,
        put_25d_iv=put_25,
        call_25d_iv=call_25,
    )


def calculate_volatility_skew(
    spot_price: float,
    annualized_vix: float,
    rsi: float | None = None,
    pct_b: float | None = None,
) -> VolatilitySkewAnalysis:
    """Estimate 25-Delta Volatility Skew proxy from RSI/%B when no option chain is available."""
    del spot_price, annualized_vix
    rsi_val = rsi if rsi is not None else 50.0
    bb_val = pct_b if pct_b is not None else 0.50

    skew_est = round(((50.0 - rsi_val) / 50.0) * 3.5 + (0.50 - bb_val) * 4.0, 2)
    regime, offset, rationale = _classify_skew(skew_est, "oscillator proxy")
    return VolatilitySkewAnalysis(
        skew_25_delta=skew_est,
        skew_regime=regime,
        optimal_short_strike_offset_pct=offset,
        skew_adjustment_rationale=rationale,
        source="oscillator_proxy",
        valid=True,
    )
