# System Architecture & Technical Specification

> Updated 2026-12-22 to reflect the **actual** implementation (replacing inaccurate 8-rule / Pandas claims) and the target separation between Research, Production Scoring, Deterministic Risk Policy, and Execution.

## 1. System Overview

**Portfolio Intelligence Engine (`pie`)** is a Python 3.12 quantitative market analysis and options strategy advisory system covering Indian (NSE/BSE) and U.S. (NYSE/NASDAQ) equities and indices.

- **Data & Analytics Stack:** Python 3.12, `polars`, `numpy`, `pydantic`, `pyyaml`, `typer`, `rich`, `structlog` (note: `pandas`, `scipy`, `hmmlearn`, `yfinance` are **not** installed).
- **Web Interface:** Zero-dependency `ThreadingHTTPServer` (`pie/web/server.py`) serving vanilla HTML/CSS/JS (`web/`, `docs/`).
- **Execution Mode:** Strictly **advisory / read-only**. No live broker order placement exists; `mcp_nse_server.py` is read-only.

---

## 2. Target Layered Architecture (Separation of Concerns)

```mermaid
flowchart TD
    subgraph DataLayer["1. Data & Validation Layer"]
        Y["YahooFinanceProvider"]
        CSV["CSV Loader (TitleCase & Canonical)"]
        VAL["MarketDataValidator (No Zero-Fill)"]
        MCP["Read-Only NSE MCP Server"]
    end

    subgraph CoreQuant["2. Quantitative Core (Deterministic)"]
        IND["IndicatorEngine (12 Indicators)"]
        TREND["TrendEngine (11 Rules, Unified Weights)"]
        MAT["RegimeConfluenceMatrix (VIX, Benchmark, EMA)"]
        OPT["Greeks / BS Pricer / Payoff / MC + CVaR"]
    end

    subgraph StrategyLayers["3. Strategy Separation"]
        PROD["Production Strategies (Validated Rules)"]
        EXP["Experimental / Research Strategies (Feature-Flagged)"]
    end

    subgraph RiskGate["4. Hard Risk Policy Gate (Non-Bypassable)"]
        RP["RiskPolicy Evaluator (Per-Trade & Portfolio Book)"]
        CB["Drawdown Circuit Breakers & Kill Switch"]
    end

    subgraph Outputs["5. Advisory Reporting & Alerts"]
        CLI["Typer CLI (pie)"]
        WEB["Local Web API (127.0.0.1)"]
        REP["Market-Isolated READMEs & JSON Cache"]
        NOTIF["NotificationDispatcher (Exit Priority Bypass)"]
    end

    Y & CSV --> VAL --> IND --> TREND --> MAT
    MAT --> PROD & EXP
    PROD & EXP --> OPT --> RP --> CB
    RP --> CLI & WEB & REP & NOTIF
    MCP -. read-only live chain .-> OPT
```

**Hard Architectural Rule:** Neither an LLM nor a heuristic `fit_score` may bypass `pie/risk/policy.py`. Failed hard limits force `approved = False` and record explicit breach reason codes.

---

## 3. Actual Indicator & Trend Rule Set (Unified 11-Rule Matrix)

`IndicatorEngine.default()` computes 12 indicators over daily OHLCV (`polars`):
`EMA(20)`, `EMA(50)`, `EMA(100)`, `EMA(200)`, `SMA(20)`, `SMA(200)`, `RSI(2)`, `RSI(14)`, `ATR(14)`, `ADX(14)`, `BB(20, 2.0)`, `P_SHAPE(20)`.

`TrendEngine` evaluates 11 rules (canonical weights sum to 100.0; legacy 7-weight `TrendWeights` defaults preserved for backward compatibility when omitted):

| # | Rule | Legacy CLI Weight | Unified 11-Rule Weight | Notes |
| :---: | :--- | :---: | :---: | :--- |
| 1 | `Price above EMA200` | 30.0 | 20.0 | Macro trend bias |
| 2 | `EMA20 above EMA50` | 20.0 | 15.0 | Short-term crossover |
| 3 | `EMA50 above EMA200` | 20.0 | 15.0 | Structural golden/death cross |
| 4 | `RSI between 50 and 65` | 10.0 | 10.0 | Healthy bullish momentum zone |
| 5 | `ADX above 30` | 10.0 | 10.0 | Trend strength (direction-checked in P1) |
| 6 | `ATR increasing` | 5.0 | 5.0 | True range expansion |
| 7 | `Price making higher highs` | 2.5 | 2.5 | Half of `structure` weight |
| 8 | `Price making higher lows` | 2.5 | 2.5 | Half of `structure` weight |
| 9 | `Institutional Liquidity & Volume Flow` | 0.0 | 7.5 | Skipped (`evaluated=False`) on zero-volume indices |
| 10 | `20-Day Momentum Relative Strength` | 0.0 | 7.5 | 20-bar price return > 0 |
| 11 | `Bollinger Band Non-Overextended` | 0.0 | 5.0 | `%B <= 1.02` (lower crash guard in P1) |

`TrendScore` is normalized to `0.0–10.0` over **evaluated** rules only (`evaluated=True`).

---

## 4. Module Layout

| Package / Module | Responsibility |
| :--- | :--- |
| `pie/config/` | Strict Pydantic YAML config (`AppConfig`, `TrendWeights`). |
| `pie/core/` | Immutable domain models (`MarketSnapshot`, `Position`, `PortfolioSnapshot`, `SignalState`). |
| `pie/market/indicators/` | Pure Polars technical indicators, `IndicatorEngine`, MTF 200-SMA, optional HMM (disabled if `hmmlearn` absent). |
| `pie/market/trend/` | Independent `TrendRule`s, scoring, regime classification, `RegimeConfluenceMatrix`. |
| `pie/market/strategy.py` | Strategy scoring, directional symmetry, feature-flagged experimental separation, `select_strategy()`. |
| `pie/market/greeks.py` | Black-Scholes option pricing & Greeks (`Delta`, `Gamma`, `Theta`, `Vega`, `Rho`) with market-aware `r` and `q`. |
| `pie/market/payoff.py` | Signed debit/credit payoff diagram with unbounded-risk detection. |
| `pie/market/simulation.py` | Monte Carlo GBM simulation including net premium, POP, `VaR 95%`, and `CVaR 95%`. |
| `pie/market/trade_estimate.py` | Strike/expiry selection, BS theoretical net premium, real ROC/margin, Quarter-Kelly sizing, linear cash/future legs. |
| `pie/market/exit_rules.py` | Lifecycle exits (DTE gates, directional short-strike stops, credit/debit PnL limits, fail-closed date parsing). |
| `pie/market/backtest/` | Stateful, next-bar-open, cost-aware `TrendBacktester` + walk-forward metrics. |
| `pie/market/performance.py` | Empirical closed-trade analytics (no fabricated fallback stats). |
| `pie/risk/policy.py` | **Deterministic, non-bypassable hard risk gate** (per-trade + portfolio INR/USD books + circuit breakers). |
| `pie/market_data/` | CSV loader (TitleCase & canonical), validator, snapshot builder. |
| `pie/providers/` | Yahoo Finance HTTP client (no zero-fill volume), news (no fake placeholders), ticker search. |
| `pie/reporting/` | Market-separated README generators, snapshot upsert, priority-isolated alert dispatcher. |
| `pie/cli/`, `pie/web/` | Typer CLI and `127.0.0.1` HTTP API server (with path traversal guard). |
| `mcp_nse_server.py` | Read-only NSE live quote and option chain MCP server. |

---

## 5. Market Scheduling & Isolation Rules

- **Daytime (up to 16:00 IST):** Recommendations run **only for Indian markets (NSE/BSE, INR book)**.
- **After 16:00 IST:** Recommendations run **only for U.S. markets (NYSE/NASDAQ, USD book)**.
- Indian and U.S. books, leaderboards, and risk caps remain **strictly separate**.

---

## 6. Known Architectural Gaps (Tracked in `TODO.md`)

- Full CLI/Web shared orchestrator extraction (`pie/market/analysis.py`).
- Live option-chain bid/ask/OI/IV ingestion feeding `estimate_trade`, `skew.py`, and `risk/policy.py`.
- Persistent portfolio position ledger (replacing per-symbol `state/*.json` overwrite collisions).
- Automated earnings calendar integration (replacing headline keyword check).
