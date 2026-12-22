#!/usr/bin/env python
"""Recos shortcut command
Runs the market pipeline and outputs only the recommendations (README) for the market that is currently active.
- During Indian market hours (IST) it generates the Indian README.
- Outside Indian hours (i.e., US market hours) it generates the US README.
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

# Import functions from the existing runner
from .split_market_runner import (
    INDIAN_SYMBOLS,
    US_SYMBOLS,
    generate_market_readme,
)


def refresh_market_symbols(market_type: str | None = None) -> None:
    """Analyze and refresh all tracked symbols (indices + equities) for the target market."""
    from pie.web.server import analyze_symbol

    if market_type == "india":
        target_symbols = INDIAN_SYMBOLS
    elif market_type == "us":
        target_symbols = US_SYMBOLS
    else:
        target_symbols = INDIAN_SYMBOLS + US_SYMBOLS

    docs_dir = Path("docs/data")
    web_dir = Path("web/data")
    docs_dir.mkdir(parents=True, exist_ok=True)
    web_dir.mkdir(parents=True, exist_ok=True)
    print(f"[recos] Refreshing {len(target_symbols)} symbols for {market_type or 'all'}...")

    def _refresh_one(sym: str) -> tuple[str, str | None]:
        try:
            data = analyze_symbol(sym, include_mtf_sma=False)
            safe_name = sym.replace("^", "").replace(".NS", "_NS").replace(".BO", "_BO").replace(" ", "_")
            content = json.dumps(data, indent=2)
            (docs_dir / f"{safe_name}.json").write_text(content, encoding="utf-8")
            (web_dir / f"{safe_name}.json").write_text(content, encoding="utf-8")
            return sym, None
        except Exception as e:
            return sym, str(e)

    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(_refresh_one, sym) for sym in target_symbols]
        for future in as_completed(futures):
            sym, err = future.result()
            if err:
                print(f"[recos] [Warning] Failed to refresh {sym}: {err}")


def refresh_indices(market_type: str | None = None) -> None:
    """Backward-compatible wrapper that refreshes all symbols for the target market."""
    refresh_market_symbols(market_type)

def update_root_readme(docs_dir: Path = Path("docs/data"), readme_path: Path = Path("README.md")) -> None:
    """Synchronize root README.md snapshot and reports/market/snapshot.json from all docs/data JSONs."""
    from pie.reporting.readme_update import load_market_data_from_json, update_readme_snapshot
    snapshot_list = []
    for f in docs_dir.glob("*.json"):
        if f.name == "index.json":
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            sym = data.get("symbol")
            if not sym:
                continue
            ranked = data.get("ranked_strategies", [])
            top = ranked[0] if ranked else None
            top_score = float(top["score"]) if top else float(data.get("fit_score", 0.0))
            top_stype = top.get("strategy_type", data.get("strategy_type", "")) if top else data.get("strategy_type", "")
            top_display = top.get("strategy_display", data.get("strategy_display", "")) if top else data.get("strategy_display", "")
            top_legs = top.get("legs_summary", "") if top else ""
            if not top_legs and data.get("estimated_trade") and data["estimated_trade"].get("legs"):
                top_legs = " / ".join([l["summary"] for l in data["estimated_trade"]["legs"]])

            as_of = data.get("as_of")
            regime = data.get("regime", "neutral")
            regime_display = data.get("regime_display", "Neutral")

            snapshot_list.append({
                "symbol": sym,
                "market": sym,
                "last_updated": as_of if as_of else datetime.now(UTC).isoformat(),
                "trend": f"🟢 {regime_display}" if "bull" in regime.lower() else (f"🔴 {regime_display}" if "bear" in regime.lower() else f"🟡 {regime_display}"),
                "strategy": top_legs or top_display,
                "strategy_type": top_stype,
                "fit_score": top_score,
                "signal": "Active" if top_score >= 80.0 else "New",
                "signal_since": as_of if as_of else datetime.now(UTC).isoformat(),
            })
        except Exception:
            pass

    if snapshot_list and readme_path.exists():
        try:
            from pie.reporting.snapshot import upsert_snapshot_entry
            snapshot_path = Path("reports/market/snapshot.json")
            snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            for row in snapshot_list:
                upsert_snapshot_entry(snapshot_path, row)
            market_rows = load_market_data_from_json(snapshot_path)
            update_readme_snapshot(readme_path, market_rows)
            print(f"[recos] Successfully synchronized root README.md with {len(snapshot_list)} market snapshots!")
        except Exception as e:
            print(f"[recos] [Warning] Failed to update root README.md: {e}")

def main() -> None:
    now_utc = datetime.now(UTC)
    market_arg = sys.argv[1].lower() if len(sys.argv) > 1 else None

    # Determine target market: explicit argument or schedule-based
    # Daytime (Up to 4:00 PM IST / 16:00 IST): Indian markets (NSE/BSE)
    # After 4:00 PM IST: U.S. markets (NYSE/NASDAQ)
    if market_arg in ("india", "us"):
        target_market = market_arg
    else:
        # Daytime (Up to 4:00 PM IST / 09:00 - 16:00 IST): Indian markets (NSE/BSE)
        # After 4:00 PM IST (16:00 IST through night until 09:00 IST): U.S. markets (NYSE/NASDAQ)
        ist_minutes = (now_utc.hour * 60 + now_utc.minute + 330) % 1440
        target_market = "india" if (540 <= ist_minutes <= 960) else "us"

    print(f"[recos] Running recommendations for: {target_market.upper()}")
    refresh_market_symbols(target_market)
    generate_market_readme(target_market)

    # Update root README.md snapshot as well
    update_root_readme()
    print("[recos] Done.")

if __name__ == "__main__":
    main()
