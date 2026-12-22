"""NSE Live Market MCP Server.

Provides direct access to live quotes, underlying prices, and option chains
from NSE India for high-accuracy liquidity and bid-ask spread verification.
"""

import json
import logging
import re
import urllib.parse
import urllib.request
from typing import Optional

from mcp.server.fastmcp import FastMCP

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("nse_mcp")

mcp = FastMCP("NSE Live Market Server")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}

BASE_URL = "https://www.nseindia.com"
INDICES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}
INDEX_ALIASES = {
    "NSEI": "NIFTY",
    "NIFTY50": "NIFTY",
    "NIFTY 50": "NIFTY",
    "NSEBANK": "BANKNIFTY",
    "NIFTY_FIN_SERVICE": "FINNIFTY",
    "NIFTYFINSERVICE": "FINNIFTY",
    "NSEMDCP50": "MIDCPNIFTY",
}
_VALID_SYMBOL_RE = re.compile(r"^[A-Z0-9&_-]{1,30}$")


def _get_nse_session_cookies() -> Optional[str]:
    """Establishes an initial handshake with NSE to obtain session cookies."""
    try:
        req = urllib.request.Request(BASE_URL, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw_cookies = resp.headers.get_all("Set-Cookie") or []
            if not raw_cookies:
                return None
            return "; ".join(c.split(";", 1)[0].strip() for c in raw_cookies if c)
    except Exception as e:
        logger.warning(f"Failed to fetch NSE session cookies: {e}")
        return None


def _clean_symbol(symbol: str) -> str:
    """Sanitize, alias, and validate ticker symbols for NSE endpoints."""
    cleaned = symbol.strip().upper().replace("^", "")
    if cleaned.endswith(".NS") or cleaned.endswith(".BO"):
        cleaned = cleaned[:-3]
    cleaned = INDEX_ALIASES.get(cleaned, cleaned)
    if not _VALID_SYMBOL_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid NSE symbol format: {symbol!r}")
    return cleaned


@mcp.tool()
def get_nse_quote(symbol: str) -> str:
    """Fetch live quote, LTP, volume, and 52-week high/low directly from NSE India.
    
    Args:
        symbol: Stock symbol (e.g., 'RELIANCE', 'DRREDDY', 'SBIN', 'NIFTY')
    """
    try:
        clean_sym = _clean_symbol(symbol)
    except ValueError as e:
        return json.dumps({"error": str(e)})
    encoded_sym = urllib.parse.quote(clean_sym, safe="")
    url = f"{BASE_URL}/api/quote-equity?symbol={encoded_sym}"
    
    try:
        cookies = _get_nse_session_cookies()
        req = urllib.request.Request(url, headers=HEADERS)
        if cookies:
            req.add_header("Cookie", cookies)

        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            price_info = data.get("priceInfo", {})
            intra_high_low = price_info.get("intraDayHighLow", {})
            week_high_low = price_info.get("weekHighLow", {})

            result = {
                "symbol": clean_sym,
                "last_price": price_info.get("lastPrice"),
                "change": price_info.get("change"),
                "pChange": price_info.get("pChange"),
                "day_high": intra_high_low.get("max"),
                "day_low": intra_high_low.get("min"),
                "vwap": price_info.get("vwap"),
                "week_52_high": week_high_low.get("max"),
                "week_52_low": week_high_low.get("min"),
            }
            return json.dumps(result, indent=2)
    except Exception as e:
        logger.error(f"Error fetching NSE quote for {clean_sym}: {e}")
        return json.dumps({"error": f"Failed to fetch quote for {clean_sym}: {str(e)}"})


@mcp.tool()
def get_nse_option_chain(symbol: str) -> str:
    """Fetch live NSE option chain matrix with strike prices, IVs, OI, and bid-ask spreads.
    
    Args:
        symbol: Equity or Index symbol (e.g., 'NIFTY', 'BANKNIFTY', 'DRREDDY')
    """
    try:
        clean_sym = _clean_symbol(symbol)
    except ValueError as e:
        return json.dumps({"error": str(e)})
    is_index = clean_sym in INDICES
    endpoint = "option-chain-indices" if is_index else "option-chain-equities"
    encoded_sym = urllib.parse.quote(clean_sym, safe="")
    url = f"{BASE_URL}/api/{endpoint}?symbol={encoded_sym}"
    
    try:
        cookies = _get_nse_session_cookies()
        req = urllib.request.Request(url, headers=HEADERS)
        if cookies:
            req.add_header("Cookie", cookies)

        with urllib.request.urlopen(req, timeout=5) as resp:
            raw_data = json.loads(resp.read().decode("utf-8"))
            records = raw_data.get("records", {})
            underlying_value = records.get("underlyingValue")
            data_list = records.get("data", [])
            
            # Select strikes near underlying price if available
            filtered = []
            for item in data_list:
                strike = item.get("strikePrice")
                ce = item.get("CE", {})
                pe = item.get("PE", {})
                
                # Filter out strikes with zero open interest/activity on both sides
                ce_oi = ce.get("openInterest") or 0
                pe_oi = pe.get("openInterest") or 0
                if (ce or pe) and (ce_oi > 0 or pe_oi > 0):
                    filtered.append({
                        "strike": strike,
                        "CE": {
                            "ltp": ce.get("lastPrice"),
                            "iv": ce.get("impliedVolatility"),
                            "oi": ce.get("openInterest"),
                            "bid": ce.get("buyPrice1"),
                            "ask": ce.get("sellPrice1"),
                        },
                        "PE": {
                            "ltp": pe.get("lastPrice"),
                            "iv": pe.get("impliedVolatility"),
                            "oi": pe.get("openInterest"),
                            "bid": pe.get("buyPrice1"),
                            "ask": pe.get("sellPrice1"),
                        }
                    })

            if isinstance(underlying_value, (int, float)) and underlying_value > 0:
                filtered.sort(
                    key=lambda row: abs(float(row["strike"]) - float(underlying_value))
                    if isinstance(row.get("strike"), (int, float))
                    else float("inf")
                )

            selected = filtered[:20]
            selected.sort(key=lambda row: float(row["strike"]) if isinstance(row.get("strike"), (int, float)) else 0.0)

            return json.dumps({
                "symbol": clean_sym,
                "underlying": underlying_value,
                "total_strikes": len(filtered),
                "chain": selected,
            }, indent=2)
    except Exception as e:
        logger.error(f"Error fetching NSE option chain for {clean_sym}: {e}")
        return json.dumps({"error": f"Failed to fetch option chain for {clean_sym}: {str(e)}"})


if __name__ == "__main__":
    mcp.run()
