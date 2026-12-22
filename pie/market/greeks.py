"""Black-Scholes Option Pricing and Greeks calculation engine."""

import math
from dataclasses import dataclass

INDIA_RISK_FREE_RATE = 0.065
US_RISK_FREE_RATE = 0.045


def _norm_cdf(x: float) -> float:
    """Cumulative distribution function for standard normal distribution."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    """Probability density function for standard normal distribution."""
    return (1.0 / math.sqrt(2.0 * math.pi)) * math.exp(-0.5 * x * x)


def default_risk_free_rate(symbol: str) -> float:
    """Return an exchange-appropriate annualized risk-free rate."""
    sym = symbol.strip().upper()
    is_indian = (
        sym.endswith(".NS")
        or sym.endswith(".BO")
        or sym.startswith("^NSE")
        or sym.startswith("^BSE")
        or "NIFTY" in sym
    )
    return INDIA_RISK_FREE_RATE if is_indian else US_RISK_FREE_RATE


@dataclass(frozen=True, slots=True)
class OptionGreeks:
    """Calculated Black-Scholes Greeks for an option contract."""

    delta: float
    gamma: float
    theta: float
    vega: float
    rho: float = 0.0


def calculate_option_price(
    spot: float,
    strike: float,
    dte: int,
    volatility: float,
    is_call: bool = True,
    risk_free_rate: float = 0.05,
    dividend_yield: float = 0.0,
) -> float:
    """Calculate European Black-Scholes-Merton theoretical option price.

    :param spot: Current underlying price (> 0).
    :param strike: Option strike price (> 0).
    :param dte: Calendar days to expiration (>= 0).
    :param volatility: Annualized volatility as a decimal (e.g. 0.20 for 20%).
    :param is_call: True for Call option, False for Put.
    :param risk_free_rate: Annualized continuously compounded risk-free rate.
    :param dividend_yield: Annualized continuous dividend yield.
    """
    if spot <= 0.0 or strike <= 0.0:
        raise ValueError(f"spot ({spot}) and strike ({strike}) must be positive.")
    if volatility <= 0.0:
        raise ValueError(f"volatility ({volatility}) must be positive (decimal, e.g. 0.20).")
    if dte < 0:
        raise ValueError(f"dte ({dte}) must be non-negative.")

    if dte == 0:
        return round(max(0.0, spot - strike) if is_call else max(0.0, strike - spot), 4)

    t = dte / 365.0
    sigma = volatility
    r = risk_free_rate
    q = dividend_yield
    sqrt_t = math.sqrt(t)

    d1 = (math.log(spot / strike) + (r - q + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t

    disc_q = math.exp(-q * t)
    disc_r = math.exp(-r * t)

    if is_call:
        price = spot * disc_q * _norm_cdf(d1) - strike * disc_r * _norm_cdf(d2)
    else:
        price = strike * disc_r * _norm_cdf(-d2) - spot * disc_q * _norm_cdf(-d1)

    return round(max(0.0, price), 4)


def calculate_itm_probability(
    spot: float,
    strike: float,
    dte: int,
    volatility: float,
    is_call: bool = True,
    risk_free_rate: float = 0.05,
    dividend_yield: float = 0.0,
) -> float:
    """Calculate Black-Scholes-Merton risk-neutral probability of expiring ITM (``N(d2)`` / ``N(-d2)``)."""
    if spot <= 0.0 or strike <= 0.0:
        raise ValueError(f"spot ({spot}) and strike ({strike}) must be positive.")
    if volatility <= 0.0:
        raise ValueError(f"volatility ({volatility}) must be positive (decimal, e.g. 0.20).")
    if dte < 0:
        raise ValueError(f"dte ({dte}) must be non-negative.")
    if dte == 0:
        if is_call:
            return 1.0 if spot > strike else (0.5 if spot == strike else 0.0)
        return 1.0 if spot < strike else (0.5 if spot == strike else 0.0)

    t = dte / 365.0
    sqrt_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (risk_free_rate - dividend_yield + 0.5 * volatility * volatility) * t) / (volatility * sqrt_t)
    d2 = d1 - volatility * sqrt_t
    return round(_norm_cdf(d2) if is_call else _norm_cdf(-d2), 4)


def calculate_greeks(
    spot: float,
    strike: float,
    dte: int,
    volatility: float,
    is_call: bool = True,
    risk_free_rate: float = 0.05,
    dividend_yield: float = 0.0,
) -> OptionGreeks:
    """Calculate Black-Scholes-Merton Delta, Gamma, Theta, Vega, and Rho.

    Raises ValueError on invalid inputs instead of returning fabricated Greeks.
    At expiration (dte == 0), returns exact intrinsic binary delta.
    """
    if spot <= 0.0 or strike <= 0.0:
        raise ValueError(f"spot ({spot}) and strike ({strike}) must be positive.")
    if volatility <= 0.0:
        raise ValueError(f"volatility ({volatility}) must be positive (decimal, e.g. 0.20).")
    if dte < 0:
        raise ValueError(f"dte ({dte}) must be non-negative.")

    if dte == 0:
        if is_call:
            delta = 1.0 if spot > strike else (0.5 if spot == strike else 0.0)
        else:
            delta = -1.0 if spot < strike else (-0.5 if spot == strike else 0.0)
        return OptionGreeks(delta=delta, gamma=0.0, theta=0.0, vega=0.0, rho=0.0)

    t = dte / 365.0
    sigma = volatility
    r = risk_free_rate
    q = dividend_yield
    sqrt_t = math.sqrt(t)

    d1 = (math.log(spot / strike) + (r - q + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t

    pdf_d1 = _norm_pdf(d1)
    disc_q = math.exp(-q * t)
    disc_r = math.exp(-r * t)

    if is_call:
        delta = disc_q * _norm_cdf(d1)
        theta = (
            -(spot * disc_q * pdf_d1 * sigma) / (2.0 * sqrt_t)
            - r * strike * disc_r * _norm_cdf(d2)
            + q * spot * disc_q * _norm_cdf(d1)
        ) / 365.0
        rho = (strike * t * disc_r * _norm_cdf(d2)) / 100.0
    else:
        delta = disc_q * (_norm_cdf(d1) - 1.0)
        theta = (
            -(spot * disc_q * pdf_d1 * sigma) / (2.0 * sqrt_t)
            + r * strike * disc_r * _norm_cdf(-d2)
            - q * spot * disc_q * _norm_cdf(-d1)
        ) / 365.0
        rho = (-strike * t * disc_r * _norm_cdf(-d2)) / 100.0

    gamma = (disc_q * pdf_d1) / (spot * sigma * sqrt_t)
    vega = (spot * disc_q * sqrt_t * pdf_d1) / 100.0  # Change per 1% IV change

    return OptionGreeks(
        delta=round(delta, 4),
        gamma=round(gamma, 6),
        theta=round(theta, 4),
        vega=round(vega, 4),
        rho=round(rho, 4),
    )
