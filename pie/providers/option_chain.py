"""Structured option-chain providers for U.S. (Yahoo v7) and Indian (NSE) markets.

Never fills missing bid, ask, IV, OI, or volume with 0. Missing values stay ``None``
so downstream pricing, skew, and risk-policy checks can fail closed truthfully.
"""

from abc import abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
import json
import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote
from urllib.request import Request, urlopen

import structlog

from pie.providers.interfaces import Provider
from pie.providers.yahoo import HTTPClient, YahooSessionClient

logger = structlog.get_logger(__name__)

YAHOO_OPTIONS_URL = "https://query2.finance.yahoo.com/v7/finance/options"
NSE_BASE_URL = "https://www.nseindia.com"
NSE_INDICES = frozenset({"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"})
NSE_INDEX_ALIASES = {
    "NSEI": "NIFTY",
    "NIFTY50": "NIFTY",
    "NIFTY 50": "NIFTY",
    "NSEBANK": "BANKNIFTY",
    "NIFTY_FIN_SERVICE": "FINNIFTY",
    "NIFTYFINSERVICE": "FINNIFTY",
    "NSEMDCP50": "MIDCPNIFTY",
}
_VALID_NSE_SYMBOL_RE = re.compile(r"^[A-Z0-9&_-]{1,30}$")
_NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}


def _optional_float(raw: object) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return val if math.isfinite(val) else None


def _optional_nonneg_int(raw: object) -> int | None:
    val = _optional_float(raw)
    if val is None or val < 0:
        return None
    return int(round(val))


@dataclass(frozen=True, slots=True)
class OptionQuote:
    """Single listed option contract quote with nullable market fields."""

    strike: float
    right: str  # "call" or "put"
    bid: float | None = None
    ask: float | None = None
    ltp: float | None = None
    iv: float | None = None  # Annualized implied volatility in % (e.g. 18.5)
    oi: int | None = None
    volume: int | None = None
    delta: float | None = None
    expiration: date | None = None
    contract_symbol: str | None = None

    @property
    def mid(self) -> float | None:
        """Return valid mid-price from non-crossed bid/ask, else None."""
        if self.bid is None or self.ask is None:
            return None
        if self.bid < 0.0 or self.ask < self.bid:
            return None
        mid_val = (self.bid + self.ask) / 2.0
        return round(mid_val, 4) if mid_val > 0.0 else None

    @property
    def spread_pct(self) -> float | None:
        """Return bid-ask spread as a percentage of mid-price, else None."""
        mid_val = self.mid
        if mid_val is None or mid_val <= 0.0 or self.bid is None or self.ask is None:
            return None
        return round(((self.ask - self.bid) / mid_val) * 100.0, 2)


@dataclass(frozen=True, slots=True)
class OptionChainSnapshot:
    """Point-in-time option chain snapshot for one expiration."""

    symbol: str
    underlying_price: float
    expiration: date
    lot_size: int | None
    source: str
    captured_at: datetime
    quotes: tuple[OptionQuote, ...]
    is_live: bool = True

    def find_quote(self, right: str, strike: float, *, tol: float = 1e-4) -> OptionQuote | None:
        """Return the quote matching ``right`` and ``strike`` within ``tol``."""
        target_right = right.strip().lower()
        for q in self.quotes:
            if q.right == target_right and abs(q.strike - strike) <= tol:
                return q
        return None


class OptionChainProvider(Provider):
    """Abstract contract for live/snapshot option-chain providers."""

    @abstractmethod
    def fetch_option_chain(
        self,
        symbol: str,
        *,
        target_dte: int = 37,
        min_dte: int = 21,
        max_dte: int = 65,
        as_of: date | None = None,
    ) -> OptionChainSnapshot | None:
        """Fetch an option-chain snapshot near ``target_dte``, or None if unavailable."""


class YahooOptionChainProvider(OptionChainProvider):
    """Yahoo Finance v7 option-chain provider for U.S. equities and ETFs."""

    def __init__(self, http_client: HTTPClient | YahooSessionClient | None = None) -> None:
        self._http_client = http_client or YahooSessionClient()

    @property
    def name(self) -> str:
        return "yahoo_option_chain"

    @staticmethod
    def _select_expiry(
        expiration_epochs: list[int],
        *,
        today: date,
        target_dte: int,
        min_dte: int,
        max_dte: int,
    ) -> int | None:
        if not expiration_epochs:
            return None
        candidates: list[tuple[int, int]] = []
        for epoch in expiration_epochs:
            exp_date = datetime.fromtimestamp(int(epoch), tz=UTC).date()
            dte = (exp_date - today).days
            if dte > 0:
                candidates.append((int(epoch), dte))
        if not candidates:
            return None
        in_window = [(ep, dte) for ep, dte in candidates if min_dte <= dte <= max_dte]
        pool = in_window if in_window else candidates
        best_epoch, _ = min(pool, key=lambda pair: abs(pair[1] - target_dte))
        return best_epoch

    @staticmethod
    def _parse_contract(raw: Mapping[str, Any], right: str, fallback_exp: date) -> OptionQuote | None:
        strike = _optional_float(raw.get("strike"))
        if strike is None or strike <= 0.0:
            return None
        bid = _optional_float(raw.get("bid"))
        ask = _optional_float(raw.get("ask"))
        if bid is not None and bid < 0.0:
            bid = None
        if ask is not None and ask < 0.0:
            ask = None
        ltp = _optional_float(raw.get("lastPrice"))
        iv_raw = _optional_float(raw.get("impliedVolatility"))
        iv_pct = round(iv_raw * 100.0, 2) if (iv_raw is not None and iv_raw > 0.0) else None
        oi = _optional_nonneg_int(raw.get("openInterest"))
        vol = _optional_nonneg_int(raw.get("volume"))
        exp_epoch = raw.get("expiration")
        exp_date = (
            datetime.fromtimestamp(int(exp_epoch), tz=UTC).date()
            if isinstance(exp_epoch, (int, float))
            else fallback_exp
        )
        contract_sym = raw.get("contractSymbol")
        return OptionQuote(
            strike=strike,
            right=right,
            bid=bid,
            ask=ask,
            ltp=ltp if (ltp is not None and ltp > 0.0) else None,
            iv=iv_pct,
            oi=oi,
            volume=vol,
            delta=None,
            expiration=exp_date,
            contract_symbol=str(contract_sym) if contract_sym else None,
        )

    def fetch_option_chain(
        self,
        symbol: str,
        *,
        target_dte: int = 37,
        min_dte: int = 21,
        max_dte: int = 65,
        as_of: date | None = None,
    ) -> OptionChainSnapshot | None:
        sym = symbol.strip().upper()
        today = as_of or datetime.now(UTC).date()
        url = f"{YAHOO_OPTIONS_URL}/{quote(sym, safe='')}"
        try:
            resp = self._http_client.get(url, params={})
            if resp.status_code != 200:
                logger.warning("yahoo_option_chain_http_error", symbol=sym, status=resp.status_code)
                return None
            payload = resp.json()
            if not isinstance(payload, dict):
                return None
            results = payload.get("optionChain", {}).get("result") or []
            if not results or not isinstance(results[0], dict):
                return None
            first = results[0]
            exp_epochs = [int(e) for e in (first.get("expirationDates") or [])]
            chosen_epoch = self._select_expiry(
                exp_epochs,
                today=today,
                target_dte=target_dte,
                min_dte=min_dte,
                max_dte=max_dte,
            )
            if chosen_epoch is None:
                return None

            # Fetch target expiration chain if different from first returned block
            options_blocks = first.get("options") or []
            current_exp = (
                int(options_blocks[0].get("expirationDate", 0))
                if options_blocks and isinstance(options_blocks[0], dict)
                else 0
            )
            if current_exp != chosen_epoch:
                resp2 = self._http_client.get(url, params={"date": str(chosen_epoch)})
                if resp2.status_code == 200:
                    payload2 = resp2.json()
                    if isinstance(payload2, dict):
                        res2 = payload2.get("optionChain", {}).get("result") or []
                        if res2 and isinstance(res2[0], dict):
                            first = res2[0]
                            options_blocks = first.get("options") or []

            if not options_blocks or not isinstance(options_blocks[0], dict):
                return None
            quote_meta = first.get("quote") or {}
            spot = _optional_float(quote_meta.get("regularMarketPrice"))
            if spot is None or spot <= 0.0:
                return None

            block = options_blocks[0]
            exp_date = datetime.fromtimestamp(int(block.get("expirationDate", chosen_epoch)), tz=UTC).date()
            quotes: list[OptionQuote] = []
            contract_sizes: set[str] = set()
            for right, key in (("call", "calls"), ("put", "puts")):
                for raw_c in block.get(key) or []:
                    if not isinstance(raw_c, Mapping):
                        continue
                    cs = raw_c.get("contractSize")
                    if isinstance(cs, str):
                        contract_sizes.add(cs.upper())
                    parsed = self._parse_contract(raw_c, right, exp_date)
                    if parsed is not None:
                        quotes.append(parsed)
            if not quotes:
                return None
            # Standard OCC equity/ETF option contract multiplier is 100 when REGULAR
            lot_size = 100 if contract_sizes == {"REGULAR"} else None
            return OptionChainSnapshot(
                symbol=sym,
                underlying_price=spot,
                expiration=exp_date,
                lot_size=lot_size,
                source="yahoo_v7",
                captured_at=datetime.now(UTC),
                quotes=tuple(quotes),
                is_live=True,
            )
        except Exception as exc:
            logger.warning("yahoo_option_chain_failed", symbol=sym, error=str(exc))
            return None


def _clean_nse_symbol(symbol: str) -> str:
    cleaned = symbol.strip().upper().replace("^", "")
    if cleaned.endswith(".NS") or cleaned.endswith(".BO"):
        cleaned = cleaned[:-3]
    cleaned = NSE_INDEX_ALIASES.get(cleaned, cleaned)
    if not _VALID_NSE_SYMBOL_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid NSE symbol format: {symbol!r}")
    return cleaned


class NSEOptionChainProvider(OptionChainProvider):
    """NSE India option-chain provider (fails closed on HTTP blocks or missing data)."""

    def __init__(self, timeout_seconds: float = 6.0) -> None:
        self.timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        return "nse_option_chain"

    def _get_cookies(self) -> str | None:
        try:
            req = Request(NSE_BASE_URL, headers=_NSE_HEADERS)
            with urlopen(req, timeout=self.timeout_seconds) as resp:
                raw_cookies = resp.headers.get_all("Set-Cookie") or []
            if not raw_cookies:
                return None
            return "; ".join(c.split(";", 1)[0].strip() for c in raw_cookies if c)
        except Exception:
            return None

    @staticmethod
    def _parse_nse_payload(
        symbol: str,
        raw_data: Mapping[str, Any],
        *,
        today: date,
        target_dte: int,
        min_dte: int,
        max_dte: int,
    ) -> OptionChainSnapshot | None:
        records = raw_data.get("records")
        if not isinstance(records, Mapping):
            return None
        spot = _optional_float(records.get("underlyingValue"))
        if spot is None or spot <= 0.0:
            return None
        data_list = records.get("data") or []
        if not isinstance(data_list, list):
            return None

        by_expiry: dict[date, list[Mapping[str, Any]]] = {}
        for item in data_list:
            if not isinstance(item, Mapping):
                continue
            exp_str = item.get("expiryDate")
            if not isinstance(exp_str, str):
                continue
            try:
                exp_dt = datetime.strptime(exp_str.strip(), "%d-%b-%Y").date()
            except ValueError:
                continue
            if (exp_dt - today).days <= 0:
                continue
            by_expiry.setdefault(exp_dt, []).append(item)

        if not by_expiry:
            return None
        in_window = [d for d in by_expiry if min_dte <= (d - today).days <= max_dte]
        pool = in_window if in_window else list(by_expiry.keys())
        chosen_exp = min(pool, key=lambda d: abs((d - today).days - target_dte))

        quotes: list[OptionQuote] = []
        lot_size: int | None = None
        for item in by_expiry[chosen_exp]:
            strike = _optional_float(item.get("strikePrice"))
            if strike is None or strike <= 0.0:
                continue
            for right, key in (("call", "CE"), ("put", "PE")):
                leg = item.get(key)
                if not isinstance(leg, Mapping):
                    continue
                if lot_size is None:
                    ml = _optional_nonneg_int(leg.get("marketLot"))
                    if ml is not None and ml > 0:
                        lot_size = ml
                bid = _optional_float(leg.get("buyPrice1"))
                ask = _optional_float(leg.get("sellPrice1"))
                ltp = _optional_float(leg.get("lastPrice"))
                iv = _optional_float(leg.get("impliedVolatility"))
                oi = _optional_nonneg_int(leg.get("openInterest"))
                vol = _optional_nonneg_int(leg.get("totalTradedVolume"))
                quotes.append(
                    OptionQuote(
                        strike=strike,
                        right=right,
                        bid=bid if (bid is not None and bid >= 0.0) else None,
                        ask=ask if (ask is not None and ask >= 0.0) else None,
                        ltp=ltp if (ltp is not None and ltp > 0.0) else None,
                        iv=iv if (iv is not None and iv > 0.0) else None,
                        oi=oi,
                        volume=vol,
                        delta=None,
                        expiration=chosen_exp,
                        contract_symbol=None,
                    )
                )
        if not quotes:
            return None
        return OptionChainSnapshot(
            symbol=symbol,
            underlying_price=spot,
            expiration=chosen_exp,
            lot_size=lot_size,
            source="nse_live",
            captured_at=datetime.now(UTC),
            quotes=tuple(quotes),
            is_live=True,
        )

    def fetch_option_chain(
        self,
        symbol: str,
        *,
        target_dte: int = 37,
        min_dte: int = 21,
        max_dte: int = 65,
        as_of: date | None = None,
    ) -> OptionChainSnapshot | None:
        try:
            clean_sym = _clean_nse_symbol(symbol)
        except ValueError:
            return None
        endpoint = "option-chain-indices" if clean_sym in NSE_INDICES else "option-chain-equities"
        url = f"{NSE_BASE_URL}/api/{endpoint}?symbol={quote(clean_sym, safe='')}"
        try:
            req = Request(url, headers=_NSE_HEADERS)
            cookies = self._get_cookies()
            if cookies:
                req.add_header("Cookie", cookies)
            with urlopen(req, timeout=self.timeout_seconds) as resp:
                raw_data = json.loads(resp.read().decode("utf-8"))
            if not isinstance(raw_data, Mapping):
                return None
            return self._parse_nse_payload(
                symbol.strip().upper(),
                raw_data,
                today=as_of or datetime.now(UTC).date(),
                target_dte=target_dte,
                min_dte=min_dte,
                max_dte=max_dte,
            )
        except Exception as exc:
            logger.warning("nse_option_chain_unavailable", symbol=clean_sym, error=str(exc))
            return None


class LocalOptionChainSnapshotProvider(OptionChainProvider):
    """Read-only JSON snapshot adapter for exported broker/exchange option chains.

    Expects ``<storage_dir>/<SAFE_SYMBOL>.json`` containing ``underlying_price``,
    ``expiration`` (ISO date), optional ``lot_size`` / ``source`` / ``is_live``, and
    ``quotes`` list with nullable ``bid``/``ask``/``ltp``/``iv``/``oi``/``volume``/``delta``.
    Allows Zerodha Kite / Upstox / Angel One / exchange exports to feed the engine
    without storing live broker credentials inside this repository.
    """

    def __init__(self, storage_dir: Path = Path("data/option_chains")) -> None:
        self.storage_dir = storage_dir

    @property
    def name(self) -> str:
        return "local_option_chain_snapshot"

    def fetch_option_chain(
        self,
        symbol: str,
        *,
        target_dte: int = 37,
        min_dte: int = 21,
        max_dte: int = 65,
        as_of: date | None = None,
    ) -> OptionChainSnapshot | None:
        del target_dte, min_dte, max_dte
        sym = symbol.strip().upper()
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", sym).strip("_")
        path = self.storage_dir / f"{safe}.json"
        if not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, Mapping):
                return None
            spot = _optional_float(raw.get("underlying_price"))
            exp_raw = raw.get("expiration")
            if spot is None or spot <= 0.0 or not isinstance(exp_raw, str):
                return None
            exp_dt = date.fromisoformat(exp_raw.strip())
            today = as_of or datetime.now(UTC).date()
            if exp_dt <= today:
                return None
            quotes: list[OptionQuote] = []
            for item in raw.get("quotes") or []:
                if not isinstance(item, Mapping):
                    continue
                strike = _optional_float(item.get("strike"))
                right_raw = str(item.get("right", "")).strip().lower()
                if strike is None or strike <= 0.0 or right_raw not in ("call", "put"):
                    continue
                quotes.append(
                    OptionQuote(
                        strike=strike,
                        right=right_raw,
                        bid=_optional_float(item.get("bid")),
                        ask=_optional_float(item.get("ask")),
                        ltp=_optional_float(item.get("ltp")),
                        iv=_optional_float(item.get("iv")),
                        oi=_optional_nonneg_int(item.get("oi")),
                        volume=_optional_nonneg_int(item.get("volume")),
                        delta=_optional_float(item.get("delta")),
                        expiration=exp_dt,
                        contract_symbol=(
                            str(item["contract_symbol"]) if item.get("contract_symbol") else None
                        ),
                    )
                )
            if not quotes:
                return None
            cap_raw = raw.get("captured_at")
            captured = (
                datetime.fromisoformat(str(cap_raw))
                if cap_raw
                else datetime.now(UTC)
            )
            lot_raw = _optional_nonneg_int(raw.get("lot_size"))
            return OptionChainSnapshot(
                symbol=sym,
                underlying_price=spot,
                expiration=exp_dt,
                lot_size=lot_raw if (lot_raw is not None and lot_raw > 0) else None,
                source=str(raw.get("source") or self.name),
                captured_at=captured,
                quotes=tuple(quotes),
                is_live=bool(raw.get("is_live", False)),
            )
        except Exception as exc:
            logger.warning("local_option_chain_load_failed", path=str(path), error=str(exc))
            return None


def fetch_option_chain(
    symbol: str,
    *,
    target_dte: int = 37,
    min_dte: int = 21,
    max_dte: int = 65,
    as_of: date | None = None,
    indian_provider: OptionChainProvider | None = None,
    us_provider: OptionChainProvider | None = None,
    snapshot_dir: Path = Path("data/option_chains"),
) -> OptionChainSnapshot | None:
    """Route option-chain lookup strictly to NSE (INR) or Yahoo v7 (USD).

    Falls back to a read-only ``LocalOptionChainSnapshotProvider`` snapshot file
    when the live endpoint is unavailable (never fabricates quotes).
    """
    sym = symbol.strip().upper()
    is_indian = (
        sym.endswith(".NS")
        or sym.endswith(".BO")
        or sym.startswith("^NSE")
        or sym.startswith("^BSE")
        or "NIFTY" in sym
    )
    provider: OptionChainProvider = (
        (indian_provider or NSEOptionChainProvider())
        if is_indian
        else (us_provider or YahooOptionChainProvider())
    )
    chain = provider.fetch_option_chain(
        sym,
        target_dte=target_dte,
        min_dte=min_dte,
        max_dte=max_dte,
        as_of=as_of,
    )
    if chain is not None:
        return chain
    return LocalOptionChainSnapshotProvider(storage_dir=snapshot_dir).fetch_option_chain(
        sym,
        target_dte=target_dte,
        min_dte=min_dte,
        max_dte=max_dte,
        as_of=as_of,
    )
