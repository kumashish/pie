# Implementation Plan — Engine Refinement

Prioritized tasks with dependencies, measurable acceptance criteria, and completion status.

## Status Legend
- `[DONE]` Implemented, tested, and verified against baseline
- `[IN_PROGRESS]` Actively being worked on
- `[PENDING]` Planned for this or subsequent session
- `[DEFERRED]` Requires external API / paid data / user approval

---

## Phase 0 — Discovery, Baseline & Governance
| ID | Task | Deps | Acceptance Criteria | Status |
| :--- | :--- | :--- | :--- | :--- |
| **P0-01** | Inspect repo, git status, docs, configs, data, tests | — | Full inventory & data flow mapped | `[DONE]` |
| **P0-02** | Capture reproducible baseline (`pytest`, `ruff`, `mypy`, backtest, pipeline) | P0-01 | Baseline recorded in `ENGINE_AUDIT.md` & `BACKTEST_RESULTS.md` | `[DONE]` |
| **P0-03** | Execute 4 parallel audit streams (Quant, Risk, Architecture, Adversarial) | P0-02 | Consolidated findings with exact file/line citations | `[DONE]` |
| **P0-04** | Create/update 8 persistent governance docs | P0-03 | All 8 markdown files created & synchronized | `[DONE]` |

## Phase 1 — Critical Correctness, Data Integrity & Security (P0)
| ID | Task | Deps | Acceptance Criteria | Status |
| :--- | :--- | :--- | :--- | :--- |
| **P1-01** | Remove `.fill_null(0)` in `pie/providers/yahoo.py` & fake `"Earnings"` news in `pie/providers/news.py` | P0-04 | Null volume never zero-filled; news error returns `[]` | `[DONE]` |
| **P1-02** | Fix `pie/web/server.py` path traversal, default bind `127.0.0.1`, truthful `vix_source`, `data_source`, duplicate news call, and pass `vix` into `select_strategy()` | P1-01 | `..` traversal returns 403/404; `vix_source` accurate on fallback; `fetch_news` called once | `[DONE]` |
| **P1-03** | Fix `mcp_nse_server.py` URL encoding, symbol validation, NSE index aliases, `get_all("Set-Cookie")`, and nearest-ATM strike filter | P0-04 | `M&M` & `^NSEI` map cleanly; no URL injection; nearest 20 strikes returned | `[DONE]` |
| **P1-04** | Fix `pie/market/greeks.py`: exact intrinsic delta at `dte==0`, raise on invalid spot/strike/vol, add `calculate_option_price()`, `rho`, `dividend_yield`, market-aware `risk_free_rate` | P0-04 | Put-call parity holds `< 1e-4`; invalid inputs fail loudly (never `±0.50`) | `[DONE]` |
| **P1-05** | Fix `pie/market/payoff.py`: signed credit/debit handling, reject unknown right/action, flag `has_unlimited_loss` / `has_unlimited_profit` | P1-04 | Credit spreads show positive payoff inside short strikes; naked call flags unlimited loss | `[DONE]` |
| **P1-06** | Fix `pie/market/simulation.py`: include `net_premium`, add `cvar_95`, fix invalid-input units/flags | P1-04 | Credit spreads produce realistic `POP` (typically 55–85%, never `0.0%`); `cvar_95 >= var_95` | `[DONE]` |
| **P1-07** | Fix `pie/market/trade_estimate.py`: BS theoretical net premium, real `roc_percentage`/margin, linear cash/future deltas (`-1.0` short), Quarter-Kelly (`<= 2%`, `0` on non-positive edge, no forced `>= 1` lot), remove fake `backtest_sharpe`, fix `^BSESN` expiry & expired fallback, NIFTY 30–60 DTE default flag, bearish stop/target direction | P1-04, P1-05, P1-06 | Zero hardcoded `[0.15, ...]` Sharpe; `CASH_SWING_SHORT` `net_delta == -1.0`; `^BSESN` gets Thursday expiry; `^NSEI` honors 30–60 DTE | `[DONE]` |
| **P1-08** | Fix `pie/market/exit_rules.py`: fail-closed `calculate_dte`, fix Rule 6 multi-leg/credit/short-strangle bugs, fix Rule 4 Bear Call direction, exempt cash/LEAPS from 21 DTE hard exit, add debit stop-loss | P1-07 | Bear Call & Iron Condor max-loss breaches fire `STOP_LOSS` (never `TAKE_PROFIT`); unparseable date fails closed | `[DONE]` |
| **P1-09** | Fix `pie/reporting/notifications.py`: exit/risk alerts bypass score cap & take priority; delete queue only after send | P0-04 | Low-score exit alert dispatches even with 3+ high-score entries; HTTP failure retains queue | `[DONE]` |
| **P1-10** | Implement deterministic non-bypassable `pie/risk/policy.py` & wire hard limits (per-trade + portfolio INR/USD books + circuit breakers) | P1-07 | Undefined-risk, DTE `< 21` short-gamma, drawdown breach, concentration & missing data all return `approved=False` | `[DONE]` |

## Phase 2 — Quantitative Engine, Strategy Symmetry & Backtest Integrity (P1)
| ID | Task | Deps | Acceptance Criteria | Status |
| :--- | :--- | :--- | :--- | :--- |
| **P2-01** | Fix `pie/config/models.py` (`TrendWeights` optional extra keys), `scoring.py` (renormalize over evaluated rules), `trend/engine.py` (populate `last_price`), `rules.py` (zero-volume index skip, directional `ADX`/`BB` guards) | P0-04 | Missing `EMA200` doesn't cap score at 7.0; `^NSEI` zero-vol doesn't penalize liquidity; `last_price` present | `[DONE]` |
| **P2-02** | Fix `pie/market/trend/matrix.py`: explicit `vix_change_is_ratio` flag (no heuristic scaling), disqualify unhedged short-vol in VIX spikes | P2-01 | `+0.8%` never triggers panic; `+25%` always does; `naked_put/call` & `short_strangle` blocked in panic | `[DONE]` |
| **P2-03** | Fix `pie/market/strategy.py`: Bear/Bull `CREDIT_SPREAD` symmetry, remove `vix_panic_boost` forced short-gamma IC, fix `IRON_BUTTERFLY` tie-break, rebalance stacked bonuses, fix `TRADECRAFT_PUT` missing-`last_price` bug, gate `NIFTY_MEAN_REVERSION` to `PLAYBOOK_UNIVERSE`, separate experimental strategy flag | P2-01, P2-02 | `BULL` & `BEAR` tests pass; symmetric mirrored scores; `< 5%` saturation at `99.9`; `NO_TRADE` preferred in panic spikes | `[DONE]` |
| **P2-04** | Fix `pie/market/nifty_income.py`: f-string syntax bugs, `or` -> safe conservative `classify_iv_regime`, `rsi2 == 0.0` formatting, fail-closed `risk_limits_passed` | P0-04 | `VIX=26, IVR=15` never returns `VERY_LOW`; markdown formatter renders cleanly with `None` fields | `[DONE]` |
| **P2-05** | Restore stateful, next-bar-open, cost-aware `TrendBacktester` with vectorized/rolling speed, compounded equity, bar-by-bar DD, corrected Sharpe/Sortino/PF/Calmar, and walk-forward split helper | P2-01 | Runs 6,286 NIFTY rows in `< 10s` with real multi-trade results, net-of-cost & OOS split | `[DONE]` |
| **P2-06** | Fix `pie/market/performance.py`: remove fake `78.4%` fallback & `max(..., 23)`, eliminate `snapshot.json` + `docs/data` double-counting | P0-04 | Empty returns yield `None` metrics honestly | `[DONE]` |
| **P2-07** | Fix `pie/market_data/csv_loader.py` (accept TitleCase & canonical lowercase CSVs) & `pie/cli/app.py` (`TradeLeg` import, pass `vix`/`ema20`) | P2-01 | All 113 CSVs load cleanly; `mypy pie/cli/app.py` drops `[name-defined]` error | `[DONE]` |

## Phase 3 — Verification, Tests & Benchmarking (P1/P2)
| ID | Task | Deps | Acceptance Criteria | Status |
| :--- | :--- | :--- | :--- | :--- |
| **P3-01** | Add automated unit tests for `greeks`, `payoff`, `simulation` (incl. CVaR), `kelly`, `exit_rules` multi-leg/credit, `risk/policy`, `nifty_income`, `notifications` exit bypass, `backtest` stateful/costs/walk-forward, `performance` empty-honesty, `csv_loader` lowercase | P1-*, P2-* | All new financially critical tests pass | `[DONE]` |
| **P3-02** | Fix `test_cli.py` live-repo pollution & update stale `test_web_app.py` chip check | P1-02, P2-07 | `pytest` makes zero mutations to `data/` or `reports/` | `[DONE]` |
| **P3-03** | Run full test suite, backtest comparison (`^NSEI` 1999–2026 + IS/OOS + gross vs net-of-cost), and benchmark strategy distribution | P3-01, P3-02 | Objective before/after table recorded in `BACKTEST_RESULTS.md` & `CHANGELOG.md` | `[DONE]` |

## Phase 4 — Deferred / Future Work (Requires Live Data / Larger Refactor)
| ID | Task | Reason Deferred | Status |
| :--- | :--- | :--- | :--- |
| **P4-01** | Wire live option-chain bid/ask/OI/IV into `estimate_trade`, `skew.py`, and `risk/policy.py` | Requires live brokerage/exchange option-chain feed | `[DEFERRED]` |
| **P4-02** | Earnings calendar API integration | External API / subscription decision | `[DEFERRED]` |
| **P4-03** | Persistent multi-leg portfolio ledger & paper/shadow execution adapter | Larger architectural change; requires user approval | `[DEFERRED]` |
| **P4-04** | Shared `pie/market/analysis.py` unifying CLI/Web/Batch & splitting `state/cash/` | Medium refactor; track after P1/P2 stability | `[DEFERRED]` |
| **P4-05** | Clean remaining `ruff` (537) & legacy `mypy` test annotation errors | Hygiene sweep outside critical financial fixes | `[DEFERRED]` |
