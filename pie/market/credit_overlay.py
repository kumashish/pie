"""Non-invasive credit-spread sleeve, watchlist & debit/credit pairing overlay.

Leaves core strategy selection, trade estimation, and RiskPolicy completely unchanged.
Provides:
1. IVR-scaled debit vs credit allocation sleeve & review-DTE guidance.
2. Strict 5-rule credit-spread watchlist evaluator (never weakens C/W, spread, OI, or earnings).
3. Same-currency-book debit/credit pairing for natural delta and vega balance.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from pie.market.analysis import CoreAnalysisResult
from pie.market.strategy import StrategyRecommendation, StrategyType
from pie.market.trade_estimate import EstimatedTrade, estimate_trade
from pie.providers.earnings import EarningsEvent, EarningsStatus, is_index_or_etf, is_within_earnings_blackout
from pie.providers.option_chain import OptionChainSnapshot
from pie.risk.policy import CurrencyBook, RiskPolicy, evaluate_trade_risk, infer_currency_book


@dataclass(frozen=True, slots=True)
class SleeveAllocation:
    """IVR-scaled portfolio allocation sleeve between debit and credit structures."""

    iv_rank: float
    iv_regime: str  # "low", "normal", "elevated"
    debit_target_pct: int
    credit_target_pct: int
    credit_max_risk_pct_nlv: float
    credit_review_dte: int
    rationale: str


def recommend_sleeve_allocation(iv_rank: float) -> SleeveAllocation:
    """Return conservative IVR-scaled debit/credit split and short-gamma review DTE."""
    ivr = max(0.0, min(100.0, float(iv_rank)))
    if ivr < 25.0:
        return SleeveAllocation(
            iv_rank=round(ivr, 1),
            iv_regime="low",
            debit_target_pct=65,
            credit_target_pct=35,
            credit_max_risk_pct_nlv=0.75,
            credit_review_dte=21,
            rationale=(
                f"Low IV regime (IVR {ivr:.1f} < 25): favor defined-risk debit spreads (65%) "
                "and keep credit spreads half-sized (<=0.75% NLV) with earlier 21 DTE review."
            ),
        )
    if ivr < 45.0:
        return SleeveAllocation(
            iv_rank=round(ivr, 1),
            iv_regime="normal",
            debit_target_pct=50,
            credit_target_pct=50,
            credit_max_risk_pct_nlv=1.25,
            credit_review_dte=14,
            rationale=(
                f"Normal IV regime (IVR {ivr:.1f}): balanced 50/50 debit vs credit split "
                "(<=1.25% NLV per credit spread, 14 DTE gamma gate)."
            ),
        )
    return SleeveAllocation(
        iv_rank=round(ivr, 1),
        iv_regime="elevated",
        debit_target_pct=25,
        credit_target_pct=75,
        credit_max_risk_pct_nlv=2.0,
        credit_review_dte=14,
        rationale=(
            f"Elevated IV regime (IVR {ivr:.1f} >= 45): favor defined-risk credit spreads (75%) "
            "up to full policy cap (<=2.0% NLV, 14 DTE gamma gate)."
        ),
    )


@dataclass(frozen=True, slots=True)
class CreditSpreadWatchItem:
    """Evaluation of a single symbol's trend-aligned credit spread against 5 market rules."""

    symbol: str
    book: CurrencyBook
    regime: str
    trend_score: float
    trade: EstimatedTrade | None
    sleeve: SleeveAllocation
    trend_aligned: bool
    cw_ok: bool
    liquidity_ok: bool | None  # None when BS theoretical (live chain unavailable)
    earnings_clear: bool
    tp_50_btc: float | None
    sl_2x_btc: float | None
    review_date: date | None
    policy_approved: bool
    kelly_blocked_only: bool
    notes: tuple[str, ...]

    @property
    def market_rules_pass(self) -> bool:
        """True when trend, C/W >= 0.25, earnings, and live liquidity (if checked) all pass."""
        liq_pass = self.liquidity_ok is not False
        return self.trend_aligned and self.cw_ok and liq_pass and self.earnings_clear and self.trade is not None


def _is_credit_spread_trend_aligned(regime: str, trade: EstimatedTrade | None) -> bool:
    if trade is None or trade.strategy != StrategyType.CREDIT_SPREAD:
        return False
    reg = regime.lower()
    sells = [leg for leg in trade.legs if leg.action.lower() in ("sell", "short")]
    rights = {leg.right.value for leg in sells}
    if "bull" in reg and rights == {"put"}:
        return True
    if "bear" in reg and rights == {"call"}:
        return True
    return False


def evaluate_credit_spread_candidate(
    core: CoreAnalysisResult,
    *,
    option_chain: OptionChainSnapshot | None = None,
    earnings_event: EarningsEvent | None = None,
    policy: RiskPolicy | None = None,
    as_of: date | None = None,
) -> CreditSpreadWatchItem:
    """Evaluate a trend-aligned credit spread for one symbol without altering core selection."""
    cfg = policy or RiskPolicy()
    today = as_of or date.today()
    book = infer_currency_book(core.symbol)
    sleeve = recommend_sleeve_allocation(core.iv_rank)
    regime = core.trend.regime.value
    notes: list[str] = []

    if "neutral" in regime.lower() or regime.lower() == "unknown":
        return CreditSpreadWatchItem(
            symbol=core.symbol,
            book=book,
            regime=regime,
            trend_score=core.trend.trend_score.value,
            trade=None,
            sleeve=sleeve,
            trend_aligned=False,
            cw_ok=False,
            liquidity_ok=None,
            earnings_clear=False,
            tp_50_btc=None,
            sl_2x_btc=None,
            review_date=None,
            policy_approved=False,
            kelly_blocked_only=False,
            notes=(f"Neutral/unknown regime ({regime}): skip directional credit spread.",),
        )

    is_bull = "bull" in regime.lower()
    rationale = (
        f"Overlay watchlist: {'bullish' if is_bull else 'bearish'} credit spread "
        f"aligned with {regime} regime ({core.trend.trend_score.value:.1f}/10)."
    )
    cs_rec = StrategyRecommendation(
        strategy=StrategyType.CREDIT_SPREAD,
        actionable=True,
        rationale=rationale,
        fit_scores=core.recommendation.fit_scores,
    )

    atr_ind = core.indicators.get("ATR(14)")
    ema20_ind = core.indicators.get("EMA20") or core.indicators.get("EMA(20)")
    ema50_ind = core.indicators.get("EMA50") or core.indicators.get("EMA(50)")
    rsi_ind = core.indicators.get("RSI(14)")
    bb_ind = core.indicators.get("BB(20,2)")

    trade = estimate_trade(
        symbol=core.symbol,
        spot_price=float(core.snapshot.last_price),
        annualized_vix=core.pricing_volatility,
        recommendation=cs_rec,
        vix_source=core.pricing_volatility_source,
        as_of=today,
        atr14=float(atr_ind.value) if (atr_ind and atr_ind.valid and atr_ind.value is not None) else None,
        ema20=float(ema20_ind.value) if (ema20_ind and ema20_ind.valid and ema20_ind.value is not None) else None,
        ema50=float(ema50_ind.value) if (ema50_ind and ema50_ind.valid and ema50_ind.value is not None) else None,
        trend_score=core.trend.trend_score.value,
        rsi=float(rsi_ind.value) if (rsi_ind and rsi_ind.valid and rsi_ind.value is not None) else None,
        pct_b=float(bb_ind.value) if (bb_ind and bb_ind.valid and bb_ind.value is not None) else None,
        option_chain=option_chain,
    )

    if trade is None:
        return CreditSpreadWatchItem(
            symbol=core.symbol,
            book=book,
            regime=regime,
            trend_score=core.trend.trend_score.value,
            trade=None,
            sleeve=sleeve,
            trend_aligned=False,
            cw_ok=False,
            liquidity_ok=None,
            earnings_clear=False,
            tp_50_btc=None,
            sl_2x_btc=None,
            review_date=None,
            policy_approved=False,
            kelly_blocked_only=False,
            notes=("Unable to construct credit spread estimate.",),
        )

    rc = evaluate_trade_risk(
        core.symbol,
        trade,
        vix=core.index_vix,
        policy=cfg,
        as_of=today,
        earnings_event=earnings_event,
    )
    trend_aligned = _is_credit_spread_trend_aligned(regime, trade)
    cw_ok = (
        trade.credit_to_width_ratio is not None
        and trade.credit_to_width_ratio >= cfg.min_credit_to_width_ratio
    )
    if not cw_ok:
        cw_txt = f"{trade.credit_to_width_ratio:.3f}" if trade.credit_to_width_ratio is not None else "N/A"
        notes.append(f"C/W {cw_txt} < {cfg.min_credit_to_width_ratio:.2f}")

    liquidity_ok: bool | None
    if trade.pricing_source == "option_chain":
        spr_ok = (
            trade.max_leg_spread_pct is not None
            and trade.max_leg_spread_pct <= cfg.max_bid_ask_spread_pct
        )
        oi_ok = (
            trade.min_leg_open_interest is not None
            and trade.min_leg_open_interest >= cfg.min_option_open_interest
        )
        liquidity_ok = spr_ok and oi_ok
        if not spr_ok:
            notes.append(f"Spread {trade.max_leg_spread_pct}% > {cfg.max_bid_ask_spread_pct}%")
        if not oi_ok:
            notes.append(f"OI {trade.min_leg_open_interest} < {cfg.min_option_open_interest}")
    else:
        liquidity_ok = None
        notes.append("BS theoretical — verify live bid/ask & OI")

    if is_index_or_etf(core.symbol):
        earnings_clear = True
    elif earnings_event is None or earnings_event.status == EarningsStatus.UNAVAILABLE:
        earnings_clear = False
        notes.append("Earnings unavailable (fail-closed)")
    else:
        in_bo, bo_reason = is_within_earnings_blackout(
            earnings_event,
            as_of=today,
            pre_days=cfg.earnings_blackout_pre_days,
            post_days=cfg.earnings_blackout_post_days,
            expiration=trade.expiration,
            block_if_spanning_expiration=cfg.block_short_gamma_spanning_earnings,
        )
        earnings_clear = not in_bo
        if in_bo and bo_reason:
            notes.append(bo_reason)

    est_credit = max(0.0, -trade.net_premium)
    tp_50 = round(est_credit * 0.50, 2) if est_credit > 0 else None
    sl_2x = round(est_credit * 2.00, 2) if est_credit > 0 else None
    review_dt = max(today, trade.expiration - timedelta(days=sleeve.credit_review_dte))

    non_kelly_breaches = [
        b for b in rc.breaches if not b.startswith("Position sizing returned 0% allocation:")
    ]
    kelly_blocked_only = (not rc.approved) and len(non_kelly_breaches) == 0 and len(rc.breaches) > 0
    if kelly_blocked_only:
        notes.append("Only blocked by conservative 0% Kelly heuristic")

    return CreditSpreadWatchItem(
        symbol=core.symbol,
        book=book,
        regime=regime,
        trend_score=core.trend.trend_score.value,
        trade=trade,
        sleeve=sleeve,
        trend_aligned=trend_aligned,
        cw_ok=cw_ok,
        liquidity_ok=liquidity_ok,
        earnings_clear=earnings_clear,
        tp_50_btc=tp_50,
        sl_2x_btc=sl_2x,
        review_date=review_dt,
        policy_approved=rc.approved,
        kelly_blocked_only=kelly_blocked_only,
        notes=tuple(notes),
    )


@dataclass(frozen=True, slots=True)
class DebitCreditPair:
    """Balanced same-currency-book pair combining one debit spread and one credit spread."""

    book: CurrencyBook
    debit_symbol: str
    debit_strategy: str
    debit_expiration: date
    credit_symbol: str
    credit_expiration: date
    net_delta_sum: float
    net_vega_sum: float
    debit_risk_per_unit: float
    credit_risk_per_unit: float
    rationale: str


_DEBIT_STRATEGIES = frozenset({StrategyType.CALL_DEBIT_SPREAD, StrategyType.PUT_DEBIT_SPREAD})


def suggest_debit_credit_pairs(
    approved_cores: Sequence[CoreAnalysisResult],
    credit_watchlist: Sequence[CreditSpreadWatchItem],
    *,
    max_pairs: int = 3,
) -> tuple[DebitCreditPair, ...]:
    """Suggest balanced debit + credit pairs within the same currency book (INR or USD)."""
    debit_candidates = [
        c
        for c in approved_cores
        if c.risk_check.approved
        and c.estimated_trade is not None
        and c.estimated_trade.strategy in _DEBIT_STRATEGIES
    ]
    credit_candidates = [
        w
        for w in credit_watchlist
        if w.market_rules_pass and w.trade is not None
    ]

    pairs: list[DebitCreditPair] = []
    for d in debit_candidates:
        d_trade = d.estimated_trade
        if d_trade is None:
            continue
        d_book = infer_currency_book(d.symbol)
        for c in credit_candidates:
            c_trade = c.trade
            if c_trade is None or c.book != d_book or c.symbol == d.symbol:
                continue
            # Prefer offsetting delta signs for natural balance (e.g., long call debit + bear call credit)
            if d_trade.net_delta * c_trade.net_delta >= 0.0:
                continue
            net_d = round(d_trade.net_delta + c_trade.net_delta, 3)
            net_v = round(d_trade.net_vega + c_trade.net_vega, 3)
            pairs.append(
                DebitCreditPair(
                    book=d_book,
                    debit_symbol=d.symbol,
                    debit_strategy=d_trade.strategy.value,
                    debit_expiration=d_trade.expiration,
                    credit_symbol=c.symbol,
                    credit_expiration=c_trade.expiration,
                    net_delta_sum=net_d,
                    net_vega_sum=net_v,
                    debit_risk_per_unit=round(max(0.0, d_trade.margin_required), 2),
                    credit_risk_per_unit=round(max(0.0, c_trade.margin_required), 2),
                    rationale=(
                        f"{d.symbol} ({d_trade.strategy.value}, +{d_trade.net_vega:.2f} vega) "
                        f"offsets {c.symbol} (credit_spread, {c_trade.net_vega:.2f} vega); "
                        f"net Δ={net_d:+.3f}, net ν={net_v:+.3f}."
                    ),
                )
            )

    pairs.sort(key=lambda p: (abs(p.net_delta_sum), -p.net_vega_sum))
    return tuple(pairs[: max(0, max_pairs)])
