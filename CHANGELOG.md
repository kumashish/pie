# Changelog

All notable refinements to the Portfolio Intelligence Engine are recorded chronologically with hypothesis, evidence, and verification status.

## [Unreleased] — 2026-12-22 Autonomous Refinement

### Added (Governance & Planning)
- Created `ENGINE_AUDIT.md` consolidating 4 parallel read-only audit streams (Quantitative Research, Portfolio Risk, Software Architecture & Data Integrity, Independent Adversarial Review).
- Updated `ARCHITECTURE.md` to reflect the actual 12-indicator / 11-rule Polars architecture and target Research / Production / Hard Risk Gate / Execution separation.
- Created `IMPLEMENTATION_PLAN.md`, `RESEARCH_LOG.md`, `RISK_POLICY.md`, `BACKTEST_RESULTS.md`, `CHANGELOG.md`, and `TODO.md`.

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
