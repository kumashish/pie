# Quantitative Research Log

Records primary sources, testable hypotheses, data periods, assumptions, empirical results, and limitations. Published guidelines are treated as hypotheses requiring validation, not axioms.

---

## 1. Primary Sources & Market Structure References

| Topic | Source | Key Fact / Finding | Verification |
| :--- | :--- | :--- | :--- |
| **NSE Expiry Day Shift (Sept 2025)** | SEBI/HO/MRD/TPD-1/P/CIR/2025/76; NSE Circulars `NSE/FAOP/68589` (17 Jun 2025), `NSE/FAOP/68685` (23 Jun 2025), `NSE/FAOP/68747` (25 Jun 2025) | Effective 1 Sep 2025, all NSE weekly & monthly F&O contracts (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, stock F&O) shifted from Thursday to **Tuesday**. BSE (SENSEX) remained **Thursday**. | Verified via web search on `nseindia.com` (`_last_tuesday` NSE / `_last_thursday` BSE in `trade_estimate.py` are accurate for 2026). |
| **45 DTE / 21 DTE / 50% Profit Target** | CBOE / OCC options education & tastylive systematic studies | Entering short-premium defined-risk trades at ~45 DTE and managing at 50% max profit or 21 DTE reduces P&L volatility and avoids late-stage exponential gamma/pin risk while improving capital turnover. | Treated as hypothesis; must be validated against real historical option chains when available (spot-only CSV cannot validate theta/vega). |
| **Broken-Wing Butterfly (BWB) Management** | tastylive research on 45 DTE credit BWB vs hold-to-expiration | Exiting at 21 DTE or 25–50% profit mitigates asymmetric gamma risk and pin exposure vs holding to expiration. | Hypothesis; current engine lacks option-chain bid/ask/skew to verify actual credit-entry fillability on Indian single stocks. |
| **VIX Spikes & Short-Gamma Risk** | Short-vega mechanics / volatility-regime research | Short iron condors/spreads are net short vega & short gamma; during active VIX expansion (`VIX > 28` or `+20% / 20d`), vega expansion dominates theta, and crashes hit the put wing concurrently with widening spreads. | Supports removing `vix_panic_boost = +35.0` forced Iron Condor mandate in `strategy.py` and defaulting to capital preservation / reduced risk. |
| **CBOE VIX Methodology** | CBOE VIX White Paper | Model-free variance uses near/next-term 30-day interpolation and **two-consecutive-zero-bid truncation** walking outward from `K_0`; `ask >= bid` and `bid > 0` filters prevent illiquid deep-OTM quotes from inflating variance. | `pie/market/vix.py` currently omits two-zero-bid truncation and 30-day interpolation. |
| **Technical Indicators** | J. Welles Wilder Jr. (1978), *New Concepts in Technical Trading Systems* | Canonical RSI/ATR/ADX use SMA-seeded Wilder smoothing and `2*period` warmup for ADX. | Documented in audit; SMA seeding deferred behind zero-fill fixes to keep diffs minimal and preserve existing indicator unit tests. |

---

## 2. Dataset Inventory & Known Limitations

- **Primary Historical Dataset:** `data/market/nifty50_25years_ohlcv_1999_2026.csv`
  - Period: `1999-01-01` to `2026-03-02` (`6,286` daily bars)
  - Nulls: `0`; Duplicate timestamps: `0`; Negative volume: `0`
  - **Limitation:** `1,333` rows (`21.2%`) have `volume == 0` (early index history / vendor gaps).
  - **Limitation:** Price index OHLCV only — **no historical option chains, no IV surface, no dividends (not TRI), no constituent turnover**.
- **Per-Symbol Cache:** `112` daily CSVs (India NSE + US equities/ETFs) stored in lowercase `timestamp,open,high,low,close,volume` schema (previously incompatible with `load_ohlcv_csv`).
- **Missing External Data:** No historical India VIX / US VIX time series CSV, no live option-chain history, no earnings calendar archive.

---

## 3. Research Hypotheses

| ID | Hypothesis | Acceptance Criterion | Result |
| :--- | :--- | :--- | :--- |
| **H1** | Fixing Monte Carlo (`simulation.py`) and Payoff (`payoff.py`) to include BS-estimated net credit/debit eliminates the `POP = 0.0%` bug on short-premium structures and matches analytical bounds. | Credit spreads & ICs yield `POP` in realistic `[40%, 95%]` range; debit spread `max_loss == debit`, credit spread `max_profit == credit`; `cvar_95 >= var_95`. | **PASS** (`^NSEI` CS `POP = 88.2%`, `VaR95 = 622.43`, `CVaR95 = 644.11`; US ICs `POP = 71.0%–74.3%`) |
| **H2** | Fixing `CASH_SWING_SHORT` (linear delta `-1.0`), `exit_rules.py` (Rule 6 leg-role check & Rule 4 direction), and `^BSESN`/`^NSEI` expiry rules eliminates inverted risk signals. | Zero `TAKE_PROFIT` triggers on losing short-leg breaches; `CASH_SWING_SHORT` `net_delta == -1.0`; `^BSESN` gets Thursday expiry; `^NSEI` defaults to 30–60 DTE. | **PASS** (verified by `tests/test_financial_integrity.py` & `tests/test_trade_estimate.py`) |
| **H3** | Removing `vix_panic_boost = +35.0`, fixing `CREDIT_SPREAD` directional asymmetry, populating `last_price`, and rebalancing stacked credit bonuses eliminates `99.9` saturation and improves regime alignment. | `BULL`/`BEAR` regimes select directional defined-risk credit spreads (not forced Iron Condor); mirrored setups are symmetric; `TRADECRAFT_PUT` doesn't get spurious `+40` bonus; panic VIX blocks unhedged short-vol and prefers `NO_TRADE`. | **PASS** (`0/105` saturated at `99.9`; `BULL`/`BEAR` both `78.3`, `STRONG_BULL`/`STRONG_BEAR` both `92.7`; panic VIX returns `NO_TRADE`) |
| **H4** | Restoring stateful, next-bar-open, cost-aware `TrendBacktester` with walk-forward IS/OOS splits exposes true trend-signal performance (gross vs net of realistic friction). | Produces reproducible multi-trade metrics on 6,286 NIFTY rows in `< 10s`; reports compounded equity, mark-to-market DD, transaction costs, and IS vs OOS degradation objectively. | **PASS** (135–146 ms; discovered 11-weight overfits OOS: `+2.91%` vs Legacy 7-weight `+34.31%` net of 10 bps/side!) |
| **H5** | Renormalizing `calculate_trend_score` over evaluated rules and skipping zero-volume indices removes downward score bias on `^NSEI` and new listings. | Missing `EMA200` on 100-bar uptrend scores `>= 8.0` (not capped at `7.0`); zero-volume index bars mark volume rule `evaluated=False`. | **PASS** (verified by `test_trend_score_renormalizes_over_evaluated_rules`) |
| **H6** | Separating India (INR) and US (USD) hard risk limits in `pie/risk/policy.py` guarantees non-bypassable rejection of undefined-risk, DTE `< 21` short-gamma, oversized, and drawdown-breached trades. | 100% deterministic rejection on test matrix regardless of `fit_score = 100`. | **PASS** (bonus catch: immediately blocked negative-EV deep-OTM credit spreads with `credit/width ~ 8–12%` where Kelly returned `0%`) |

### New Research Finding — Low Credit-to-Width Ratio Trap
During live US local evaluation (`VIX=18`, `1.0×EM` short distance, `1.0×ATR` wing width), Black-Scholes credit averaged only **8–12% of wing width** (`ROC 8.6%` on `^NSEI`, `b ≈ 0.09`). Breakeven win rate at `b = 0.09` is **`91.7%`**, exceeding the strategy's `84–89%` MC POP! The new Quarter-Kelly sizing + `risk/policy.py` gate correctly **blocked** all 8 US tickers rather than forcing 5% allocation. **Next research task:** calibrate short strike delta (20–30Δ vs 15Δ) and minimum wing width to satisfy `credit / width >= 0.25` (net of realistic bid-ask slippage) before allowing entries.
