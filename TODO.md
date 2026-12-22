# TODO — Remaining Limitations & Future Research

Tracked items for future sessions so work can resume without losing context.

## Completed in Current Session
- [x] Calibrate short-strike delta (`28Δ` CS / `18Δ` IC) & protective wing width for `credit / width >= 0.25` (`0/8` -> `5/8` U.S. pass rate at flat VIX=18.0).
- [x] Replace flat index VIX proxy on single stocks with per-stock 30d realized HV floor (`max(index_vix, HV30)` in `vix.py`, wired in CLI & Web; `5/8` -> `6/8` U.S. `c/w >= 0.25` pass rate).
- [x] Target `N(d2)` (digital ITM probability) instead of `N(d1)` delta on high-vol (`vol >= 30%`) **call** credit spreads (`greeks.py:calculate_itm_probability` + `trade_estimate.py`; `6/8` -> `8/8` U.S. `c/w >= 0.25` pass rate).
- [x] Build persistent multi-leg portfolio ledger (`pie/risk/ledger.py`) isolated from per-symbol signal cache, feeding `PortfolioRiskState` directly into `RiskPolicy`.
- [x] Split `state/*.json` cash swing tracking into `state/cash/` (`split_market_runner.py`), move `pending_alerts.json` to `state/alerts/`, and move `high_score_signals.json` to `state/`.
- [x] Fix `pie/reporting/readme_update.py` dead shadowed stub, `Market Regime` column mismatch, and disk-write side effects (`write_reports=False` default prevents test pollution of `all_trades.md`/`closed_trades.md`).
- [x] Fix `pie/reporting/split_market_runner.py` 12-vs-13 markdown column separator, `int(leg.strike)` truncation, and DST-aware US/India scheduling (`zoneinfo.ZoneInfo`).
- [x] Fix `recos.py` and `generate_web_data.py` snapshot overwrite conflicts (use `upsert_snapshot_entry` instead of full overwrite).
- [x] Fix `pie/market/vix.py` `calculate_cboe_vix` (two-consecutive-zero-bid truncation, `bid >= 0`/`ask >= bid`/`K > 0`, fail-closed forward price, 30-day variance interpolation helper, and 252-day IVR/IVP helper).
- [x] Fix `pie/market/indicators/multi_timeframe_sma.py` hierarchical 50/50 positional vs intraday weighting, session-open resampling offsets (`15m` NSE / `30m` US), and null-volume preservation.
- [x] Upgrade `pie/market/indicators/hmm.py` (`predict_proba(X)[-1]`, rolling realized vol, `full` covariance, `n >= 252`, convergence check, explicit `valid=False` status).
- [x] Clean degenerate identical-strike spread (`10500 Call / 10500 Call`) in `reports/market/closed_trades.md:17`.
- [x] Build read-only/shadow-mode paper execution simulator (`pie/execution/paper.py`, gated by `RiskPolicy`, zero live broker calls).
- [x] Extract shared `pie/market/analysis.py:analyze_symbol_core()` and wire into both `pie/cli/app.py` and `pie/web/server.py`.
- [x] Add `use_sma_seed` canonical Wilder/EMA SMA seeding option to `EMA`, `RSI`, `ATR`, and `ADX` (`default=False` for backward compat).
- [x] Achieve **0 strict `mypy` errors** across 17 core quant/risk modules (including all 24 legacy errors in `trade_estimate.py`) and **0 `ruff F/E9/B` errors** across 14 core modules.
- [x] Wire live option-chain providers (`pie/providers/option_chain.py`: Yahoo v7 authenticated cookie/crumb for U.S. + NSE India adapter failing closed on HTTP blocks) into `estimate_trade`, `skew.py`, `simulation.py`, `pie/risk/policy.py` (bid/ask spread, OI, lot-size-aware margin, optional `require_live_option_chain`), `pie/market/analysis.py`, CLI, and Web.
- [x] Replace oscillator-based `skew.py` proxy with real 25-delta Put/Call IV skew (`calculate_option_chain_skew()` with linear Δ-interpolation and fail-closed validation; oscillator proxy retained explicitly as fallback when no chain is supplied).
- [x] Integrate structured earnings calendar provider (`pie/providers/earnings.py`: static verified JSON + Yahoo `quoteSummary` `calendarEvents` for U.S. & India equities; indices/ETFs marked `not_applicable`) with hard 14-day pre / 2-day post blackout gate in `pie/risk/policy.py` (fail closed when unavailable).
- [x] Download 5y historical VIX CSVs (`data/market/VIX.csv`: 1,258 rows; `data/market/INDIAVIX.csv`: 1,228 rows) and wire `load_vix_history()` / `compute_vix_change_20d()` + explicit `vix_change_is_ratio=False` into `pie/market/analysis.py` for true 252-day IVR/IVP and 20-day VIX spike detection.

- [x] Add read-only `LocalOptionChainSnapshotProvider` (`data/option_chains/<SAFE_SYMBOL>.json`) and injectable `indian_provider`/`us_provider` hooks in `fetch_option_chain()` so approved broker/exchange exports (Zerodha Kite, Upstox, Angel One) plug in without storing credentials in the repo.
- [x] Enforce expiration-spanning earnings blackout (`block_short_gamma_spanning_earnings: bool = True` in `pie/risk/policy.py`, `expiration`/`block_if_spanning_expiration` in `is_within_earnings_blackout()`) so short-gamma trades spanning an upcoming earnings report are blocked even outside the 14d pre-entry window.
- [x] Add stale-spot divergence guard (`max_chain_spot_divergence_pct: float = 2.0` in `estimate_trade()`) that falls back safely to `bs_theoretical` and records `spot_divergence_pct` / `chain_skipped_reason` (surfaced in Web JSON and `RiskPolicy` warnings) whenever live chain spot diverges from OHLCV spot.

## Remaining (Requires User-Supplied Broker Credentials)
- [ ] NSE live option-chain endpoint returns HTTP 403/404 without a browser/broker session; pass an authorized broker `OptionChainProvider` (or export snapshots to `data/option_chains/`) when credentials are approved.
