"""Deterministic, non-bypassable pre-trade and portfolio risk policy gate.

No LLM output, heuristic scorer, or ``fit_score`` may override a failed check.
All checks fail closed when required risk inputs are missing or invalid.
"""

from datetime import date
from enum import StrEnum

from pydantic import Field

from pie.core.models import DomainModel
from pie.market.strategy import StrategyType
from pie.market.trade_estimate import EstimatedTrade, OptionRight
from pie.providers.earnings import EarningsEvent, EarningsStatus, is_index_or_etf, is_within_earnings_blackout

UNDEFINED_RISK_STRATEGIES = frozenset({
    StrategyType.NAKED_CALL,
    StrategyType.NAKED_PUT,
    StrategyType.SHORT_STRANGLE,
    StrategyType.RATIO_PUT_SPREAD,
})

SHORT_GAMMA_STRATEGIES = frozenset({
    StrategyType.CREDIT_SPREAD,
    StrategyType.IRON_CONDOR,
    StrategyType.IRON_BUTTERFLY,
    StrategyType.JADE_LIZARD,
    StrategyType.BROKEN_WING_BUTTERFLY,
    StrategyType.SHORT_STRANGLE,
    StrategyType.NAKED_PUT,
    StrategyType.NAKED_CALL,
    StrategyType.RATIO_PUT_SPREAD,
    StrategyType.TRADECRAFT_PUT,
    StrategyType.WHEEL,
    StrategyType.NIFTY_MEAN_REVERSION,
})


class CurrencyBook(StrEnum):
    """Isolated currency/market risk books (never mixed)."""

    INR = "INR"
    USD = "USD"


class RiskPolicy(DomainModel):
    """Hard risk limits enforced deterministically on every candidate trade."""

    allow_undefined_risk: bool = False
    max_trade_loss_pct_normal: float = Field(default=2.0, gt=0.0, le=10.0)
    max_trade_loss_pct_elevated: float = Field(default=1.5, gt=0.0, le=10.0)
    max_trade_loss_pct_stress: float = Field(default=1.0, gt=0.0, le=10.0)
    min_short_gamma_entry_dte: int = Field(default=21, ge=0)
    min_credit_to_width_ratio: float = Field(default=0.25, gt=0.0, lt=1.0)
    max_open_positions_normal: int = Field(default=8, ge=1)
    max_open_positions_elevated: int = Field(default=5, ge=1)
    max_open_positions_stress: int = Field(default=3, ge=1)
    max_margin_utilization_normal: float = Field(default=45.0, gt=0.0, le=100.0)
    max_margin_utilization_elevated: float = Field(default=35.0, gt=0.0, le=100.0)
    max_margin_utilization_stress: float = Field(default=25.0, gt=0.0, le=100.0)
    min_cash_reserve_pct_normal: float = Field(default=25.0, ge=0.0, le=100.0)
    min_cash_reserve_pct_elevated: float = Field(default=35.0, ge=0.0, le=100.0)
    min_cash_reserve_pct_stress: float = Field(default=50.0, ge=0.0, le=100.0)
    max_single_underlying_risk_pct: float = Field(default=3.0, gt=0.0, le=20.0)
    max_single_sector_risk_pct: float = Field(default=6.0, gt=0.0, le=30.0)
    max_abs_delta_pct_nlv: float = Field(default=0.30, gt=0.0)
    max_short_vega_pct_nlv: float = Field(default=0.25, gt=0.0)
    daily_loss_freeze_pct: float = Field(default=-2.0, lt=0.0)
    weekly_loss_throttle_pct: float = Field(default=-4.0, lt=0.0)
    monthly_drawdown_pause_pct: float = Field(default=-8.0, lt=0.0)
    kill_switch_drawdown_pct: float = Field(default=-12.0, lt=0.0)
    max_bid_ask_spread_pct: float = Field(default=10.0, gt=0.0, le=100.0)
    min_option_open_interest: int = Field(default=100, ge=0)
    require_live_option_chain: bool = False
    earnings_blackout_pre_days: int = Field(default=14, ge=0)
    earnings_blackout_post_days: int = Field(default=2, ge=0)
    fail_closed_on_missing_earnings: bool = True
    block_short_gamma_spanning_earnings: bool = True


class PortfolioRiskState(DomainModel):
    """Current risk state for one isolated market/currency book."""

    book: CurrencyBook
    nlv: float = Field(gt=0.0)
    peak_nlv: float = Field(gt=0.0)
    cash_available: float = Field(ge=0.0)
    margin_used: float = Field(ge=0.0)
    open_positions: int = Field(ge=0)
    daily_pnl_pct: float = 0.0
    weekly_pnl_pct: float = 0.0
    underlying_risk_pct: dict[str, float] = Field(default_factory=dict)
    sector_risk_pct: dict[str, float] = Field(default_factory=dict)
    portfolio_delta_dollars_1pct_nlv: float = 0.0
    portfolio_vega_dollars_1pt_nlv: float = 0.0


class RiskCheckResult(DomainModel):
    """Immutable audit record of a hard risk-policy evaluation."""

    approved: bool
    symbol: str
    strategy: StrategyType
    book: CurrencyBook
    volatility_tier: str
    max_allowed_trade_loss_pct: float
    breaches: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def infer_currency_book(symbol: str) -> CurrencyBook:
    """Route a ticker strictly into INR (NSE/BSE) or USD (NYSE/NASDAQ)."""
    sym = symbol.strip().upper()
    is_indian = (
        sym.endswith(".NS")
        or sym.endswith(".BO")
        or sym.startswith("^NSE")
        or sym.startswith("^BSE")
        or "NIFTY" in sym
    )
    return CurrencyBook.INR if is_indian else CurrencyBook.USD


def _volatility_tier(vix: float | None) -> str:
    if vix is None or vix <= 0.0:
        return "unknown"
    if vix > 25.0:
        return "stress"
    if vix > 20.0:
        return "elevated"
    return "normal"


def evaluate_trade_risk(
    symbol: str,
    trade: EstimatedTrade | None,
    *,
    vix: float | None = None,
    portfolio: PortfolioRiskState | None = None,
    policy: RiskPolicy | None = None,
    sector: str | None = None,
    trade_max_loss: float | None = None,
    as_of: date | None = None,
    earnings_event: EarningsEvent | None = None,
) -> RiskCheckResult:
    """Evaluate all deterministic hard risk limits for a candidate trade.

    Returns ``approved=False`` if ANY hard rule fails or required data is missing.
    """
    cfg = policy or RiskPolicy()
    book = infer_currency_book(symbol)
    today = as_of or date.today()
    breaches: list[str] = []
    warnings: list[str] = []

    if trade is None:
        return RiskCheckResult(
            approved=False,
            symbol=symbol,
            strategy=StrategyType.NO_TRADE,
            book=book,
            volatility_tier=_volatility_tier(vix),
            max_allowed_trade_loss_pct=0.0,
            breaches=("No trade estimate provided (fail-closed).",),
        )

    eff_vix = vix if (vix is not None and vix > 0.0) else trade.annualized_vix
    tier = _volatility_tier(eff_vix)
    if tier == "unknown":
        breaches.append("Missing or non-positive VIX/volatility input (fail-closed).")
        tier = "stress"

    if tier == "stress":
        max_loss_pct = cfg.max_trade_loss_pct_stress
        max_positions = cfg.max_open_positions_stress
        max_margin_pct = cfg.max_margin_utilization_stress
        min_cash_pct = cfg.min_cash_reserve_pct_stress
    elif tier == "elevated":
        max_loss_pct = cfg.max_trade_loss_pct_elevated
        max_positions = cfg.max_open_positions_elevated
        max_margin_pct = cfg.max_margin_utilization_elevated
        min_cash_pct = cfg.min_cash_reserve_pct_elevated
    else:
        max_loss_pct = cfg.max_trade_loss_pct_normal
        max_positions = cfg.max_open_positions_normal
        max_margin_pct = cfg.max_margin_utilization_normal
        min_cash_pct = cfg.min_cash_reserve_pct_normal

    # 1. Defined-risk mandate
    if trade.strategy in UNDEFINED_RISK_STRATEGIES and not cfg.allow_undefined_risk:
        breaches.append(
            f"Undefined-risk strategy '{trade.strategy.value}' blocked by policy."
        )

    # 2. Jade Lizard zero-upside-risk check
    if trade.strategy == StrategyType.JADE_LIZARD:
        calls = [leg for leg in trade.legs if leg.right == OptionRight.CALL]
        if len(calls) == 2:
            call_width = abs(calls[0].strike - calls[1].strike)
            est_credit = abs(trade.net_premium) if trade.net_premium < 0 else 0.0
            if est_credit < call_width:
                breaches.append(
                    f"Jade Lizard upside risk detected: credit ({est_credit:.2f}) < call width ({call_width:.2f})."
                )

    # 3. DTE gate for short-gamma entries
    dte = (trade.expiration - today).days
    if dte <= 0:
        breaches.append(f"Trade expiration ({trade.expiration.isoformat()}) is not in the future (DTE={dte}).")
    elif trade.strategy in SHORT_GAMMA_STRATEGIES and dte < cfg.min_short_gamma_entry_dte:
        breaches.append(
            f"Short-gamma entry DTE ({dte}) is below minimum {cfg.min_short_gamma_entry_dte} DTE."
        )

    # 3b. Minimum credit-to-width ratio for defined-risk short-premium spreads
    if trade.strategy in {
        StrategyType.CREDIT_SPREAD,
        StrategyType.IRON_CONDOR,
        StrategyType.IRON_BUTTERFLY,
        StrategyType.NIFTY_MEAN_REVERSION,
    }:
        cw = trade.credit_to_width_ratio
        if cw is None or cw < cfg.min_credit_to_width_ratio:
            cw_txt = f"{cw:.3f}" if cw is not None else "unavailable"
            breaches.append(
                f"Credit-to-width ratio ({cw_txt}) is below minimum {cfg.min_credit_to_width_ratio:.2f}."
            )

    # 4. Kelly zero-edge check (honest breakeven context; never force positive sizing)
    if trade.kelly_sizing is not None and trade.kelly_sizing.recommended_allocation_pct <= 0.0:
        be_txt = (
            f" (breakeven WR {trade.breakeven_win_rate:.1f}% vs est POP {trade.probability_of_profit:.1f}%)"
            if trade.breakeven_win_rate is not None
            else ""
        )
        breaches.append(
            f"Position sizing returned 0% allocation: no positive edge under current assumptions{be_txt}."
        )

    # 4b. Option-chain liquidity, divergence & live-feed gates
    if trade.chain_skipped_reason:
        warnings.append(trade.chain_skipped_reason)
    is_cash_trade = trade.strategy in {StrategyType.CASH_SWING_LONG, StrategyType.CASH_SWING_SHORT}
    if cfg.require_live_option_chain and not is_cash_trade and not trade.chain_is_live:
        breaches.append(
            "Live option-chain pricing required by policy, but trade used theoretical BS estimates."
        )
    if trade.pricing_source == "option_chain":
        if trade.max_leg_spread_pct is not None and trade.max_leg_spread_pct > cfg.max_bid_ask_spread_pct:
            breaches.append(
                f"Option leg bid-ask spread ({trade.max_leg_spread_pct:.1f}%) exceeds {cfg.max_bid_ask_spread_pct:.1f}% limit."
            )
        if trade.min_leg_open_interest is not None and trade.min_leg_open_interest < cfg.min_option_open_interest:
            breaches.append(
                f"Option leg open interest ({trade.min_leg_open_interest}) is below {cfg.min_option_open_interest} minimum."
            )

    # 4c. Corporate earnings blackout gate (14d pre / 2d post; fail closed when unavailable)
    if not is_index_or_etf(symbol):
        if earnings_event is None:
            if cfg.fail_closed_on_missing_earnings:
                breaches.append(
                    f"Earnings calendar unavailable for single stock '{symbol}' (fail-closed)."
                )
            else:
                warnings.append(f"Earnings calendar not supplied for single stock '{symbol}'.")
        elif earnings_event.status == EarningsStatus.UNAVAILABLE:
            if cfg.fail_closed_on_missing_earnings:
                breaches.append(
                    f"Earnings date unavailable for '{symbol}' ({earnings_event.source}) — fail-closed."
                )
            else:
                warnings.append(f"Earnings date unavailable for '{symbol}' ({earnings_event.source}).")
        else:
            in_blackout, bo_reason = is_within_earnings_blackout(
                earnings_event,
                as_of=today,
                pre_days=cfg.earnings_blackout_pre_days,
                post_days=cfg.earnings_blackout_post_days,
                expiration=trade.expiration,
                block_if_spanning_expiration=(
                    cfg.block_short_gamma_spanning_earnings
                    and trade.strategy in SHORT_GAMMA_STRATEGIES
                ),
            )
            if in_blackout and bo_reason:
                breaches.append(bo_reason)

    # 5. Portfolio-level book isolation & hard limits
    if portfolio is not None:
        if portfolio.book != book:
            breaches.append(
                f"Currency book mismatch: trade is {book.value} but portfolio book is {portfolio.book.value}."
            )

        drawdown_pct = ((portfolio.nlv - portfolio.peak_nlv) / portfolio.peak_nlv) * 100.0
        if drawdown_pct <= cfg.kill_switch_drawdown_pct:
            breaches.append(
                f"KILL SWITCH active: peak-to-trough drawdown ({drawdown_pct:.1f}%) <= {cfg.kill_switch_drawdown_pct:.1f}%."
            )
        elif drawdown_pct <= cfg.monthly_drawdown_pause_pct:
            breaches.append(
                f"Drawdown pause active: ({drawdown_pct:.1f}%) <= {cfg.monthly_drawdown_pause_pct:.1f}%."
            )

        if portfolio.daily_pnl_pct <= cfg.daily_loss_freeze_pct:
            breaches.append(
                f"Daily loss limit hit: ({portfolio.daily_pnl_pct:.1f}%) <= {cfg.daily_loss_freeze_pct:.1f}%."
            )
        if portfolio.weekly_pnl_pct <= cfg.weekly_loss_throttle_pct:
            max_loss_pct *= 0.5
            if trade.strategy in SHORT_GAMMA_STRATEGIES:
                breaches.append(
                    f"Weekly loss throttle active ({portfolio.weekly_pnl_pct:.1f}%): new short-gamma blocked."
                )

        if portfolio.open_positions >= max_positions:
            breaches.append(
                f"Open positions ({portfolio.open_positions}) reached cap ({max_positions}) for {tier} volatility."
            )

        lot_mult = trade.lot_size if (trade.lot_size is not None and trade.lot_size > 0) else 1
        proposed_margin = max(0.0, trade.margin_required) * lot_mult
        projected_margin_pct = ((portfolio.margin_used + proposed_margin) / portfolio.nlv) * 100.0
        if projected_margin_pct > max_margin_pct:
            breaches.append(
                f"Projected margin utilization ({projected_margin_pct:.1f}%) exceeds {max_margin_pct:.1f}% cap."
            )

        cash_reserve_pct = ((portfolio.cash_available - proposed_margin) / portfolio.nlv) * 100.0
        if cash_reserve_pct < min_cash_pct:
            breaches.append(
                f"Projected cash reserve ({cash_reserve_pct:.1f}%) falls below {min_cash_pct:.1f}% floor."
            )

        cand_loss = trade_max_loss if trade_max_loss is not None else proposed_margin
        cand_loss_pct = (cand_loss / portfolio.nlv) * 100.0
        if cand_loss_pct > max_loss_pct:
            breaches.append(
                f"Candidate max loss ({cand_loss_pct:.2f}% NLV) exceeds {max_loss_pct:.2f}% limit ({tier} vol)."
            )

        existing_sym_pct = portfolio.underlying_risk_pct.get(symbol.upper(), 0.0)
        if existing_sym_pct + cand_loss_pct > cfg.max_single_underlying_risk_pct:
            breaches.append(
                f"Single-underlying risk ({existing_sym_pct + cand_loss_pct:.2f}%) exceeds {cfg.max_single_underlying_risk_pct:.2f}%."
            )

        if sector:
            existing_sec_pct = portfolio.sector_risk_pct.get(sector, 0.0)
            if existing_sec_pct + cand_loss_pct > cfg.max_single_sector_risk_pct:
                breaches.append(
                    f"Single-sector risk ({existing_sec_pct + cand_loss_pct:.2f}%) exceeds {cfg.max_single_sector_risk_pct:.2f}%."
                )

        if abs(portfolio.portfolio_delta_dollars_1pct_nlv) > cfg.max_abs_delta_pct_nlv:
            warnings.append(
                f"Portfolio beta-weighted delta ({portfolio.portfolio_delta_dollars_1pct_nlv:.2f}% NLV) exceeds {cfg.max_abs_delta_pct_nlv:.2f}% target."
            )
        if portfolio.portfolio_vega_dollars_1pt_nlv < -cfg.max_short_vega_pct_nlv:
            breaches.append(
                f"Portfolio short vega ({portfolio.portfolio_vega_dollars_1pt_nlv:.2f}% NLV) breaches -{cfg.max_short_vega_pct_nlv:.2f}% limit."
            )
    else:
        warnings.append("No live PortfolioRiskState provided; only per-trade limits evaluated.")

    return RiskCheckResult(
        approved=len(breaches) == 0,
        symbol=symbol,
        strategy=trade.strategy,
        book=book,
        volatility_tier=tier,
        max_allowed_trade_loss_pct=round(max_loss_pct, 2),
        breaches=tuple(breaches),
        warnings=tuple(warnings),
    )
