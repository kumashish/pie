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

## Remaining (Requires External Live / Paid Data)
- [ ] Wire live NSE/US option-chain feeds (`bid`, `ask`, `IV`, `OI`, contract lot sizes) into `estimate_trade`, `skew.py`, `simulation.py`, and `pie/risk/policy.py`.
- [ ] Replace oscillator-based `skew.py` proxy with real 25-delta Put/Call IV skew from option chains.
- [ ] Integrate a structured earnings calendar API (14-day pre / 2-day post blackout; fail closed when unavailable).
- [ ] Download & wire historical VIX time-series CSVs (`^INDIAVIX`, `^VIX`) into `compute_iv_rank()` / `calculate_vix_rank_and_percentile()`.
