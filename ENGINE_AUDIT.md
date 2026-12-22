# Portfolio Intelligence Engine — Comprehensive Audit

**Audit Date:** 2026-12-22  
**Baseline Commit:** `18bed03` (`main`)  
**Scope:** End-to-end audit across Quantitative Research, Portfolio Risk, Software Architecture & Data Integrity, and Independent Adversarial Review.

---

## 1. Executive Summary

The repository has a clean core architecture (`polars`, `pydantic`, `typer`, `structlog`), strong modular intent, and 113 local market CSV files (including 25+ years of NIFTY 50 daily OHLCV: 1999-01-01 to 2026-03-02, 6,286 rows). However, **multiple financially critical calculations, risk gates, and reported metrics are broken, fabricated, or drifting across entrypoints**:

- **Measurement layer integrity:** `TrendBacktester.run()` was gutted to a 1-trade buy-and-hold stub; `trade_estimate.py` computes `backtest_sharpe` from a hardcoded list of 10 numbers (`3.14` everywhere); `performance.py` fabricates `78.4%` win rate when returns are empty and double-counts `snapshot.json` + `docs/data/*.json`.
- **Options math & risk defects:** `simulation.py` omits net credit/debit (reporting `POP = 0.0%` on 67/107 tickers); `payoff.py` subtracts full wing width as a debit on credit spreads; `trade_estimate.py` models `CASH_SWING_SHORT` as a short put (positive delta on a short position!) and forces Kelly allocation to `5.0%` even at `fit_score = 0`; `exit_rules.py` triggers `TAKE_PROFIT` on losing short legs of Bear Call Spreads, Iron Condors, Short Strangles, and Jade Lizards, and silently defaults unparseable expirations to `DTE = 30`.
- **Strategy & regime scoring bugs:** `last_price` is never populated in `indicator_values`, causing `TRADECRAFT_PUT` to grant `+40.0` bonus to every stock and `NIFTY_MEAN_REVERSION` to score `0.0` everywhere. `matrix.py` is dead code in CLI & Web runs. `vix_panic_boost = +35.0` mandates selling short-gamma Iron Condors during VIX spikes. Stacked credit bonuses cram 87% of live recommendations into 3 strategies (`iron_condor`, `credit_spread`, `broken_wing_butterfly`).
- **Data integrity & security:** `yahoo.py:138` fills missing volume with `0` (violating project rule); `news.py:125-147` fabricates placeholder headlines containing `"Earnings"` (triggering `-30` penalties offline); `web/server.py` lacks path-traversal guards and binds `0.0.0.0`; `mcp_nse_server.py` lacks URL encoding, index aliasing, and multi-cookie parsing; `state/*.json` suffers schema collisions between `SignalStateManager` and `split_market_runner.py`.
- **Missing dependencies:** `hmmlearn`, `scipy`, `pandas`, and `yfinance` are **not installed** in `.venv`; `hmm.py` silently returns `{0.33, 0.33, 0.34}` on every run.

---

## 2. Baseline Metrics (Before Any Changes)

| Metric | Baseline Value | Notes |
| :--- | :--- | :--- |
| **Git Status** | Clean on `main` (`18bed03`) | Baseline `pytest` later mutated `reports/market/snapshot.json` and `all_trades.md` via `test_cli.py` |
| **pytest** | **5 failed, 87 passed** (92 total, 6.77s) | 3 strategy scoring, 1 NIFTY expiry/DTE, 1 QuickSelect UI chip test |
| **ruff** | **537 errors** | Mostly line-length/style/unused imports across `pie/`, `tests/`, `.github/scripts/` |
| **mypy (strict)** | **112 errors** in 18 / 85 files | Includes `Name "TradeLeg" is not defined` in `pie/cli/app.py:102` |
| **`TrendBacktester.run()` (`^NSEI` 1999–2026)** | 1 trade, `100.0%` win, `+2691.39%`, `0.0%` DD (58.5ms) | Broken buy-and-hold stub; does NOT reproduce `docs/backtests/nifty50_1999_2026.md` |
| **Single-symbol pipeline (`^NSEI`)** | `142.7 ms` | CLI vs Web weights diverge; `pop=0.0`, `var95=400.0`, `sharpe=3.14`, `roc=65.0` |
| **Live snapshot (`reports/market/snapshot.json`)** | 107 rows | IC: 34 (31.8%), CS: 30 (28.0%), BWB: 29 (27.1%), others: 14 (13.1%) |
| **Data cache (`data/market/`)** | 113 CSVs | 1 TitleCase (`nifty50_25years...`, 6,286 rows, 1,333 zero-vol rows); 112 lowercase (rejected by `load_ohlcv_csv`) |
| **Static JSON (`docs/data/`, `web/data/`)** | 108 files each | 67/107 tickers report `probability_of_profit = 0.0` |
| **State files (`state/`)** | 106 files | 101 contain both `SignalState` and `cash_entry` (collision hazard) |

---

## 3. Consolidated Findings by Severity

### Critical (P0 — Financial Correctness, Risk Safety, Security)

| ID | Area | File & Lines | Finding |
| :--- | :--- | :--- | :--- |
| **C-01** | Backtest | `pie/market/backtest/engine.py:119-152` | `TrendBacktester.run()` ignores `indicators` and `trend_engine`; returns 1 buy-and-hold trade with `0.0%` max DD. |
| **C-02** | Simulation | `pie/market/simulation.py:59-71` | Omits net credit/debit from expiration PnL -> `POP = 0.0%` for all short-premium structures (67/107 tickers) and `VaR95 = 0.0` for all debit spreads. |
| **C-03** | Payoff | `pie/market/payoff.py:40`, `trade_estimate.py:513` | Always subtracts `net_premium` and caller passes `margin_req` (`width`), treating credit spreads as full-width debits. |
| **C-04** | Exit Rules | `pie/market/exit_rules.py:124-161` | Rule 6 assumes `legs[0]=long, legs[1]=short` for all >=2-leg trades, firing `TAKE_PROFIT` at **max loss** on Bull Put, Bear Call, Iron Condor, BWB, Ratio Put, and immediately at entry on Short Strangle / Jade Lizard / Protected Future. |
| **C-05** | Exit Rules | `pie/market/exit_rules.py:54, 108` | Unparseable expiry silently returns `DTE = 30` (bypassing 21/14/10 DTE gates). `"credit spread"` classified as bullish (inverts EMA20 stop for Bear Call Spreads). |
| **C-06** | Fake Metrics | `pie/market/trade_estimate.py:523` | Hardcoded fake returns `[0.15, 0.12, -0.05, ...]` produce fake `backtest_sharpe = 3.14` on every ticker. |
| **C-07** | Fake Metrics | `pie/market/performance.py:146-154` | Fabricates `78.4%` win rate / `+4.2%` avg / `-5.2%` DD when returns empty; floors `total_signals = 23`; double-counts `snapshot.json` and `docs/data/*.json`. |
| **C-08** | Delta Sign | `pie/market/trade_estimate.py:349-361, 418-442` | `CASH_SWING_SHORT` modeled as `sell PUT @ spot` (positive delta ~`+0.50` instead of `-1.0`!). `CASH_SWING_LONG` and futures modeled as `buy CALL @ spot`. |
| **C-09** | Kelly Sizing | `pie/market/trade_estimate.py:97-122, 466` | `win_prob = 0.50 + 0.35 * raw_p` with hardcoded `b=1.25` forces `5.0%` max allocation even at `fit_score = 0`. `suggested_lots = max(1, ...)` ignores lot size / account limit. |
| **C-10** | Strategy | `pie/market/strategy.py:239, 478-492` | `vix_panic_boost = +35.0` mandates selling short-gamma Iron Condors during active VIX spikes (`VIX > 28` or `+20% / 20d`). Line 481 tie-break bug prevents `IRON_BUTTERFLY` from ever winning. |
| **C-11** | Strategy | `pie/market/strategy.py:349, 390`, `matrix.py:141-150` | `last_price`, `VIX`, `VIX_20D_CHANGE` never populated in `indicator_values`. `TRADECRAFT_PUT` grants `+40.0` touch bonus to **every** stock; `NIFTY_MEAN_REVERSION` always scores `0.0`; `matrix.py` is dead code in CLI/Web. |
| **C-12** | Expiry | `pie/market/trade_estimate.py:604-605, 651` | `is_us` matches `^BSE*` (`^BSESN` Sensex gets US 3rd-Friday expiry instead of BSE last Thursday). Fallback `expirations[0]` can return a past date. `^NSEI` weekly override violates 21 DTE exit gate at entry. |
| **C-13** | Risk Controls | System-wide | Zero portfolio-level risk controls: no aggregate Greeks (gamma/vega/rho dropped), correlation, sector cap, margin utilization, collateral haircut, CVaR, stress grid, drawdown circuit breakers, or earnings calendar. |
| **C-14** | Alerts | `pie/reporting/notifications.py:62-68, 218-222` | Exit alerts filtered by conviction threshold (low-score exits dropped!) and share 3-message cap with entries. Queue deleted via `unlink()` before HTTP send succeeds. |
| **C-15** | Zero-Fill / Fake Data | `pie/providers/yahoo.py:138`, `pie/providers/news.py:125-147` | `yahoo.py` fills missing volume with `0` (project rule violation). `news.py` injects 3 fabricated bullish articles mentioning `"Quarterly Earnings"` on error, triggering false `-30` penalties in `strategy.py:119`. |
| **C-16** | Security | `pie/web/server.py:522-530, 571`, `mcp_nse_server.py:46-48, 59, 100` | Path traversal vulnerability in static file server (`web/server.py`). Unsanitized symbol interpolation & missing cookie list / index alias / ATM strike filtering in `mcp_nse_server.py`. |

### High (P1 — Quantitative Accuracy, Consistency, Explainability)

| ID | Area | File & Lines | Finding |
| :--- | :--- | :--- | :--- |
| **H-01** | Strategy Symmetry | `pie/market/strategy.py:225, 422, 521-549` | `CREDIT_SPREAD` uses `rsi_bull_bonus`, `max(weekly_bull, weekly_bear)`, `p_shape_bonus`, and sits in `bullish_types` unconditionally — penalizing Bear Call Spreads in weekly downtrends and inverting RSI wait guardrails. |
| **H-02** | Score Saturation | `pie/market/strategy.py:196-246, 306-320` | Unconditional `+30.0` credit/theta bonuses + arbitrary divisors (`1.15` vs `1.55`) saturate scores at `99.9` and cram 87% of recommendations into 3 strategies. |
| **H-03** | Playbook Bug | `pie/market/nifty_income.py:167-192, 374-376, 398-399` | `or`-logic classifies `VIX=26, IVR=15` as `VERY_LOW`. Broken f-strings output literal Python syntax / crash on `None`. Fails open (`is_liquid_fno=True, risk_limits_passed=True`). |
| **H-04** | Trend Rules | `pie/market/trend/rules.py:150-347` | `ADXStrongRule`, `ATRIncreasingRule`, `InstitutionalVolumeRule`, and `BollingerExhaustionRule` (`%B <= 1.02`) all award bullish points during market crashes. `InstitutionalVolumeRule` fails on zero-volume indices (`^NSEI`). `HigherHighs`/`HigherLows` use 2 bars, not 20-day swing structure. |
| **H-05** | Trend Scoring | `pie/market/trend/scoring.py:12-16` | Unevaluated rules (`evaluated=False`) included in `total_weight`, biasing scores downward when indicators are unavailable. |
| **H-06** | Matrix Unit Bug | `pie/market/trend/matrix.py:50` | Heuristic `change_val * 100 if -1 <= change_val <= 1` turns `+0.8%` into `+80%` (false panic!). |
| **H-07** | Config Drift | `pie/config/models.py:31-37`, `cli/app.py:174`, `web/server.py:155` | CLI uses 7 weights; Web hardcodes 10 weights; `ARCHITECTURE.md` says 8 rules; `README.md` says 11 rules (10 rows). CLI and Web also compute different `iv_rank`, grades, and `fit_score`. |
| **H-08** | Greeks & Skew | `pie/market/greeks.py:33, 44-48`, `skew.py:29-33`, `trade_estimate.py:520` | `calculate_greeks` returns `±0.50` on invalid/`dte<=0` inputs; hardcodes `r=0.05` (wrong for India); omits `q` and `rho`. `skew.py` is an RSI/%B oscillator proxy always returning `0.0` in pipeline. |
| **H-09** | CBOE VIX | `pie/market/vix.py:37-211` | Missing two-consecutive-zero-bid truncation, `bid > 0` check, and 30-day variance interpolation. `calculate_realized_vix` doesn't filter `close <= 0`/`NaN`/`inf` and collapses gaps before `.shift(1)`. |
| **H-10** | HMM | `pie/market/indicators/hmm.py:20-69` | `hmmlearn` not installed; `X[-1:]` discards history in `predict_proba`; uses collinear `|r|` with `diag` cov; sorts only by mean return; silent `{0.33, 0.33, 0.34}` fallback. |
| **H-11** | CSV & State | `pie/market_data/csv_loader.py:10-99`, `core/signal_state.py:52-74` | `load_ohlcv_csv` rejects all 112 lowercase cached CSVs. `SignalStateManager.save_state()` wipes `cash_entry`/`cash_direction` written by `split_market_runner.py`. |
| **H-12** | Backtest Math | `pie/market/backtest/engine.py:51-63` | Uses `ddof=0`, divides downside variance by `len(losses)` instead of `n`, hardcodes `sqrt(12)` annualization, emits magic `profit_factor = 99.9`. |

### Medium (P2 — Maintainability, Duplication, Hygiene)

- Duplicated symbol universes, filename sanitization (3 schemes), leg formatters, batch refresh loops (`recos.py` vs `generate_web_data.py`), and `snapshot.json` overwrite semantics wiping CLI exit signals.
- Naive timestamps treated inconsistently across UTC/IST in `readme_update.py`.
- `web/server.py:179, 437` calls `StockNewsProvider.fetch_news` twice per request.
- `generate_web_data.py:280` writes mutable `high_score_signals.json` inside `pie/reporting/`.
- `split_market_runner.py:359-360` markdown separator has 13 columns for a 12-column header.
- `test_cli.py` writes directly into live `data/market/SPY.csv` and `reports/market/snapshot.json`.
- `mypy` strict has 112 errors (including unimported `TradeLeg` in `pie/cli/app.py:102`); `ruff` has 537 errors.
- `closed_trades.md:17` contains degenerate identical-strike spread (`10500 Call / 10500 Call`).
- `README.md:65` reports 1 closed trade vs 14 in `reports/market/closed_trades.md`; `all_trades.md` is empty.

---

## 4. Prioritized Resolution Roadmap

See [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) for tasks, dependencies, acceptance criteria, and live status.
