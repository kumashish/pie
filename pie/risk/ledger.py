"""Persistent multi-leg portfolio ledger isolated from per-symbol signal cache."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field

from pie.core.models import DomainModel
from pie.market.trade_estimate import TradeLeg
from pie.risk.policy import CurrencyBook, PortfolioRiskState


class LedgerPosition(DomainModel):
    """Immutable entry snapshot for an open multi-leg position."""

    position_id: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    book: CurrencyBook
    strategy: str = Field(min_length=1)
    sector: str = "unknown"
    legs: tuple[TradeLeg, ...]
    expiration: str = Field(min_length=8)
    lot_size: int = Field(default=1, ge=1)
    lots: int = Field(default=1, ge=1)
    entry_net_premium: float  # Signed: positive = debit paid, negative = credit received
    margin_used: float = Field(ge=0.0)
    max_loss: float = Field(ge=0.0)
    opened_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    status: Literal["open", "closed"] = "open"
    closed_at: str | None = None
    exit_reason: str | None = None
    realized_pnl: float | None = None
    net_delta_dollars_1pct: float = 0.0
    net_vega_dollars_1pt: float = 0.0


class BookAccount(DomainModel):
    """Account capital & collateral state for one isolated currency book."""

    book: CurrencyBook
    nlv: float = Field(gt=0.0)
    peak_nlv: float = Field(gt=0.0)
    cash_available: float = Field(ge=0.0)
    collateral_haircut_pct: float = Field(default=10.0, ge=0.0, le=100.0)
    daily_pnl_pct: float = 0.0
    weekly_pnl_pct: float = 0.0


class PortfolioLedger:
    """JSON-backed ledger storing open/closed positions separately from signal cache."""

    def __init__(self, ledger_dir: Path = Path("state/ledger")) -> None:
        self.ledger_dir = ledger_dir
        self.ledger_dir.mkdir(parents=True, exist_ok=True)

    def _positions_path(self, book: CurrencyBook) -> Path:
        return self.ledger_dir / f"positions_{book.value.lower()}.json"

    def _account_path(self, book: CurrencyBook) -> Path:
        return self.ledger_dir / f"account_{book.value.lower()}.json"

    def save_account(self, account: BookAccount) -> None:
        path = self._account_path(account.book)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(account.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(path)

    def load_account(self, book: CurrencyBook) -> BookAccount | None:
        path = self._account_path(book)
        if not path.exists():
            return None
        return BookAccount.model_validate_json(path.read_text(encoding="utf-8"))

    def load_positions(self, book: CurrencyBook, *, open_only: bool = False) -> list[LedgerPosition]:
        path = self._positions_path(book)
        if not path.exists():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        positions = [LedgerPosition.model_validate(item) for item in raw]
        return [p for p in positions if p.status == "open"] if open_only else positions

    def _write_positions(self, book: CurrencyBook, positions: list[LedgerPosition]) -> None:
        path = self._positions_path(book)
        tmp = path.with_suffix(".tmp")
        payload = [p.model_dump(mode="json") for p in positions]
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)

    def record_open(self, position: LedgerPosition) -> None:
        positions = self.load_positions(position.book)
        if any(p.position_id == position.position_id for p in positions):
            raise ValueError(f"Position ID already exists: {position.position_id!r}")
        positions.append(position)
        self._write_positions(position.book, positions)

    def record_close(
        self,
        book: CurrencyBook,
        position_id: str,
        *,
        exit_reason: str,
        realized_pnl: float,
    ) -> LedgerPosition:
        positions = self.load_positions(book)
        updated: list[LedgerPosition] = []
        closed_pos: LedgerPosition | None = None
        for p in positions:
            if p.position_id == position_id and p.status == "open":
                closed_pos = p.model_copy(
                    update={
                        "status": "closed",
                        "closed_at": datetime.now(UTC).isoformat(),
                        "exit_reason": exit_reason,
                        "realized_pnl": round(realized_pnl, 2),
                    }
                )
                updated.append(closed_pos)
            else:
                updated.append(p)
        if closed_pos is None:
            raise KeyError(f"Open position not found: {position_id!r} in {book.value}")
        self._write_positions(book, updated)
        return closed_pos

    def build_risk_state(self, book: CurrencyBook) -> PortfolioRiskState | None:
        """Compute live ``PortfolioRiskState`` directly from ledger account & open positions."""
        account = self.load_account(book)
        if account is None:
            return None
        open_pos = self.load_positions(book, open_only=True)
        margin_used = sum(p.margin_used for p in open_pos)
        sym_risk: dict[str, float] = {}
        sec_risk: dict[str, float] = {}
        delta_pct = 0.0
        vega_pct = 0.0
        for p in open_pos:
            pct = (p.max_loss / account.nlv) * 100.0
            sym_key = p.symbol.upper()
            sym_risk[sym_key] = round(sym_risk.get(sym_key, 0.0) + pct, 4)
            sec_risk[p.sector] = round(sec_risk.get(p.sector, 0.0) + pct, 4)
            delta_pct += (p.net_delta_dollars_1pct / account.nlv) * 100.0
            vega_pct += (p.net_vega_dollars_1pt / account.nlv) * 100.0

        return PortfolioRiskState(
            book=book,
            nlv=account.nlv,
            peak_nlv=max(account.peak_nlv, account.nlv),
            cash_available=account.cash_available,
            margin_used=round(margin_used, 2),
            open_positions=len(open_pos),
            daily_pnl_pct=account.daily_pnl_pct,
            weekly_pnl_pct=account.weekly_pnl_pct,
            underlying_risk_pct=sym_risk,
            sector_risk_pct=sec_risk,
            portfolio_delta_dollars_1pct_nlv=round(delta_pct, 4),
            portfolio_vega_dollars_1pt_nlv=round(vega_pct, 4),
        )
