"""Quantitative Exit Rules and Trade Lifecycle Management for Advisory Positions."""

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel

from pie.market.trade_estimate import EstimatedTrade


class ExitReason(StrEnum):
    """Exit triggers for active option strategies."""

    REGIME_SHIFT = "🔴 Exit (Regime Shift)"
    GAMMA_GATE = "🔴 Exit / Roll (14 DTE Gamma Gate)"
    FIRST_REVIEW = "🟡 Review / Roll (21 DTE First Review)"
    DTE_EXPIRATION = "🟡 Exit (DTE < 10)"
    EXPIRED_OR_INVALID = "🔴 Exit (Expired / Invalid Expiration)"
    TAKE_PROFIT = "🎯 Take Profit (50%+ Max Profit)"
    STOP_LOSS = "⚠️ Stop Loss"
    NONE = "Active"


class ClosedTradeRecord(BaseModel):
    """Record of a closed or exited trade."""

    symbol: str
    market: str
    strategy_type: str
    strategy_name: str
    strategy_structure: str
    entry_date: str
    closed_date: str
    exit_reason: str
    entry_score: float
    final_score: float


_DTE_EXEMPT_STRATEGIES = frozenset({
    "cash_swing_long",
    "cash_swing_short",
    "leaps",
    "long_call",
    "long_put",
    "covered_future",
    "protected_future",
})

_CREDIT_OR_SHORT_STRATEGIES = frozenset({
    "credit_spread",
    "iron_condor",
    "iron_butterfly",
    "jade_lizard",
    "short_strangle",
    "naked_put",
    "naked_call",
    "broken_wing_butterfly",
    "ratio_put_spread",
    "tradecraft_put",
    "wheel",
    "nifty_mean_reversion",
})


def calculate_dte(expiration: datetime | str, current_time: datetime | None = None) -> int:
    """Calculate signed calendar Days To Expiration (DTE).

    Fail-closed: raises ``ValueError`` if ``expiration`` string cannot be parsed.
    Returns negative integers for already-expired dates (never masks with 0).
    """
    if current_time is None:
        current_time = datetime.now(UTC)
    if isinstance(expiration, str):
        parsed: datetime | None = None
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = datetime.strptime(expiration, fmt)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                break
            except ValueError:
                continue
        if parsed is None:
            raise ValueError(f"Unparseable expiration date: {expiration!r}")
        exp_dt = parsed
    else:
        exp_dt = expiration
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=UTC)

    return (exp_dt.date() - current_time.date()).days


def _infer_direction(
    strat_clean: str,
    estimated_trade: EstimatedTrade | None,
    previous_regime: str = "",
) -> str:
    """Infer directional bias ('bullish', 'bearish', or 'neutral') from legs, strategy, or entry regime."""
    if estimated_trade is not None and estimated_trade.legs:
        sells = [leg for leg in estimated_trade.legs if leg.action.lower() in ("sell", "short")]
        buys = [leg for leg in estimated_trade.legs if leg.action.lower() in ("buy", "long")]
        sell_rights = {leg.right.value for leg in sells}
        if strat_clean in {"iron condor", "iron butterfly", "short strangle", "butterfly"}:
            return "neutral"
        if sell_rights == {"put"} and len(sells) >= 1 and strat_clean in {"credit spread", "naked put", "tradecraft put", "wheel", "nifty mean reversion", "broken wing butterfly", "ratio put spread"}:
            return "bullish"
        if sell_rights == {"call"} and len(sells) >= 1 and strat_clean in {"credit spread", "naked call", "broken wing butterfly"}:
            return "bearish"
        if strat_clean == "call debit spread" or (len(buys) == 1 and len(sells) == 1 and buys[0].right.value == "call" and buys[0].strike < sells[0].strike):
            return "bullish"
        if strat_clean == "put debit spread" or (len(buys) == 1 and len(sells) == 1 and buys[0].right.value == "put" and buys[0].strike > sells[0].strike):
            return "bearish"

    if any(b in strat_clean for b in ("call debit", "naked put", "jade lizard", "tradecraft", "cash swing long", "nifty mean reversion", "wheel")):
        return "bullish"
    if any(b in strat_clean for b in ("put debit", "naked call", "cash swing short")):
        return "bearish"
    if strat_clean == "credit spread":
        prev = previous_regime.lower().replace("_", " ")
        if "bear" in prev:
            return "bearish"
        if "bull" in prev:
            return "bullish"
    return "neutral"


def evaluate_exit_condition(
    symbol: str,
    spot_price: float,
    expiration: datetime | str,
    current_regime: str,
    current_score: float,
    previous_regime: str,
    previous_strategy: str,
    estimated_trade: EstimatedTrade | None = None,
    current_time: datetime | None = None,
    ema20: float | None = None,
    unrealized_pnl: float | None = None,
    net_credit: float | None = None,
    net_debit: float | None = None,
) -> tuple[bool, str]:
    """Evaluate whether an active trade should be closed or rolled under Loss Elimination Guardrails.

    Returns ``(should_exit, reason_display)``.
    """
    strat_key = previous_strategy.lower().strip().replace(" ", "_")
    strat_clean = strat_key.replace("_", " ")
    regime_clean = current_regime.lower().replace("_", " ")

    # 1. Fail-closed DTE / Gamma Risk Expiry Guardrail (skip for cash / LEAPS / long options)
    if strat_key not in _DTE_EXEMPT_STRATEGIES:
        try:
            dte = calculate_dte(expiration, current_time)
        except ValueError:
            return True, ExitReason.EXPIRED_OR_INVALID.value
        if dte < 0:
            return True, ExitReason.EXPIRED_OR_INVALID.value
        if dte <= 10:
            return True, ExitReason.DTE_EXPIRATION.value
        if dte <= 14:
            return True, ExitReason.GAMMA_GATE.value
        if dte <= 21:
            return True, ExitReason.FIRST_REVIEW.value

    # 2. Credit-Strategy PnL Stop-Loss (1:1 Credit Loss Limit) & Take-Profit Target
    if unrealized_pnl is not None and net_credit is not None and net_credit > 0:
        if unrealized_pnl <= -net_credit:
            return True, ExitReason.STOP_LOSS.value
        tp_target = 0.25 if "iron butterfly" in strat_clean else 0.50
        if unrealized_pnl >= tp_target * net_credit:
            return True, ExitReason.TAKE_PROFIT.value

    # 3. Debit-Strategy PnL Stop-Loss (50% debit paid) & Take-Profit Target (50% max gain)
    if unrealized_pnl is not None and net_debit is not None and net_debit > 0:
        if unrealized_pnl <= -0.50 * net_debit:
            return True, ExitReason.STOP_LOSS.value

    # 4. Directional EMA20 Boundary Breach Rule (skip mean-reversion which enters below EMA20)
    direction = _infer_direction(strat_clean, estimated_trade, previous_regime=previous_regime)
    if strat_key != "nifty_mean_reversion" and ema20 is not None:
        if direction == "bullish" and spot_price < ema20:
            return True, ExitReason.STOP_LOSS.value
        if direction == "bearish" and spot_price > ema20:
            return True, ExitReason.STOP_LOSS.value

    # 5. Regime Shift Rule
    if strat_key == "call_debit_spread" and ("bear" in regime_clean or current_score < 4.5):
        return True, ExitReason.REGIME_SHIFT.value
    if strat_key == "put_debit_spread" and ("bull" in regime_clean or current_score > 5.5):
        return True, ExitReason.REGIME_SHIFT.value

    # 6. Strategy-Aware Leg Target / Stop-Loss Evaluation
    if estimated_trade is not None and len(estimated_trade.legs) >= 1:
        strat_name = (
            estimated_trade.strategy.value
            if hasattr(estimated_trade.strategy, "value")
            else str(estimated_trade.strategy)
        ).lower()

        if strat_name == "call_debit_spread" and len(estimated_trade.legs) == 2:
            long_calls = [leg for leg in estimated_trade.legs if leg.action.lower() in ("buy", "long") and leg.right.value == "call"]
            short_calls = [leg for leg in estimated_trade.legs if leg.action.lower() in ("sell", "short") and leg.right.value == "call"]
            if long_calls and short_calls:
                long_k = long_calls[0].strike
                short_k = short_calls[0].strike
                width = abs(short_k - long_k)
                if spot_price >= short_k:
                    return True, ExitReason.TAKE_PROFIT.value
                if spot_price < (long_k - width):
                    return True, ExitReason.STOP_LOSS.value

        elif strat_name == "put_debit_spread" and len(estimated_trade.legs) == 2:
            long_puts = [leg for leg in estimated_trade.legs if leg.action.lower() in ("buy", "long") and leg.right.value == "put"]
            short_puts = [leg for leg in estimated_trade.legs if leg.action.lower() in ("sell", "short") and leg.right.value == "put"]
            if long_puts and short_puts:
                long_k = long_puts[0].strike
                short_k = short_puts[0].strike
                width = abs(long_k - short_k)
                if spot_price <= short_k:
                    return True, ExitReason.TAKE_PROFIT.value
                if spot_price > (long_k + width):
                    return True, ExitReason.STOP_LOSS.value

        elif strat_name in _CREDIT_OR_SHORT_STRATEGIES:
            # For ALL short-premium / credit structures: breaching ANY short strike is a STOP LOSS
            for leg in estimated_trade.legs:
                if leg.action.lower() in ("sell", "short"):
                    if leg.right.value == "put" and spot_price < leg.strike:
                        return True, ExitReason.STOP_LOSS.value
                    if leg.right.value == "call" and spot_price > leg.strike:
                        return True, ExitReason.STOP_LOSS.value

    return False, ExitReason.NONE.value
