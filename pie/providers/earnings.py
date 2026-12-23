"""Structured corporate earnings calendar providers & blackout evaluator.

Fails closed (``EarningsStatus.UNAVAILABLE``) when earnings data cannot be fetched
for a single stock. Indices and broad ETFs return ``EarningsStatus.NOT_APPLICABLE``.
"""

from abc import abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

import structlog

from pie.market.vix import INDEX_OR_BROAD_ETF_SYMBOLS, NON_EARNINGS_ETF_SYMBOLS
from pie.providers.interfaces import Provider
from pie.providers.yahoo import HTTPClient, YahooSessionClient

logger = structlog.get_logger(__name__)

YAHOO_QUOTE_SUMMARY_URL = "https://query2.finance.yahoo.com/v10/finance/quoteSummary"


class EarningsStatus(StrEnum):
    """Truthful provenance status for a symbol's next earnings date."""

    CONFIRMED = "confirmed"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class EarningsEvent:
    """Single symbol's upcoming or most recent corporate earnings date."""

    symbol: str
    earnings_date: date | None
    status: EarningsStatus
    source: str
    is_confirmed: bool = False
    detail: str | None = None


def is_index_or_etf(symbol: str) -> bool:
    """Return True when the symbol is an index or ETF with no corporate earnings."""
    sym = symbol.strip().upper()
    return (
        sym in INDEX_OR_BROAD_ETF_SYMBOLS
        or sym in NON_EARNINGS_ETF_SYMBOLS
        or sym.startswith("^")
    )


def is_within_earnings_blackout(
    event: EarningsEvent,
    *,
    as_of: date,
    pre_days: int = 14,
    post_days: int = 2,
    expiration: date | None = None,
    block_if_spanning_expiration: bool = False,
) -> tuple[bool, str | None]:
    """Evaluate 14-day pre / 2-day post (and optional expiration-spanning) earnings blackout.

    Returns ``(in_blackout, reason)``. Indices/ETFs are never blocked.
    """
    if event.status == EarningsStatus.NOT_APPLICABLE:
        return False, None
    if event.status == EarningsStatus.UNAVAILABLE or event.earnings_date is None:
        return True, f"Earnings date unavailable for {event.symbol} ({event.source}) — fail-closed."
    days_until = (event.earnings_date - as_of).days
    tag = "confirmed" if event.is_confirmed else "estimated"
    if -post_days <= days_until <= pre_days:
        if days_until >= 0:
            return (
                True,
                f"Earnings blackout active: {tag} earnings on {event.earnings_date.isoformat()} "
                f"in {days_until}d (pre-blackout window {pre_days}d).",
            )
        return (
            True,
            f"Post-earnings blackout active: {tag} earnings on {event.earnings_date.isoformat()} "
            f"{abs(days_until)}d ago (post-blackout window {post_days}d).",
        )
    if (
        block_if_spanning_expiration
        and expiration is not None
        and as_of <= event.earnings_date <= expiration
    ):
        return (
            True,
            f"Earnings blackout active: {tag} earnings on {event.earnings_date.isoformat()} "
            f"falls before trade expiration {expiration.isoformat()} (short-gamma event risk).",
        )
    return False, None


class EarningsCalendarProvider(Provider):
    """Abstract contract for structured earnings calendar providers."""

    @abstractmethod
    def fetch_next_earnings(self, symbol: str) -> EarningsEvent:
        """Fetch next earnings event for ``symbol`` (never fabricates dates)."""


class StaticEarningsCalendarProvider(EarningsCalendarProvider):
    """Local dictionary or JSON file provider for verified earnings dates."""

    def __init__(
        self,
        entries: Mapping[str, date | str] | None = None,
        *,
        json_path: Path | None = Path("data/earnings_calendar.json"),
    ) -> None:
        self._entries: dict[str, date] = {}
        if entries:
            for sym, val in entries.items():
                parsed = val if isinstance(val, date) else date.fromisoformat(str(val))
                self._entries[sym.strip().upper()] = parsed
        elif json_path is not None and json_path.exists():
            try:
                raw = json.loads(json_path.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping):
                    for sym, val in raw.items():
                        if isinstance(val, str):
                            self._entries[sym.strip().upper()] = date.fromisoformat(val)
            except Exception as exc:
                logger.warning("static_earnings_calendar_load_failed", path=str(json_path), error=str(exc))

    @property
    def name(self) -> str:
        return "static_earnings_calendar"

    def fetch_next_earnings(self, symbol: str) -> EarningsEvent:
        sym = symbol.strip().upper()
        if is_index_or_etf(sym):
            return EarningsEvent(
                symbol=sym,
                earnings_date=None,
                status=EarningsStatus.NOT_APPLICABLE,
                source=self.name,
                is_confirmed=True,
                detail="Index or broad ETF has no corporate earnings.",
            )
        dt = self._entries.get(sym)
        if dt is None:
            return EarningsEvent(
                symbol=sym,
                earnings_date=None,
                status=EarningsStatus.UNAVAILABLE,
                source=self.name,
                detail="Symbol not found in static earnings calendar.",
            )
        return EarningsEvent(
            symbol=sym,
            earnings_date=dt,
            status=EarningsStatus.CONFIRMED,
            source=self.name,
            is_confirmed=True,
        )


class YahooEarningsCalendarProvider(EarningsCalendarProvider):
    """Yahoo Finance quoteSummary ``calendarEvents`` earnings calendar provider."""

    def __init__(self, http_client: HTTPClient | YahooSessionClient | None = None) -> None:
        self._http_client = http_client or YahooSessionClient()

    @property
    def name(self) -> str:
        return "yahoo_earnings_calendar"

    def fetch_next_earnings(self, symbol: str) -> EarningsEvent:
        sym = symbol.strip().upper()
        if is_index_or_etf(sym):
            return EarningsEvent(
                symbol=sym,
                earnings_date=None,
                status=EarningsStatus.NOT_APPLICABLE,
                source=self.name,
                is_confirmed=True,
                detail="Index or broad ETF has no corporate earnings.",
            )
        url = f"{YAHOO_QUOTE_SUMMARY_URL}/{quote(sym, safe='')}"
        try:
            resp = self._http_client.get(url, params={"modules": "calendarEvents"})
            if resp.status_code != 200:
                return EarningsEvent(
                    symbol=sym,
                    earnings_date=None,
                    status=EarningsStatus.UNAVAILABLE,
                    source=self.name,
                    detail=f"HTTP {resp.status_code} from Yahoo quoteSummary.",
                )
            payload = resp.json()
            if not isinstance(payload, Mapping):
                return EarningsEvent(
                    symbol=sym,
                    earnings_date=None,
                    status=EarningsStatus.UNAVAILABLE,
                    source=self.name,
                    detail="Invalid JSON payload.",
                )
            results = payload.get("quoteSummary", {}).get("result") or []
            if not results or not isinstance(results[0], Mapping):
                return EarningsEvent(
                    symbol=sym,
                    earnings_date=None,
                    status=EarningsStatus.UNAVAILABLE,
                    source=self.name,
                    detail="Empty quoteSummary result.",
                )
            earnings = (results[0].get("calendarEvents") or {}).get("earnings") or {}
            dates_list = earnings.get("earningsDate") or []
            if not dates_list or not isinstance(dates_list[0], Mapping):
                return EarningsEvent(
                    symbol=sym,
                    earnings_date=None,
                    status=EarningsStatus.UNAVAILABLE,
                    source=self.name,
                    detail="No earningsDate reported.",
                )
            first_entry: Mapping[str, Any] = dates_list[0]
            parsed_date: date | None = None
            fmt = first_entry.get("fmt")
            raw_epoch = first_entry.get("raw")
            if isinstance(fmt, str):
                try:
                    parsed_date = date.fromisoformat(fmt.strip())
                except ValueError:
                    parsed_date = None
            if parsed_date is None and isinstance(raw_epoch, (int, float)):
                parsed_date = datetime.fromtimestamp(int(raw_epoch), tz=UTC).date()
            if parsed_date is None:
                return EarningsEvent(
                    symbol=sym,
                    earnings_date=None,
                    status=EarningsStatus.UNAVAILABLE,
                    source=self.name,
                    detail="Unparseable earningsDate entry.",
                )
            is_est = bool(earnings.get("isEarningsDateEstimate", True))
            return EarningsEvent(
                symbol=sym,
                earnings_date=parsed_date,
                status=EarningsStatus.ESTIMATED if is_est else EarningsStatus.CONFIRMED,
                source=self.name,
                is_confirmed=not is_est,
            )
        except Exception as exc:
            logger.warning("yahoo_earnings_fetch_failed", symbol=sym, error=str(exc))
            return EarningsEvent(
                symbol=sym,
                earnings_date=None,
                status=EarningsStatus.UNAVAILABLE,
                source=self.name,
                detail=str(exc),
            )


class CompositeEarningsCalendarProvider(EarningsCalendarProvider):
    """Checks verified static calendar first, then falls back to live Yahoo."""

    def __init__(
        self,
        static_provider: EarningsCalendarProvider | None = None,
        live_provider: EarningsCalendarProvider | None = None,
    ) -> None:
        self._static = static_provider or StaticEarningsCalendarProvider()
        self._live = live_provider or YahooEarningsCalendarProvider()

    @property
    def name(self) -> str:
        return "composite_earnings_calendar"

    def fetch_next_earnings(self, symbol: str) -> EarningsEvent:
        sym = symbol.strip().upper()
        if is_index_or_etf(sym):
            return EarningsEvent(
                symbol=sym,
                earnings_date=None,
                status=EarningsStatus.NOT_APPLICABLE,
                source=self.name,
                is_confirmed=True,
                detail="Index or broad ETF has no corporate earnings.",
            )
        static_ev = self._static.fetch_next_earnings(sym)
        if static_ev.status in {EarningsStatus.CONFIRMED, EarningsStatus.ESTIMATED}:
            return static_ev
        return self._live.fetch_next_earnings(sym)
