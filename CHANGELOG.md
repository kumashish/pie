# Changelog

All notable refinements to the Portfolio Intelligence Engine are recorded chronologically with hypothesis, evidence, and verification status.

## [Unreleased] — 2026-12-22 Autonomous Refinement

### Added & Fixed — Live Option Chains, 25Δ IV Skew, Earnings Blackout & 5y VIX History
- **Yahoo Authenticated Session (`pie/providers/yahoo.py`):** added `YahooSessionClient` (cookie + crumb handshake) shared across live options and earnings providers.
- **Option-Chain Providers (`pie/providers/option_chain.py`):** added `OptionQuote`, `OptionChainSnapshot`, `YahooOptionChainProvider` (U.S. OCC `lot_size=100` for `REGULAR`), `NSEOptionChainProvider` (fails closed on HTTP 403/404), and `fetch_option_chain()`. Missing bid/ask/IV/OI/volume stay `None` (never filled with `0`).
- **Real 25Δ Put/Call IV Skew (`pie/market/skew.py`):** added `calculate_option_chain_skew()` with linear delta interpolation and fail-closed validation; oscillator proxy retained explicitly as fallback when no chain is supplied.
- **Live IV Simulation & Trade Estimation (`pie/market/simulation.py`, `pie/market/trade_estimate.py`):** GBM simulation uses matched leg IVs (`volatility_used`, `volatility_source`). `estimate_trade(..., option_chain=...)` prices from live mids, computes per-leg IV Greeks, records `pricing_source`, `skew_source`, `lot_size`, `max_leg_spread_pct`, `min_leg_open_interest`, and `chain_is_live`, and sizes Kelly per contract lot.
- **Earnings Calendar & Hard Blackout Gate (`pie/providers/earnings.py`, `pie/risk/policy.py`):** added `StaticEarningsCalendarProvider`, `YahooEarningsCalendarProvider`, `CompositeEarningsCalendarProvider`, and `is_within_earnings_blackout()`. Added bid/ask spread, OI, optional `require_live_option_chain`, lot-size-aware margin/loss, and 14d pre / 2d post earnings blackout gates (fail closed when unavailable for single stocks; indices/ETFs marked `not_applicable`).
- **5y Historical VIX Wiring (`data/market/VIX.csv`, `data/market/INDIAVIX.csv`, `pie/market/vix.py`, `pie/market/analysis.py`):** downloaded `^VIX` (1,258 rows) and `^INDIAVIX` (1,228 rows); added `infer_vix_symbol()`, `load_vix_history()`, and `compute_vix_change_20d()`, wired into `analyze_symbol_core()`, CLI, and Web with explicit `vix_change_is_ratio=False` plumbed through `matrix.py` / `strategy.py`.
- Added 3 integrity tests in `tests/test_financial_integrity.py`.

### Added — Expiration-Spanning Earnings Gate, Spot-Divergence Guard & Broker Snapshot Adapter
- **`pie/providers/earnings.py` & `pie/risk/policy.py`:** added `expiration` / `block_if_spanning_expiration` to `is_within_earnings_blackout()` and `block_short_gamma_spanning_earnings: bool = True` to `RiskPolicy`, blocking short-gamma trades whose expiration spans an upcoming corporate earnings date even when > 14d away at entry.
- **`pie/market/trade_estimate.py` & `pie/web/server.py`:** added `max_chain_spot_divergence_pct: float = 2.0`, `spot_divergence_pct`, and `chain_skipped_reason`; falls back safely to `bs_theoretical` (and warns in `RiskPolicy`) instead of mixing stale OHLCV spot with live option mids.
- **`pie/providers/option_chain.py`:** added read-only `LocalOptionChainSnapshotProvider` (`data/option_chains/<SAFE_SYMBOL>.json`) and injectable `indian_provider` / `us_provider` hooks in `fetch_option_chain()`.
- Added 2 integrity tests in `tests/test_financial_integrity.py`.

### Added (Governance & Planning)
- Created `ENGINE_AUDIT.md` consolidating 4 parallel read-only audit streams (Quantitative Research, Portfolio Risk, Software Architecture & Data Integrity, Independent Adversarial Review).
- Updated `ARCHITECTURE.md` to reflect the actual 12-indicator / 11-rule Polars architecture and target Research / Production / Hard Risk Gate / Execution separation.
- Created `IMPLEMENTATION_PLAN.md`, `RESEARCH_LOG.md`, `RISK_POLICY.md`, `BACKTEST_RESULTS.md`, `CHANGELOG.md`, and `TODO.md`.

### Added & Fixed — Final Offline Engineering Sweep
- **Shared Core Orchestrator (`pie/market/analysis.py`):** extracted `analyze_symbol_core()` and `compute_iv_rank()` (supports true 252-day VIX history with HV20/VIX fallback); wired into both `pie/cli/app.py` and `pie/web/server.py`.
- **Session-Aligned MTF & Pure `readme_update.py`:** `multi_timeframe_sma.py` now aligns intraday resampled bars to exchange session open (`15m` NSE / `30m` US) and preserves null volume when all rows in a bucket are null. `generate_readme_snapshot()` is now pure by default (`write_reports=False`; `update_readme_snapshot()` passes `write_reports=True`), preventing tests from polluting `reports/market/all_trades.md`.
- **Wilder/EMA Canonical SMA Seeding:** added optional `use_sma_seed: bool = False` to `EMA`, `RSI`, `ATR`, and `ADX`.
- **Strict Typing & Lint Verification:** fixed all 24 legacy strict `mypy` errors in `trade_estimate.py` and `zip(..., strict=True)` in `rsi.py`; achieved **0 strict `mypy` errors across 17 core modules** and **0 `ruff F/E9/B` errors across 14 core modules**.
- **Tests:** added 3 new tests in `tests/test_financial_integrity.py` (**`125 passed, 0 failed`**).

### Added & Fixed — Full Local Backlog Sweep (Tasks A–G)
- **`N(d2)` High-Vol Call Spread Targeting (`greeks.py`, `trade_estimate.py`):** added `calculate_itm_probability()` and targeted `N(d2)` on call credit spreads when `vol >= 30%`, resolving the `N(d1) - N(d2)` skewness gap on `GOOGL` and `NVDA`.
- **CBOE VIX & IVR/IVP (`pie/market/vix.py`):** added two-consecutive-zero-bid truncation outward from `K_0`, `bid >= 0`/`ask >= bid`/`K > 0` validation, fail-closed forward price, `interpolate_cboe_vix_30d()`, and `calculate_vix_rank_and_percentile()`.
- **Persistent Ledger & Shadow Execution (`pie/risk/ledger.py`, `pie/execution/paper.py`):** created isolated INR/USD multi-leg position ledger and read-only/paper execution simulator strictly gated by `RiskPolicy` (zero live broker access).
- **State & Alert Isolation (`split_market_runner.py`, `notifications.py`, `generate_web_data.py`):** separated cash tracking to `state/cash/`, alert queue to `state/alerts/pending_alerts.json`, and `high_score_signals.json` to `state/`.
- **Reporting & Scheduling Fixes (`split_market_runner.py`, `readme_update.py`, `recos.py`, `generate_web_data.py`):** DST-aware `ZoneInfo("America/New_York")` / `ZoneInfo("Asia/Kolkata")`, fixed 12-vs-13 markdown columns and `int(leg.strike)` truncation, removed dead `generate_readme_snapshot` stub and `Market Regime` column mismatch, switched snapshot updates to `upsert_snapshot_entry()`.
- **MTF & HMM Fixes (`multi_timeframe_sma.py`, `hmm.py`, `strategy.py`):** hierarchical 50/50 positional vs intraday MTF weighting; HMM now uses `predict_proba(X)[-1]`, rolling realized vol, `full` covariance, `n >= 252`, convergence check, and explicit `valid=False` (no fake `0.33` defaults).
- **Housekeeping & Strict Typing:** flagged degenerate `10500/10500` record in `reports/market/closed_trades.md:17`; fixed strict `mypy` error in `pie/market/performance.py` and `tests/test_financial_integrity.py`.

### Added — Single-Stock Realized HV30 Volatility Pricing
- `pie/market/vix.py`: hardened `calculate_realized_vix()` (preserves row spacing before `shift(1)`, masks non-positive/NaN/inf values, guards `std > 0`); added shared `resolve_effective_volatility()` using `index_vix` for indices/broad ETFs and `max(index_vix, stock_HV30)` for single stocks (macro panic filter continues to receive index VIX separately).
- `pie/web/server.py` & `pie/cli/app.py`: wired `resolve_effective_volatility()` into `estimate_trade()` and exposed `pricing_volatility` / `pricing_volatility_source` in `/api/analyze` JSON output.
- Tests: added `test_realized_hv30_and_effective_volatility_resolver` in `tests/test_financial_integrity.py` (`118 passed, 0 failed`).
- U.S. local benchmark (`index VIX = 18.0` + single-stock `HV30`): `credit / width >= 0.25` pass rate rose from **`5 / 8`** to **`6 / 8`** (`SPY 0.291`, `QQQ 0.257`, `AAPL 0.334`, `MSFT 0.311`, `AMZN 0.262`, `META 0.313`). Exposed high-vol `N(d1)` vs `N(d2)` asymmetry on `GOOGL` (`42.4%` HV30, `c/w = 0.214`) and `NVDA` (`114.4%` HV30, `c/w = 0.136`).

### Added / Calibrated — Short-Strike Delta & Wing-Width Calibration (Task 1)
- `pie/market/trade_estimate.py`: added `_find_delta_strike()`, `_calibrate_credit_wing()`, and `_compute_actual_wing_width()`. Credit spreads now target **`28Δ`** (`CREDIT_SPREAD_TARGET_DELTA`), Iron Condors target **`18Δ`** (`IRON_CONDOR_TARGET_DELTA`), and protective wings narrow step-by-step down to `1×increment` until `credit / width >= 0.25` (never moving the short leg closer to spot). Exposed exact `credit_to_width_ratio`, `breakeven_win_rate`, and `actual_wing_width` on `EstimatedTrade`.
- `pie/risk/policy.py`: added deterministic `min_credit_to_width_ratio = 0.25` hard gate for defined-risk short-premium spreads (`CREDIT_SPREAD`, `IRON_CONDOR`, `IRON_BUTTERFLY`, `NIFTY_MEAN_REVERSION`) and enriched zero-edge Kelly breach text with `breakeven_win_rate` vs `POP`.
- `pie/web/server.py`: surfaced `credit_to_width_ratio`, `breakeven_win_rate`, and `actual_wing_width` in `/api/analyze` JSON output.
- Tests: updated legacy `<= 0.25` delta ceiling assertions in `tests/test_trade_estimate.py` and `pie/tests/test_guardrails.py` to `0.20–0.32Δ` for calibrated credit spreads; added 2 tests in `tests/test_financial_integrity.py` (`117 passed, 0 failed`).
- U.S. local benchmark (`VIX = 18.0`): `credit / width >= 0.25` pass rate improved from **`0 / 8`** (`0.08–0.12` typical) to **`5 / 8`** (`SPY 0.291`, `QQQ 0.257`, `AAPL 0.316`, `MSFT 0.266`, `META 0.254`); `NVDA/AMZN/GOOGL` honestly fail at flat `18%` VIX proxy pending single-stock IV feed.

### Fixed — Data Integrity, Security & Alert Safety
- `pie/providers/yahoo.py`: removed `.fill_null(0)` on volume (enforces no-zero-fill rule).
- `pie/providers/news.py`: removed fabricated placeholder `"Quarterly Earnings"` / bullish headlines returned on fetch failure.
- `pie/web/server.py`: added path-traversal protection (`resolve().is_relative_to()`), bound server to `127.0.0.1` by default, recorded truthful `vix_source` and `data_source`, deduplicated `fetch_news` call, passed `vix` into `select_strategy()`, and surfaced `risk_gate` status, `net_gamma`, `net_vega`, `net_premium`, and `cvar_95`.
- `mcp_nse_server.py`: added symbol allowlist + URL encoding, canonical NSE index alias mapping (`^NSEI` → `NIFTY`), multi-cookie `get_all("Set-Cookie")`, OI > 0 filter, and nearest-ATM 20-strike selection.
- `pie/reporting/notifications.py`: urgent exit/risk alerts now bypass score filters and the 3-message entry cap; alert queue is retained on delivery failure.
- `pie/market_data/csv_loader.py`: accepts both TitleCase and canonical lowercase CSVs (`113/113` CSVs load cleanly, up from `1/113`).

### Fixed — Financially Critical Calculations & Non-Bypassable Risk Gate
- `pie/market/greeks.py`: added `calculate_option_price()`, `rho`, `dividend_yield`, `default_risk_free_rate()` (`6.5%` India / `4.5%` US); exact intrinsic delta at `dte == 0`; raises `ValueError` on invalid inputs instead of `±0.50`.
- `pie/market/payoff.py`: fixed signed debit/credit handling, rejected unknown leg right/action, and added `has_unlimited_loss` / `has_unlimited_profit` flags.
- `pie/market/simulation.py`: included signed `net_premium` in GBM expiration P&L (fixing `POP = 0.0%` on 67/107 tickers), added `cvar_95` Expected Shortfall, and fixed fail-closed invalid-input flags.
- `pie/market/trade_estimate.py`: priced all option legs via Black-Scholes for real signed `net_premium`, `roc_percentage`, and `margin_required`; modeled cash/future legs linearly (`CASH_SWING_SHORT` `net_delta == -1.0`); switched Kelly to Quarter-Kelly (`<= 2%`, `0` on non-positive edge, never forces `>= 1` lot); removed hardcoded fake `backtest_sharpe` list; fixed `^BSESN` Friday→Thursday expiry bug and expired fallback; honored 30–60 DTE on `^NSEI` by default (`allow_nifty_weekly=False`).
- `pie/market/exit_rules.py`: fail-closed `calculate_dte` (raises on unparseable date, preserves negative DTE for expired); fixed Rule 6 multi-leg/credit `TAKE_PROFIT`-at-max-loss bug; fixed Rule 4 Bear Call direction (using legs or `previous_regime`); exempted cash/LEAPS/futures from 21 DTE hard exit; added 50% debit stop-loss.
- `pie/risk/policy.py` *(new)*: deterministic, non-bypassable pre-trade and portfolio risk gate (isolated INR/USD books, defined-risk mandate, Jade Lizard check, DTE `< 21` block, volatility-tiered caps, drawdown circuit breakers & `-12%` kill switch).

### Fixed — Regime Rules, Strategy Symmetry & Backtest Integrity
- `pie/config/models.py`: added optional `volume`, `relative_strength`, `bb_exhaustion` weights + `TrendWeights.unified_11_rule()` preset (preserving legacy 7-weight default based on OOS evidence).
- `pie/market/trend/engine.py`, `scoring.py`, `rules.py`, `matrix.py`: populated `last_price` in `indicator_values`; renormalized `TrendScore` over evaluated rules only; skipped zero-volume indices in `InstitutionalVolumeRule`; added explicit `vix_change_is_ratio` parameter; disqualified unhedged short-vol during VIX panic spikes.
- `pie/market/strategy.py`: made `CREDIT_SPREAD` directionally symmetric (Bear Call vs Bull Put); removed `vix_panic_boost` forced short-gamma Iron Condor mandate (defaults to `NO_TRADE` in panic); eliminated `TRADECRAFT_PUT` phantom `+40` bonus when `last_price` absent; restricted `NIFTY_MEAN_REVERSION` to `PLAYBOOK_UNIVERSE`; rebalanced bonuses (`0/105` saturated at `99.9`).
- `pie/market/nifty_income.py`: fixed broken f-strings and `or`-logic volatility classification (`VIX=26, IVR=15` now `HIGH_UNSTABLE`).
- `pie/market/backtest/engine.py`: restored stateful, vectorized, next-bar-open, cost-aware `TrendBacktester` with bar-by-bar mark-to-market DD and `run_walk_forward_split()`; fixed `run_walk_forward_backtest()` (`ddof=1`, MAR=0 full-sample downside dev, `profit_factor=None` when zero losses).
- `pie/market/performance.py`: removed fabricated `78.4%` fallback stats, `max(..., 23)` floor, and `docs/data` double-counting.
- `pie/cli/app.py`: imported `TradeLeg`, passed `vix`, `trend_score`, and `ema20` through pipeline.

### Verified
- `pytest`: **`115 passed, 0 failed` in `3.78s`** (baseline was `5 failed, 87 passed` in `6.77s`).
- `tests/test_cli.py`: isolated from live `data/` and `reports/` directories.
- Added `tests/test_financial_integrity.py` (23 tests covering Greeks, parity, payoff, MC+CVaR, Kelly, linear cash deltas, BSE expiry, exit rules, risk gate, panic VIX, playbook, alerts, performance honesty, CSV compat, and stateful NIFTY backtest).
