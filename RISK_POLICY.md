# Portfolio & Trade Risk Policy (`RISK_POLICY.md`)

**Enforcement Principle:** Every rule in this document is implemented deterministically in [`pie/risk/policy.py`](pie/risk/policy.py). **No LLM, heuristic scorer, or `fit_score` may override a failed hard limit.** All risk checks **fail closed**: missing, invalid, or stale required inputs reject new entries (`approved = False`).

---

## 1. Book Isolation (Currency & Market Separation)

- **India Book (NSE/BSE):** Denominated in **INR (`₹`)**. Daytime runs (up to 16:00 IST).
- **U.S. Book (NYSE/NASDAQ):** Denominated in **USD (`$`)**. Evening/night runs (after 16:00 IST).
- INR and USD exposures, NLV, margin, and Greeks are **never summed together**.

---

## 2. Per-Trade Hard Limits (Pre-Trade Gate)

1. **Defined-Risk Mandate:**
   - Blocked by default: `NAKED_CALL`, `NAKED_PUT`, `SHORT_STRANGLE`, `RATIO_PUT_SPREAD` (requires explicit `allow_undefined_risk=True` policy override).
   - `JADE_LIZARD` requires `net_credit >= call_spread_width` (zero upside risk) to pass as defined upside risk.
2. **Maximum Loss Per Trade:**
   - Normal vol (`VIX <= 20`): `<= 2.0%` of NLV (`<= 1.5%` for single-stock options; `<= 1.0%` for cash equity swing risk-to-stop).
   - Elevated vol (`20 < VIX <= 25`): `<= 1.5%` of NLV.
   - Stress vol (`VIX > 25`): `<= 1.0%` of NLV.
   - **Never force `suggested_lots >= 1`.** If 1 lot exceeds max allowed loss, return `suggested_lots = 0` and reject entry.
3. **Fractional Kelly Sizing Cap:**
   - Quarter-Kelly (`0.25 × full_kelly`), hard-capped at `2.0%` of NLV per trade.
   - Uses real reward-to-risk ratio `b` (supports `< 0.50` for credit spreads).
   - When expected value `<= 0` (no positive edge), Kelly allocation **must** be `0.0%` (`0` lots).
4. **DTE Windows & Gamma Gates:**
   - Short-premium spreads / IC / IB: `30–60 DTE` entry (`NIFTY_MEAN_REVERSION`: `30–45 DTE`).
   - Hard block new short-gamma entries with **`DTE < 21`** (unless explicitly overridden by a dedicated tactical sleeve).
   - Mandatory lifecycle review at `<= 21 DTE`; mandatory close/roll at `<= 14 DTE` (`<= 7 DTE` for physically settled Indian stock F&O to avoid tender/delivery margin).
   - Cash equity swings, `LEAPS`, `LONG_CALL`, `LONG_PUT`, and futures overlays are **exempt** from the 21 DTE option-gamma exit gate.
5. **Liquidity, Pricing & Event Gates:**
   - Bid/ask spread target `<= 5%` of mid (index options) / `<= 10%` of mid (single stocks); reject missing/zero/negative prices or unparseable expirations.
   - Credit spreads require positive theoretical/live net credit net of estimated costs.
   - Earnings blackout: `14 calendar days` before / `2 trading days` after earnings (hard block once live earnings calendar is wired; keyword check on real headlines only — **never** fabricated fallback headlines).
6. **Exit Rule Integrity:**
   - Evaluate exits against the **entry position snapshot** (leg actions, rights, strikes, expiration, credit/debit), not regenerated strikes.
   - Credit spread stop-loss: `unrealized_loss >= 1.0×` initial credit (strict 1:1) OR underlying breaches short strike.
   - Debit spread stop-loss: `unrealized_loss >= 50%` of net debit paid.
   - Take profit: `50%` max profit (`25%` Iron Butterfly).

---

## 3. Portfolio-Level Hard Limits (Per Market/Currency Book)

| Limit | Normal (`VIX <= 20`) | Elevated (`20 < VIX <= 25`) | Stress (`VIX > 25`) |
| :--- | :---: | :---: | :---: |
| **Max Margin Utilization** (% NLV) | `<= 45%` | `<= 35%` | `<= 25%` |
| **Min Unencumbered Cash Reserve** (% NLV) | `>= 25%` (India: `>= 50%` margin cash/cash-eq) | `>= 35%` | `>= 50%` |
| **Max Open Positions** | `<= 8` | `<= 5` | `<= 3` |
| **Max Single-Underlying Risk** (% NLV) | `<= 3.0%` | `<= 2.0%` | `<= 1.0%` |
| **Max Single-Sector Risk** (% NLV) | `<= 6.0%` max loss | `<= 4.0%` | `<= 2.0%` |
| **Aggregate Beta-Weighted Delta** (per 1% move) | `|Δ$| <= 0.30%` NLV | `<= 0.20%` | `<= 0.10%` |
| **Aggregate Net Gamma** (per 1%² move) | `|Γ$| <= 0.25%` NLV | `<= 0.15%` | `<= 0.08%` |
| **Aggregate Net Vega** (per +1 vol pt) | `>= -0.25%` NLV | `>= -0.15%` | `>= -0.08%` |
| **Joint 1-Day 95% VaR** | `<= 2.0%` NLV | `<= 1.5%` | `<= 1.0%` |
| **Joint 1-Day 99% CVaR** | `<= 4.0%` NLV | `<= 3.0%` | `<= 2.0%` |

---

## 4. Drawdown Circuit Breakers & Kill Switches

| Trigger | Threshold | Automated Advisory Action |
| :--- | :---: | :--- |
| **Daily Loss Limit** | `-2.0%` NLV | Freeze all new entry recommendations for session; emit priority alert |
| **Weekly Loss Limit** | `-4.0%` NLV | Cut max per-trade risk by 50%; block new short-gamma entries |
| **Monthly / Peak-to-Trough Drawdown** | `-8.0%` NLV | Pause all new entry recommendations; require manual review |
| **Hard Kill Switch** | `-12.0%` NLV from `peak_nlv` | Alert to flatten/hedge short-gamma immediately; block all entries until manual reset |

---

## 5. Alert Delivery Safety

- Risk, stop-loss, gamma-gate, and circuit-breaker alerts **bypass** conviction score filters (`>= 7.0` / `>= 8.0`) and take priority over entry signals.
- Queued alert files are **never deleted** before delivery succeeds; failed sends remain queued for retry.
