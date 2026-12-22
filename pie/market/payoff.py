"""Option Strategy PnL Payoff Diagram Generator."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class PayoffPoint:
    price: float
    pnl: float


@dataclass(frozen=True, slots=True)
class PayoffDiagram:
    points: tuple[PayoffPoint, ...]
    max_profit: float
    max_loss: float
    breakeven_prices: tuple[float, ...]
    current_pnl: float
    has_unlimited_loss: bool = False
    has_unlimited_profit: bool = False


def _parse_leg(leg: Any, fallback_spot: float) -> tuple[bool, bool, float]:
    """Validate and extract (is_call, is_buy, strike) from a leg object."""
    right_val = str(getattr(leg, "right", "")).lower()
    action_val = str(getattr(leg, "action", "")).lower()
    strike_val = float(getattr(leg, "strike", fallback_spot))

    if right_val in ("call", "ce", "c"):
        is_call = True
    elif right_val in ("put", "pe", "p"):
        is_call = False
    else:
        raise ValueError(f"Unsupported option right: {right_val!r}")

    if action_val in ("buy", "long"):
        is_buy = True
    elif action_val in ("sell", "short"):
        is_buy = False
    else:
        raise ValueError(f"Unsupported leg action: {action_val!r}")

    if strike_val <= 0.0:
        raise ValueError(f"Option strike must be positive, got {strike_val}")

    return is_call, is_buy, strike_val


def _expiration_intrinsic(price: float, parsed_legs: Sequence[tuple[bool, bool, float]]) -> float:
    total = 0.0
    for is_call, is_buy, strike_val in parsed_legs:
        intrinsic = max(0.0, price - strike_val) if is_call else max(0.0, strike_val - price)
        total += intrinsic if is_buy else -intrinsic
    return total


def calculate_payoff_diagram(
    spot_price: float,
    legs: Sequence[Any],
    net_premium: float = 0.0,
    steps: int = 50,
    is_credit: bool | None = None,
) -> PayoffDiagram:
    """Generate expiration PnL payoff points across a +/- 20% underlying price range.

    Signed ``net_premium`` convention:
      - If ``is_credit is None``: positive ``net_premium`` = debit paid, negative = credit received.
      - If ``is_credit is True``: ``abs(net_premium)`` is treated as credit received.
      - If ``is_credit is False``: ``abs(net_premium)`` is treated as debit paid.
    """
    if spot_price <= 0.0:
        raise ValueError(f"spot_price must be positive, got {spot_price}")
    if steps <= 0:
        raise ValueError(f"steps must be positive, got {steps}")

    parsed = [_parse_leg(leg, spot_price) for leg in legs]

    if is_credit is True:
        cashflow = abs(net_premium)
    elif is_credit is False:
        cashflow = -abs(net_premium)
    else:
        cashflow = -net_premium  # positive input = debit paid; negative input = credit received

    # Detect asymptotic slope on upside (S -> inf) and downside (S -> 0)
    net_call_qty = sum((1 if is_buy else -1) for is_call, is_buy, _ in parsed if is_call)
    net_put_qty = sum((1 if is_buy else -1) for is_call, is_buy, _ in parsed if not is_call)
    has_unlimited_profit = net_call_qty > 0
    has_unlimited_loss = net_call_qty < 0 or net_put_qty < 0

    min_price = max(1.0, spot_price * 0.80)
    max_price = spot_price * 1.20
    step_size = (max_price - min_price) / steps

    points: list[PayoffPoint] = []
    breakevens: list[float] = []
    prev_pnl: float | None = None
    prev_price: float | None = None

    for i in range(steps + 1):
        price = round(min_price + i * step_size, 2)
        pnl_val = round(_expiration_intrinsic(price, parsed) + cashflow, 2)
        points.append(PayoffPoint(price=price, pnl=pnl_val))

        if prev_pnl is not None and prev_price is not None:
            crossed = (prev_pnl < 0.0 <= pnl_val) or (prev_pnl > 0.0 >= pnl_val)
            if crossed and prev_pnl != pnl_val:
                be_price = prev_price + (0.0 - prev_pnl) * (price - prev_price) / (pnl_val - prev_pnl)
                breakevens.append(round(be_price, 2))

        prev_pnl = pnl_val
        prev_price = price

    all_pnls = [p.pnl for p in points]
    current_pnl = round(_expiration_intrinsic(spot_price, parsed) + cashflow, 2)

    return PayoffDiagram(
        points=tuple(points),
        max_profit=max(all_pnls),
        max_loss=min(all_pnls),
        breakeven_prices=tuple(sorted(set(breakevens))),
        current_pnl=current_pnl,
        has_unlimited_loss=has_unlimited_loss,
        has_unlimited_profit=has_unlimited_profit,
    )
