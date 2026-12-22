"""Yahoo Finance implementation of the market-data provider contract."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import polars as pl
import structlog

from pie.market_data.exceptions import MarketDataError, ProviderUnavailable
from pie.providers.interfaces import MarketDataProvider

logger = structlog.get_logger(__name__)

YAHOO_CHART_URL = "https://query2.finance.yahoo.com/v8/finance/chart"


class HTTPResponse(Protocol):
    """Minimal HTTP response contract required by YahooFinanceProvider."""

    @property
    def status_code(self) -> int:
        """Return the HTTP status code."""

    def json(self) -> object:
        """Decode the response body as JSON."""


class HTTPClient(Protocol):
    """Minimal injected HTTP client contract."""

    def get(self, url: str, *, params: Mapping[str, str]) -> HTTPResponse:
        """Issue an HTTP GET request."""


@dataclass(frozen=True, slots=True)
class JSONResponse:
    """In-memory HTTP response suitable for the provider response contract."""

    status_code: int
    payload: object

    def json(self) -> object:
        """Return the decoded JSON payload."""
        return self.payload


@dataclass(frozen=True, slots=True)
class UrllibHTTPClient:
    """Standard-library HTTP client used by the CLI composition root."""

    timeout_seconds: float = 10.0

    def get(self, url: str, *, params: Mapping[str, str]) -> HTTPResponse:
        """Issue a GET request and decode its JSON response."""
        request_url = f"{url}?{urlencode(params)}"
        request = Request(request_url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                return JSONResponse(
                    status_code=response.status, payload=json.loads(response.read())
                )
        except HTTPError as error:
            return JSONResponse(status_code=error.code, payload={})


class YahooSessionClient:
    """Cookie + crumb authenticated Yahoo Finance HTTP client (standard library)."""

    _DEFAULT_UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )

    def __init__(self, timeout_seconds: float = 10.0) -> None:
        self.timeout_seconds = timeout_seconds
        self._cookie: str | None = None
        self._crumb: str | None = None

    def _ensure_session(self) -> tuple[str | None, str | None]:
        if self._cookie and self._crumb:
            return self._cookie, self._crumb
        try:
            req = Request("https://fc.yahoo.com/", headers={"User-Agent": self._DEFAULT_UA})
            try:
                with urlopen(req, timeout=self.timeout_seconds) as resp:
                    raw_cookies = resp.headers.get_all("Set-Cookie") or []
            except HTTPError as err:
                raw_cookies = err.headers.get_all("Set-Cookie") or []
            cookie = "; ".join(c.split(";", 1)[0].strip() for c in raw_cookies if c)
            if not cookie:
                return None, None
            crumb_req = Request(
                "https://query2.finance.yahoo.com/v1/test/getcrumb",
                headers={"User-Agent": self._DEFAULT_UA, "Cookie": cookie},
            )
            with urlopen(crumb_req, timeout=self.timeout_seconds) as crumb_resp:
                crumb = crumb_resp.read().decode("utf-8").strip()
            if not crumb:
                return None, None
            self._cookie = cookie
            self._crumb = crumb
            return cookie, crumb
        except Exception:
            return None, None

    def get(self, url: str, *, params: Mapping[str, str] | None = None) -> HTTPResponse:
        """Issue an authenticated GET request with Yahoo cookie and crumb."""
        cookie, crumb = self._ensure_session()
        query = dict(params or {})
        if crumb and "crumb" not in query:
            query["crumb"] = crumb
        request_url = f"{url}?{urlencode(query)}" if query else url
        headers = {"User-Agent": self._DEFAULT_UA}
        if cookie:
            headers["Cookie"] = cookie
        request = Request(request_url, headers=headers)
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                return JSONResponse(
                    status_code=response.status, payload=json.loads(response.read())
                )
        except HTTPError as error:
            return JSONResponse(status_code=error.code, payload={})


class YahooFinanceProvider(MarketDataProvider):
    """Retrieve Yahoo Finance chart data through an injected HTTP client."""

    def __init__(self, http_client: HTTPClient) -> None:
        self._http_client = http_client

    @property
    def name(self) -> str:
        """Return the provider registration name."""
        return "yahoo_finance"

    def fetch_history(self, symbol: str, *, period: str, interval: str) -> pl.DataFrame:
        """Fetch and normalize Yahoo chart data into canonical OHLCV columns."""
        log = logger.bind(provider=self.name, symbol=symbol, period=period, interval=interval)
        try:
            response = self._http_client.get(
                f"{YAHOO_CHART_URL}/{symbol}",
                params={"range": period, "interval": interval},
            )
        except Exception as error:
            log.warning("market_data_provider_unavailable", exc_info=True)
            msg = f"Yahoo Finance is unavailable for '{symbol}'."
            raise ProviderUnavailable(msg) from error
        if response.status_code != 200:
            log.warning("market_data_provider_unavailable", status_code=response.status_code)
            msg = f"Yahoo Finance returned HTTP {response.status_code} for '{symbol}'."
            raise ProviderUnavailable(msg)
        try:
            data = self._normalize(response.json())
        except (KeyError, TypeError, ValueError) as error:
            log.warning("market_data_provider_invalid_response", exc_info=True)
            msg = f"Yahoo Finance returned invalid chart data for '{symbol}'."
            raise MarketDataError(msg) from error
        log.info("market_data_fetched", rows=data.height)
        return data

    @staticmethod
    def _normalize(payload: object) -> pl.DataFrame:
        if not isinstance(payload, dict):
            raise TypeError("Expected a JSON object.")
        chart = payload["chart"]
        if not isinstance(chart, dict):
            raise TypeError("Expected a chart object.")
        result = chart["result"]
        if not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], dict):
            raise ValueError("Expected one chart result.")
        chart_result: dict[str, Any] = result[0]
        timestamps = chart_result["timestamp"]
        indicators = chart_result["indicators"]
        if not isinstance(timestamps, list) or not isinstance(indicators, dict):
            raise TypeError("Expected timestamps and indicators.")
        quote = indicators["quote"]
        if not isinstance(quote, list) or len(quote) != 1 or not isinstance(quote[0], dict):
            raise ValueError("Expected one quote payload.")
        quote_data: dict[str, Any] = quote[0]
        data = pl.DataFrame(
            {
                "timestamp": timestamps,
                "open": quote_data["open"],
                "high": quote_data["high"],
                "low": quote_data["low"],
                "close": quote_data["close"],
                "volume": quote_data["volume"],
            }
        )
        return data.with_columns(
            pl.from_epoch(pl.col("timestamp").cast(pl.Int64), time_unit="s").alias("timestamp"),
        ).drop_nulls(subset=["open", "high", "low", "close"])
