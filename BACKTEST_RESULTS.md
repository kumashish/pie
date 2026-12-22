# Backtest Results & Baseline Comparison (`BACKTEST_RESULTS.md`)

> All numbers below are measured directly from repository datasets. Missing historical options data is explicitly disclosed — no option P&L results are fabricated.

---

## 1. Dataset & Limitations

- **Instrument:** `^NSEI` (NIFTY 50 Price Index)
- **File:** `data/market/nifty50_25years_ohlcv_1999_2026.csv`
- **Date Range:** `1999-01-01` to `2026-03-02` (`6,286` daily bars)
- **Data Quality:** `0` nulls, `0` duplicates, `0` negative volume, **`1,333` zero-volume rows (21.2%)**
- **Critical Limitations:**
  1. Measures **directional underlying index returns**, NOT option spread/condor/BWB P&L (no historical option chains, IV surface, theta, or pin risk).
  2. Price index (excludes dividends / TRI) and reflects survivorship-free index history only for `^NSEI`.
  3. Assumes frictionless short borrow when shorting spot index proxy; real execution requires NIFTY futures (basis/roll cost) or options.

---

## 2. Historical Baseline (Before Refinement)

| Run | Source | Trades | Win Rate | Avg Return | Cum Return | Max Drawdown | Runtime | Status |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Doc Claim** | `docs/backtests/nifty50_1999_2026.md` | 377 | 39.5% | +0.68% | +255.41% | -48.41% | N/A | **Not reproducible** (engine was gutted in `86aeddd`) |
| **Actual Baseline Code** | `TrendBacktester.run()` (`18bed03`) | **1** | **100.0%** | **+2691.39%** | **+2691.39%** | **0.00%** | 58.5 ms | **Invalid** (buy-and-hold stub ignoring `TrendEngine`) |
| **Hardcoded Trade Sharpe** | `trade_estimate.py:523` | 10 (fake) | — | — | — | — | — | **Fabricated** (`3.14` on every ticker) |
| **Performance Tracker** | `README.md:65` / `performance.py` | 1 closed | 0.0% | +0.0% | +0.0% | 0.0% | — | **Corrupted** (double-counts snapshot + `COST` SL>entry; fakes `78.4%` if empty) |

---

## 3. Post-Refinement Stateful Backtest Results (`^NSEI`, 1999–2026)

Restored stateful `TrendBacktester` executes **next-bar open** (zero same-bar lookahead), compounds equity, tracks **bar-by-bar mark-to-market max drawdown**, and runs `6,286` daily rows in **~135–146 ms**. Annualized Sharpe/Sortino use `ddof=1`, `MAR=0` full-sample downside deviation, `risk_free_rate=6.5%` (India), and actual realized trades/year.

| Variant | Period | Cost (bps/side) | Exec Lag | Trades | Win Rate | Avg Ret | Cum Return | Max DD | PF | Sharpe | Sortino | Runtime |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Legacy 7-Weight** | Full (1999–2026) | 0 | Next Open | 408 | 41.9% | +0.67% | +542.24% | -46.72% | 1.42 | 0.14 | 0.31 | 146.4 ms |
| **Legacy 7-Weight** | Full (1999–2026) | 10 | Next Open | 408 | 39.2% | +0.47% | +184.39% | -56.00% | 1.28 | 0.03 | 0.06 | 137.3 ms |
| **Legacy 7-Weight** | IS (65% / ~1999–2016) | 10 | Next Open | 255 | 38.0% | +0.56% | +94.33% | -54.52% | 1.27 | 0.05 | 0.12 | 63.5 ms |
| **Legacy 7-Weight** | OOS (35% / ~2017–2026) | 10 | Next Open | 143 | 38.5% | +0.27% | **+34.31%** | -23.56% | **1.25** | -0.12 | -0.23 | 63.5 ms |
| **Unified 11-Weight** | Full (1999–2026) | 0 | Next Open | 506 | 42.3% | +0.55% | +702.75% | -41.80% | 1.46 | 0.16 | 0.40 | 134.9 ms |
| **Unified 11-Weight** | Full (1999–2026) | 10 | Next Open | 506 | 38.5% | +0.35% | +192.36% | -53.28% | 1.27 | 0.01 | 0.02 | 133.9 ms |
| **Unified 11-Weight** | IS (65% / ~1999–2016) | 10 | Next Open | 326 | 36.5% | +0.48% | +153.82% | -51.51% | 1.32 | 0.08 | 0.21 | 69.6 ms |
| **Unified 11-Weight** | OOS (35% / ~2017–2026) | 10 | Next Open | 171 | 41.5% | +0.06% | **+2.91%** | -24.27% | **1.06** | -0.39 | -0.62 | 69.6 ms |

### Key Quantitative Findings
1. **Friction destroys 65–73% of gross compounded returns:** At 10 bps/side (20 bps round-trip), Legacy 7-Weight drops from `+542.24%` to `+184.39%`; Unified 11-Weight drops from `+702.75%` to `+192.36%`.
2. **In-sample vs. out-of-sample overfitting signal:** Unified 11-Weight adds +98 trades (higher turnover) and beats Legacy 7-Weight in-sample (`+153.82%` vs `+94.33%`), yet **underperforms materially out-of-sample** (`+2.91%`, PF `1.06`, Sharpe `-0.39` vs `+34.31%`, PF `1.25`, Sharpe `-0.12`). **Decision:** Keep Legacy 7-Weight as the conservative CLI/backtest default; do **not** auto-promote the 11-weight rule set without further turnover reduction / regime hysteresis.
3. **Negative risk-adjusted Sharpe vs. 6.5% India T-bill:** Both directional spot-reversal trend rules fail to beat a 6.5% risk-free hurdle net of 10 bps/side costs out-of-sample — underscoring the need to validate real **options** P&L (theta/VRP) on historical option chains before live deployment.

---

## 4. Before vs. After Single-Trade Pipeline Comparison (`^NSEI`)

| Metric | Baseline (`18bed03`) | Post-Refinement | Change |
| :--- | :---: | :---: | :--- |
| **Runtime (single symbol)** | `142.7 ms` | **`25.9 ms`** | **5.5× faster** |
| **CSV Loader compatibility** | `1 / 113` CSVs | **`113 / 113` CSVs** | Fixed lowercase canonical support |
| **Net Premium (Credit Spread / IC)** | Not tracked | **`-55.33`** (BS credit) | Signed debit/credit pricing |
| **Monte Carlo `POP`** | **`0.0%`** (67/107 tickers) | **`88.2%`** (`^NSEI` CS) | Fixed missing net premium |
| **Tail Risk (`VaR 95%` / `CVaR 95%`)** | `400.0` / missing | `622.43` / **`644.11`** | Added Expected Shortfall (`CVaR >= VaR`) |
| **`backtest_sharpe`** | **`3.14` (hardcoded fake)** | **`None` (honest)** | Removed fake return list |
| **`roc_percentage`** | **`65.0%` (hardcoded)** | **`8.6%` (real BS credit/risk)** | Exposed low-credit OTM wing trap |
| **Strategy `99.9` saturation** | Frequent (`IC`/`BWB` capped) | **`0 / 105 (0.0%)`** | De-saturated & symmetric regimes |
| **Risk Gate (`risk_policy.py`)** | None | **`BLOCK`** (zero-edge Kelly) | Non-bypassable deterministic gate |
| **`pytest` suite** | `5 failed, 87 passed` | **`115 passed, 0 failed`** (3.78s) | +23 new financial integrity tests |
