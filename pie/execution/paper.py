"""Read-only / shadow-mode paper execution simulator (zero live broker access)."""

from datetime import UTC, date, datetime
from uuid import uuid4

from pie.core.models import DomainModel
from pie.market.trade_estimate import EstimatedTrade
from pie.risk.ledger import LedgerPosition, PortfolioLedger
from pie.risk.policy import RiskCheckResult, RiskPolicy, evaluate_trade_risk


class PaperOrderResult(DomainModel):
    """Outcome of a simulated shadow/paper trade submission."""

    executed: bool
    mode: str = "paper"
    position_id: str | None = None
    risk_check: RiskCheckResult
    simulated_fill_premium: float | None = None
    slippage_cost: float = 0.0
    message: str


class PaperExecutionSimulator:
    """Simulates fills with slippage against ``PortfolioLedger`` without live trading."""

    def __init__(
        self,
        ledger: PortfolioLedger,
        policy: RiskPolicy | None = None,
        *,
        slippage_bps: float = 10.0,
    ) -> None:
        self.ledger = ledger
        self.policy = policy or RiskPolicy()
        self.slippage_bps = slippage_bps

    def submit_shadow_trade(
        self,
        symbol: str,
        trade: EstimatedTrade | None,
        *,
        vix: float | None = None,
        sector: str = "unknown",
        lot_size: int = 1,
        lots: int = 1,
        as_of: date | None = None,
    ) -> PaperOrderResult:
        """Gate every simulated trade through non-bypassable ``RiskPolicy`` before recording."""
        if trade is None:
            check = evaluate_trade_risk(symbol, None, vix=vix, policy=self.policy, as_of=as_of)
            return PaperOrderResult(
                executed=False,
                risk_check=check,
                message="Rejected: no trade estimate supplied.",
            )

        from pie.risk.policy import infer_currency_book

        book = infer_currency_book(symbol)
        portfolio = self.ledger.build_risk_state(book)
        per_unit_max_loss = max(0.0, trade.margin_required)
        total_max_loss = per_unit_max_loss * lot_size * lots

        check = evaluate_trade_risk(
            symbol,
            trade,
            vix=vix,
            portfolio=portfolio,
            policy=self.policy,
            sector=sector,
            trade_max_loss=total_max_loss,
            as_of=as_of,
        )
        if not check.approved:
            return PaperOrderResult(
                executed=False,
                risk_check=check,
                message=f"Blocked by RiskPolicy: {'; '.join(check.breaches)}",
            )

        # Adverse slippage: pay slightly more on debit, collect slightly less on credit
        slip_per_unit = abs(trade.spot_price) * (self.slippage_bps / 10000.0) * max(1, len(trade.legs)) * 0.05
        fill_premium = round(trade.net_premium + slip_per_unit, 2)
        total_slippage = round(slip_per_unit * lot_size * lots, 2)

        pos_id = f"paper-{symbol.upper()}-{datetime.now(UTC).strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:6]}"
        position = LedgerPosition(
            position_id=pos_id,
            symbol=symbol.upper(),
            book=book,
            strategy=trade.strategy.value,
            sector=sector,
            legs=trade.legs,
            expiration=trade.expiration.isoformat(),
            lot_size=lot_size,
            lots=lots,
            entry_net_premium=fill_premium,
            margin_used=round(total_max_loss, 2),
            max_loss=round(total_max_loss, 2),
            net_delta_dollars_1pct=round(trade.net_delta * trade.spot_price * 0.01 * lot_size * lots, 2),
            net_vega_dollars_1pt=round(trade.net_vega * lot_size * lots, 2),
        )
        self.ledger.record_open(position)
        return PaperOrderResult(
            executed=True,
            position_id=pos_id,
            risk_check=check,
            simulated_fill_premium=fill_premium,
            slippage_cost=total_slippage,
            message=f"Paper trade recorded: {pos_id} ({book.value}, {lots}x{lot_size}).",
        )
