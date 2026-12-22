"""Generate static JSON market analysis data for GitHub Pages web app deployment."""

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pie.web.server import analyze_symbol

POPULAR_SYMBOLS = [
    # Top 50 Most Heavily Traded US Stocks & ETFs
    # ETFs & Benchmarks (10)
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "VTI",
    "VOO",
    "XLF",
    "XLE",
    "XLK",
    "SOXX",
    # High-Beta & Top High IV U.S. Stocks (25)
    "NVDA",
    "AAPL",
    "MSFT",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "AMD",
    "NFLX",
    "PLTR",
    "INTC",
    "COIN",
    "MSTR",
    "MARA",
    "RIOT",
    "AVGO",
    "ARM",
    "SMCI",
    "SOXL",
    "QCOM",
    "MU",
    "AMAT",
    "ORCL",
    "IBM",
    "UVXY",
    # Financials, Retail, Industrial & Healthcare (15)
    "JPM",
    "BAC",
    "WFC",
    "GS",
    "MS",
    "V",
    "MA",
    "WMT",
    "COST",
    "TGT",
    "DIS",
    "NKE",
    "UNH",
    "LLY",
    "XOM",
    # Indian Benchmark Indices (5)
    "^NSEI",
    "^NSEBANK",
    "NIFTY_FIN_SERVICE.NS",
    "^NSEMDCP50",
    "^BSESN",
    # NIFTY 50 & Top Indian Blue-Chips
    "RELIANCE.NS",
    "TCS.NS",
    "HDFCBANK.NS",
    "ICICIBANK.NS",
    "INFY.NS",
    "BHARTIARTL.NS",
    "ITC.NS",
    "SBIN.NS",
    "LT.NS",
    "BAJFINANCE.NS",
    "HINDUNILVR.NS",
    "MARUTI.NS",
    "TATAMOTORS.NS",
    "AXISBANK.NS",
    "KOTAKBANK.NS",
    "SUNPHARMA.NS",
    "TITAN.NS",
    "ULTRACEMCO.NS",
    "JSWSTEEL.NS",
    "HINDALCO.NS",
    "SBILIFE.NS",
    "HDFCLIFE.NS",
    "BAJAJ-AUTO.NS",
    "BAJAJFINSV.NS",
    "M&M.NS",
    "HCLTECH.NS",
    "WIPRO.NS",
    "ADANIENT.NS",
    "ADANIPORTS.NS",
    "NTPC.NS",
    "POWERGRID.NS",
    "COALINDIA.NS",
    "ONGC.NS",
    "BPCL.NS",
    "GRASIM.NS",
    "NESTLEIND.NS",
    "CIPLA.NS",
    "DRREDDY.NS",
    "APOLLOHOSP.NS",
    "EICHERMOT.NS",
    "DIVISLAB.NS",
    "HEROMOTOCO.NS",
    "TATASTEEL.NS",
    "TECHM.NS",
    "BRITANNIA.NS",
    "BEL.NS",
    "TRENT.NS",
    "SHRIRAMFIN.NS",
]


def _process_symbol(
    symbol: str,
    output_dir: Path,
    docs_dir: Path,
    *,
    include_mtf_sma: bool = False,
) -> dict[str, Any] | None:
    """Analyze one symbol, write its static JSONs, and return index/snapshot metadata."""
    try:
        print(f"Analyzing {symbol}...")
        data = analyze_symbol(symbol, include_mtf_sma=include_mtf_sma)

        safe_name = (
            symbol.replace("^", "")
            .replace(".NS", "_NS")
            .replace(".BO", "_BO")
            .replace(" ", "_")
        )
        content = json.dumps(data, indent=2)
        (output_dir / f"{safe_name}.json").write_text(content, encoding="utf-8")
        (docs_dir / f"{safe_name}.json").write_text(content, encoding="utf-8")

        fit_score = float(data.get("fit_score", 0.0))
        is_high = fit_score >= 80.0
        leg_summary_str = ""
        if data.get("estimated_trade") and data["estimated_trade"].get("legs"):
            raw_legs = [leg["summary"] for leg in data["estimated_trade"]["legs"]]
            leg_summary_str = "<br> ".join(raw_legs)
            if (
                symbol.endswith(".NS")
                or symbol.endswith(".BO")
                or symbol.startswith("^NSE")
                or symbol.startswith("^BSE")
            ):
                from pie.reporting.readme_update import format_short_indian_strategy

                leg_summary_str = format_short_indian_strategy(leg_summary_str)

        summary_entry = {
            "symbol": data["symbol"],
            "file_key": safe_name,
            "last_price": data["last_price"],
            "regime": data["regime"],
            "regime_display": data["regime_display"],
            "fit_score": fit_score,
            "strategy_display": data["strategy_display"],
            "trade_profile": data["trade_profile"],
            "legs_summary": leg_summary_str,
            "ranked_strategies": data.get("ranked_strategies", []),
            "trade_category": data.get("trade_category", "options"),
            "cash_trade_setup": data.get("cash_trade_setup"),
            "as_of": data["as_of"],
            "is_high_score": is_high,
        }

        top_strat = data["ranked_strategies"][0] if data.get("ranked_strategies") else None
        top_score = float(top_strat["score"]) if top_strat else fit_score
        top_stype = (
            top_strat.get("strategy_type", data.get("strategy_type", ""))
            if top_strat
            else data.get("strategy_type", "")
        )
        top_display = (
            top_strat.get("strategy_display", data.get("strategy_display", ""))
            if top_strat
            else data.get("strategy_display", "")
        )
        top_legs = top_strat.get("legs_summary", "") if top_strat else ""

        if not top_legs and data.get("estimated_trade") and data["estimated_trade"].get("legs"):
            leg_summaries = [leg["summary"] for leg in data["estimated_trade"]["legs"]]
            top_legs = "<br> ".join(leg_summaries)

        regime_lower = data["regime"].lower()
        if "bull" in regime_lower:
            trend_badge = f"🟢 {data['regime_display']}"
        elif "bear" in regime_lower:
            trend_badge = f"🔴 {data['regime_display']}"
        else:
            trend_badge = f"🟡 {data['regime_display']}"
        snapshot_entry = {
            "symbol": data["symbol"],
            "market": data["symbol"],
            "last_updated": datetime.now(UTC).isoformat(),
            "trend": trend_badge,
            "strategy": top_legs or top_display,
            "strategy_type": top_stype,
            "fit_score": top_score,
            "signal": "Active" if top_score >= 80.0 else "New",
            "signal_since": datetime.now(UTC).isoformat(),
        }

        return {
            "summary": summary_entry,
            "snapshot": snapshot_entry,
            "high_score": {
                "symbol": data["symbol"],
                "fit_score": fit_score,
                "first_seen": data["as_of"],
                "status": "open",
            }
            if is_high
            else None,
        }
    except Exception as e:
        print(f"[Warning] Failed to analyze {symbol}: {e}")
        return None


def generate_all_web_data(
    output_dir: Path = Path("web/data"),
    docs_dir: Path = Path("docs/data"),
    *,
    include_mtf_sma: bool = False,
    max_workers: int = 6,
) -> None:
    """Run market analysis for popular symbols and output JSON files for GitHub Pages."""
    output_dir.mkdir(parents=True, exist_ok=True)
    docs_dir.mkdir(parents=True, exist_ok=True)
    results_by_symbol: dict[str, dict[str, Any]] = {}

    print(
        f"Generating static web data for {len(POPULAR_SYMBOLS)} symbols "
        f"into {output_dir} and {docs_dir}..."
    )

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(
                _process_symbol,
                symbol,
                output_dir,
                docs_dir,
                include_mtf_sma=include_mtf_sma,
            ): symbol
            for symbol in POPULAR_SYMBOLS
        }
        for future in as_completed(futures):
            symbol = futures[future]
            item = future.result()
            if item is not None:
                results_by_symbol[symbol] = item

    summary_index = []
    snapshot_list = []
    high_candidates = []
    for symbol in POPULAR_SYMBOLS:
        item = results_by_symbol.get(symbol)
        if item is None:
            continue
        summary_index.append(item["summary"])
        snapshot_list.append(item["snapshot"])
        if item["high_score"] is not None:
            high_candidates.append(item["high_score"])

    if high_candidates:
        high_path = Path("state/high_score_signals.json")
        high_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            high_list = json.loads(high_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            high_list = []
        existing_high = {item["symbol"] for item in high_list if "symbol" in item}
        added = False
        for candidate in high_candidates:
            if candidate["symbol"] not in existing_high:
                high_list.append(candidate)
                existing_high.add(candidate["symbol"])
                added = True
        if added:
            high_path.write_text(json.dumps(high_list, indent=2), encoding="utf-8")

    # Write master index file
    index_content = json.dumps(summary_index, indent=2)
    (output_dir / "index.json").write_text(index_content, encoding="utf-8")
    (docs_dir / "index.json").write_text(index_content, encoding="utf-8")
    print(f"Successfully generated {len(summary_index)} web data files!")

    # Auto-update reports/market/snapshot.json, README.md, README_INDIA.md, and README_US.md
    try:
        snapshot_path = Path("reports/market/snapshot.json")
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        from pie.reporting.snapshot import upsert_snapshot_entry
        for entry in snapshot_list:
            upsert_snapshot_entry(snapshot_path, entry)

        from pie.reporting.readme_update import load_market_data_from_json, update_readme_snapshot
        from pie.reporting.split_market_runner import generate_market_readme

        readme_file = Path("README.md")
        if readme_file.exists():
            market_rows = load_market_data_from_json(snapshot_path)
            update_readme_snapshot(readme_file, market_rows)
            print("Successfully updated README.md and reports/market/snapshot.json!")

        generate_market_readme("india", docs_dir=docs_dir)
        generate_market_readme("us", docs_dir=docs_dir)
    except Exception as e:
        print(f"[Warning] Failed to auto-update snapshots and READMEs: {e}")


if __name__ == "__main__":
    generate_all_web_data()
