# TODO — Remaining Limitations & Future Research

Tracked items for future sessions so work can resume without losing context.

## Deferred Architectural & Data Work
- [ ] Wire live NSE/US option-chain feeds (`bid`, `ask`, `IV`, `OI`, contract lot sizes) into `estimate_trade`, `skew.py`, `simulation.py`, and `pie/risk/policy.py`.
- [ ] Replace oscillator-based `skew.py` proxy with real 25-delta Put/Call IV skew from option chains.
- [ ] Integrate a structured earnings calendar API (14-day pre / 2-day post blackout; fail closed when unavailable).
- [ ] Build a persistent multi-leg portfolio ledger (`positions`, `executions`, `entry_snapshot`, `currency`, `sector`, `margin_used`, `collateral_haircut`, `peak_nlv`) separated from per-symbol signal cache.
- [ ] Extract shared `pie/market/analysis.py:analyze_symbol_core()` consumed identically by CLI, Web server, `recos.py`, and `generate_web_data.py`.
- [ ] Split `state/*.json` cash swing tracking (`cash_entry`, `cash_direction`) into `state/cash/` and move `pending_alerts.json` to `state/alerts/` and `high_score_signals.json` out of `pie/reporting/`.
- [ ] Fix `pie/reporting/readme_update.py` duplicated row renderers, dead stub (lines 72–91), `Market Regime` column mismatch, and disk-write side effects inside `generate_readme_snapshot()`.
- [ ] Fix `pie/reporting/split_market_runner.py` 12-vs-13 markdown column separator, `int(leg.strike)` truncation, and US DST scheduling (use `zoneinfo.ZoneInfo`).
- [ ] Reconcile `README.md` / `README_INDIA.md` / `README_US.md` snapshot overwrite conflicts (use single `upsert_snapshot_entry` pipeline honoring market isolation).
- [ ] Fix `pie/market/vix.py` `calculate_cboe_vix` to add CBOE two-consecutive-zero-bid truncation, `bid > 0` check, and 30-day near/next-term variance interpolation.
- [ ] Fix `pie/market/indicators/multi_timeframe_sma.py` session-boundary resampling (09:15 IST / 09:30 EST) and hierarchical horizon weighting.
- [ ] Upgrade `pie/market/indicators/hmm.py` (when `hmmlearn` is installed): use `predict_proba(X)[-1]`, rolling realized vol instead of `|r|`, `full` covariance, `n >= 252`, convergence check, and explicit `valid` status.
- [ ] Add `SMA` seeding option for Wilder indicators (`RSI`, `ATR`, `ADX`, `EMA`) and validate parity against TA-Lib reference series.
- [ ] Add historical VIX time-series CSVs (`^INDIAVIX`, `^VIX`) to replace linear `12–30` scaling with true 252-day IV Percentile / IV Rank.
- [ ] Sweep remaining `ruff` style errors and strict `mypy` annotations across legacy test files.
- [ ] Clean degenerate spread record (`10500 Call / 10500 Call`) in `reports/market/closed_trades.md:17`.
- [ ] Build read-only paper/shadow-mode execution simulator (no live broker writes without explicit approval).
- [ ] Restore polluted `reports/market/snapshot.json` and `reports/market/all_trades.md` (created by baseline `pytest` run before `test_cli.py` isolation fix; `.git/index.lock` is read-only inside sandbox).
