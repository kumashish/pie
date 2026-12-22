"""Monte Carlo 10,000 Path Price Simulation, VaR 95% & CVaR 95% Risk Engine."""

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pie.market.payoff import _expiration_intrinsic, _parse_leg


@dataclass(frozen=True, slots=True)
class SimulationResult:
    """Outcome of Monte Carlo expiration simulation."""

    paths_simulated: int
    probability_of_profit: float  # Percentage 0.0 - 100.0
    expected_pnl: float
    var_95: float
    median_final_price: float
    simulated_5th_percentile_price: float
    simulated_95th_percentile_price: float
    cvar_95: float = 0.0  # Expected Shortfall (mean loss in worst 5% tail)
    valid: bool = True
    volatility_used: float = 0.0  # Annualized vol (%) used in GBM diffusion
    volatility_source: str = "input"


def run_monte_carlo_simulation(
    spot_price: float,
    annualized_vix: float,
    days_to_expiry: int,
    legs: Sequence[Any],
    num_paths: int = 10000,
    risk_free_rate: float = 0.05,
    net_premium: float = 0.0,
    is_credit: bool | None = None,
    dividend_yield: float = 0.0,
    seed: int = 42,
    leg_ivs: Sequence[float | None] | None = None,
    volatility_source: str = "index_vix",
) -> SimulationResult:
    """Run Geometric Brownian Motion (GBM) path simulations including net premium.

    When ``leg_ivs`` (annualized %) contains positive finite values from a live option
    chain, the simulation uses their mean as the terminal diffusion volatility rather
    than flat index VIX.

    Signed ``net_premium`` convention:
      - ``is_credit=None``: positive = debit paid, negative = credit received.
      - ``is_credit=True``: ``abs(net_premium)`` added as upfront credit received.
      - ``is_credit=False``: ``abs(net_premium)`` subtracted as upfront debit paid.
    """
    valid_leg_ivs = [
        float(v)
        for v in (leg_ivs or ())
        if v is not None and math.isfinite(float(v)) and float(v) > 0.0
    ]
    if valid_leg_ivs:
        eff_vol_pct = round(sum(valid_leg_ivs) / len(valid_leg_ivs), 2)
        eff_vol_source = "option_chain_iv"
    else:
        eff_vol_pct = annualized_vix
        eff_vol_source = volatility_source

    if spot_price <= 0.0 or days_to_expiry <= 0 or num_paths <= 0 or eff_vol_pct <= 0.0:
        return SimulationResult(
            paths_simulated=0,
            probability_of_profit=0.0,
            expected_pnl=0.0,
            var_95=0.0,
            median_final_price=spot_price,
            simulated_5th_percentile_price=spot_price,
            simulated_95th_percentile_price=spot_price,
            cvar_95=0.0,
            valid=False,
            volatility_used=0.0,
            volatility_source=eff_vol_source,
        )

    parsed = [_parse_leg(leg, spot_price) for leg in legs]
    if is_credit is True:
        cashflow = abs(net_premium)
    elif is_credit is False:
        cashflow = -abs(net_premium)
    else:
        cashflow = -net_premium

    t = days_to_expiry / 365.0
    sigma = eff_vol_pct / 100.0
    mu = risk_free_rate - dividend_yield

    drift = (mu - 0.5 * sigma * sigma) * t
    vol_sqrt_t = sigma * math.sqrt(t)

    rng = random.Random(seed)
    final_prices: list[float] = []
    final_pnls: list[float] = []

    for _ in range(num_paths):
        z = rng.gauss(0.0, 1.0)
        s_t = spot_price * math.exp(drift + vol_sqrt_t * z)
        final_prices.append(s_t)
        pnl = _expiration_intrinsic(s_t, parsed) + cashflow
        final_pnls.append(pnl)

    sorted_prices = sorted(final_prices)
    sorted_pnls = sorted(final_pnls)

    profitable_paths = sum(1 for pnl in final_pnls if pnl > 0.0)
    pop = round((profitable_paths / num_paths) * 100.0, 1)
    expected_pnl = round(sum(final_pnls) / num_paths, 2)

    tail_count = max(1, int(num_paths * 0.05))
    var_95 = round(abs(sorted_pnls[tail_count]), 2) if sorted_pnls[tail_count] < 0.0 else 0.0
    tail_mean = sum(sorted_pnls[:tail_count]) / tail_count
    cvar_95 = round(abs(tail_mean), 2) if tail_mean < 0.0 else 0.0

    p5_price = round(sorted_prices[tail_count], 2)
    p50_price = round(sorted_prices[int(num_paths * 0.50)], 2)
    p95_price = round(sorted_prices[int(num_paths * 0.95)], 2)

    return SimulationResult(
        paths_simulated=num_paths,
        probability_of_profit=pop,
        expected_pnl=expected_pnl,
        var_95=var_95,
        median_final_price=p50_price,
        simulated_5th_percentile_price=p5_price,
        simulated_95th_percentile_price=p95_price,
        cvar_95=cvar_95,
        valid=True,
        volatility_used=eff_vol_pct,
        volatility_source=eff_vol_source,
    )
