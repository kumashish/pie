# 🇮🇳 Indian Markets (NSE / BSE) Quantitative Multi-Strategy Interleaved Leaderboard

**Last Automated Run**: Dec 18, 09:27 IST

> **Global Interleaved Ranking**: Evaluated and ordered strictly by quantitative fit score on a **0–10.0 scale** (Minimum Quality Threshold: **Score ≥ 7.0** for individual stocks; Benchmark Indices always tracked).

---

## 🌐 Part 1: Macro Benchmark Indices (Always Tracked & Evaluated)

| Symbol | Price | Away from 52W High | Market Regime | Score / 10 | Strategy | Structure / Leg Shorthand | Grade |
| :--- | :--- | :---: | :--- | :---: | :--- | :--- | :---: |
| **NIFTY_FIN_SERVICE.NS** | ₹28,498.15 | `-2.3%` (₹29,168.8) | Strong Bull | **7.3** | Credit Spread | `S1x-Jan-27200PE / B1x-Jan-26800PE` | B (Good) |
| **^BSESN** | ₹83,586.55 | `-2.7%` (₹85,883.5) | Strong Bull | **7.3** | Credit Spread | `S1x-Feb-78600PE / B1x-Feb-77500PE` | B (Good) |
| **^NSEI** | ₹25,567.65 | `-3.0%` (₹26,373.2) | Strong Bull | **6.8** | Credit Spread | `S1x-Jan-24800PE / B1x-Jan-24500PE` | B (Good) |
| **^NSEBANK** | ₹63,352.75 | `-2.8%` (₹65,193.4) | Strong Bull | **4.9** | Credit Spread | `S1x-Jan-60400PE / B1x-Jan-59400PE` | C (Moderate) |
| **^NSEMDCP50** | ₹17,944.35 | `-3.0%` (₹18,501.0) | Bull | **4.8** | Broken Wing Butterfly | `B1x-Jan-17000PE / S2x-Jan-17400PE / B1x-Jan-17600PE` | C (Moderate) |

---

## 🛡️ Part 1B: NIFTY Income Portfolio Playbook v1.4 — Mean-Reversion Signal Status

| Index | Price | Away from 52W High | 200 SMA Trend Guardrail | Lower BB (20,2σ) | RSI(2) | Signal Status | Diagnosis & Guidance | Proposed Trade (Leg Shorthand) |
| :--- | :--- | :---: | :--- | :--- | :---: | :---: | :--- | :--- |
| **^NSEI** | ₹25,567.65 | `-3.0%` (₹26,373.2) | ✅ Above (₹23,983.0) | ⚪ Inside (₹25,422.9) | `4.5` | 🟡 **WATCHLIST** | Dip Watchlist: Index is pulling back within primary uptrend (RSI(2)=4.549753576721059, %B=0.1996). Close remains abov... | `S1x-Jan-24900PE / B1x-Jan-24600PE` |
| **^NSEBANK** | ₹63,352.75 | `-2.8%` (₹65,193.4) | ✅ Above (₹57,005.0) | ⚪ Inside (₹62,715.1) | `27.7` | ⚪ **NEUTRAL** | Neutral Trend Context: Index price (63,352.75) is above 200-day SMA (57,004.96). No extreme mean-reversion oversold c... | `S1x-Jan-61000PE / B1x-Jan-60000PE` |
| **NIFTY_FIN_SERVICE.NS** | ₹28,498.15 | `-2.3%` (₹29,168.8) | ✅ Above (₹25,943.1) | ⚪ Inside (₹28,219.9) | `11.4` | 🟡 **WATCHLIST** | Dip Watchlist: Index is pulling back within primary uptrend (RSI(2)=11.36358853443025, %B=0.2991). Close remains abov... | `S1x-Jan-27500PE / B1x-Jan-27100PE` |

---

## 📈 Part 2: Cash Market (Equity Swing Calls with Entry, Targets & Stop Loss)

| Rank | Symbol | Price | Regime | Score / 10 | Action | Entry | Stop Loss | Target 1 | Target 2 | R:R | Position Status |
| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **#1** | **HDFCBANK.NS** | ₹870.80 | Strong Bull | **8.5** | 🟢 Buy | ₹708.30 | ₹836.54 | ₹1,001.42 | ₹1,088.50 | 6.4x | 🟢 Ongoing (+22.9%) |
| **#2** | **ICICIBANK.NS** | ₹1,646.90 | Strong Bull | **8.5** | 🟢 Buy | ₹1,346.90 | ₹1,582.92 | ₹1,893.93 | ₹2,058.62 | 6.4x | 🟢 Ongoing (+22.3%) |
| **#3** | **KOTAKBANK.NS** | ₹519.30 | Strong Bull | **8.5** | 🟢 Buy | ₹443.55 | ₹497.36 | ₹597.19 | ₹649.12 | 5.9x | 🟢 Ongoing (+17.1%) |
| **#4** | **NIFTY_FIN_SERVICE.NS** | ₹28,498.15 | Strong Bull | **8.2** | 🟢 Buy | ₹24,953.95 | ₹27,659.96 | ₹32,772.87 | ₹35,622.69 | 8.5x | 🟢 Ongoing (+14.2%) |
| **#5** | **^BSESN** | ₹83,586.55 | Strong Bull | **8.2** | 🟢 Buy | ₹72,356.42 | ₹81,475.01 | ₹96,124.53 | ₹104,483.19 | 9.9x | 🟢 Ongoing (+15.5%) |
| **#6** | **^NSEI** | ₹25,567.65 | Strong Bull | **8.0** | 🟢 Buy | ₹22,508.20 | ₹24,963.88 | ₹29,402.80 | ₹31,959.56 | 10.6x | 🟢 Ongoing (+13.6%) |
| **#7** | **^NSEBANK** | ₹63,352.75 | Strong Bull | **8.0** | 🟢 Buy | ₹55,072.15 | ₹61,452.20 | ₹72,855.66 | ₹79,190.94 | 8.3x | 🟢 Ongoing (+15.0%) |
| **#8** | **^NSEMDCP50** | ₹17,944.35 | Bull | **7.8** | 🟢 Buy | ₹16,870.95 | ₹17,525.08 | ₹20,636.00 | ₹22,430.44 | 10.7x | 🟢 Ongoing (+6.4%) |
| **#9** | **LT.NS** | ₹4,286.90 | Bull | **7.8** | 🟢 Buy | ₹3,697.70 | ₹4,145.74 | ₹4,929.93 | ₹5,358.62 | 7.6x | 🟢 Ongoing (+15.9%) |
| **#10** | **AXISBANK.NS** | ₹1,421.90 | Bull | **7.5** | 🟢 Buy | ₹1,250.20 | ₹1,360.75 | ₹1,635.18 | ₹1,777.38 | 5.8x | 🟢 Ongoing (+13.7%) |
| **#11** | **M&M.NS** | ₹3,453.40 | Bull | **7.5** | 🟢 Buy | ₹2,842.20 | ₹3,293.87 | ₹3,971.41 | ₹4,316.75 | 5.4x | 🟢 Ongoing (+21.5%) |
| **#12** | **CIPLA.NS** | ₹1,519.90 | Bull | **7.5** | 🟢 Buy | ₹1,310.80 | ₹1,464.04 | ₹1,747.88 | ₹1,899.88 | 6.8x | 🟢 Ongoing (+16.0%) |
| **#13** | **APOLLOHOSP.NS** | ₹9,534.50 | Bull | **7.5** | 🟢 Buy | ₹8,052.00 | ₹9,186.49 | ₹10,964.67 | ₹11,918.12 | 6.8x | 🟢 Ongoing (+18.4%) |
| **#14** | **DIVISLAB.NS** | ₹12,685.00 | Bull | **7.5** | 🟢 Buy | ₹9,343.50 | ₹12,084.27 | ₹14,587.75 | ₹15,856.25 | 5.3x | 🟢 Ongoing (+35.8%) |
| **#15** | **TECHM.NS** | ₹942.10 | Bull | **7.5** | 🟢 Buy | ₹1,458.10 | ₹895.03 | ₹1,083.41 | ₹1,177.62 | 5.0x | 🟢 Ongoing (-35.4%) |
| **#16** | **BAJFINANCE.NS** | ₹1,076.50 | Bull | **7.2** | 🟢 Buy | ₹962.60 | ₹1,046.77 | ₹1,237.97 | ₹1,345.62 | 9.1x | 🟢 Ongoing (+11.8%) |
| **#17** | **SUNPHARMA.NS** | ₹2,074.80 | Bull | **7.2** | 🟢 Buy | ₹1,761.40 | ₹1,990.09 | ₹2,386.02 | ₹2,593.50 | 6.1x | 🟢 Ongoing (+17.8%) |
| **#18** | **EICHERMOT.NS** | ₹8,368.50 | Bull | **7.2** | 🟢 Buy | ₹7,164.00 | ₹8,019.15 | ₹9,623.77 | ₹10,460.62 | 6.0x | 🟢 Ongoing (+16.8%) |
| **#19** | **BEL.NS** | ₹420.30 | Bull | **7.2** | 🟢 Buy | ₹374.00 | ₹403.68 | ₹483.34 | ₹525.38 | 6.3x | 🟢 Ongoing (+12.4%) |

---

## ⚡ Part 3: Derivatives Market (Options Spreads, Condors & Futures Leaderboard)

| Rank | Symbol | Price | Market Regime | Score / 10 | Strategy | Structure / Leg Shorthand | Grade |
| :---: | :--- | :--- | :--- | :---: | :--- | :--- | :---: |
| **#1** | **JSWSTEEL.NS** | ₹1,314.00 | Neutral | **10.0** | Broken Wing Butterfly | `B1x-Jan-1150PE / S2x-Jan-1250PE / B1x-Jan-1300PE` | A (Optimal) |
| **#2** | **SBILIFE.NS** | ₹1,802.40 | Neutral | **10.0** | Iron Condor | `B1x-Jan-1650PE / S1x-Jan-1700PE / S1x-Jan-1900CE / B1x-Jan-1950CE` | A (Optimal) |
| **#3** | **SBILIFE.NS** | ₹1,802.40 | Neutral | **10.0** | Broken Wing Butterfly | `B1x-Jan-1650PE / S2x-Jan-1750PE / B1x-Jan-1800PE` | A (Optimal) |
| **#4** | **ADANIPORTS.NS** | ₹1,839.50 | Bull | **10.0** | Broken Wing Butterfly | `B1x-Jan-1700PE / S2x-Jan-1800PE / B1x-Jan-1850PE` | A (Optimal) |
| **#5** | **GRASIM.NS** | ₹3,095.10 | Neutral | **10.0** | Broken Wing Butterfly | `B1x-Jan-2900PE / S2x-Jan-3000PE / B1x-Jan-3050PE` | A (Optimal) |
| **#6** | **TRENT.NS** | ₹3,221.50 | Neutral | **10.0** | Broken Wing Butterfly | `B1x-Jan-2900PE / S2x-Jan-3100PE / B1x-Jan-3200PE` | A (Optimal) |
| **#7** | **DRREDDY.NS** | ₹1,377.50 | Neutral | **9.9** | Broken Wing Butterfly | `B1x-Jan-1100PE / S2x-Jan-1300PE / B1x-Jan-1400PE` | A (Optimal) |
| **#8** | **TITAN.NS** | ₹4,680.10 | Bull | **9.8** | Broken Wing Butterfly | `B1x-Jan-4350PE / S2x-Jan-4550PE / B1x-Jan-4650PE` | A (Optimal) |
| **#9** | **GRASIM.NS** | ₹3,095.10 | Neutral | **9.8** | Iron Condor | `B1x-Jan-2900PE / S1x-Jan-2950PE / S1x-Jan-3250CE / B1x-Jan-3300CE` | A (Optimal) |
| **#10** | **HDFCLIFE.NS** | ₹597.95 | Neutral | **9.7** | Broken Wing Butterfly | `B1x-Jan-550PE / S2x-Jan-580PE / B1x-Jan-595PE` | A (Optimal) |
| **#11** | **JSWSTEEL.NS** | ₹1,314.00 | Neutral | **9.6** | Iron Condor | `B1x-Jan-1200PE / S1x-Jan-1250PE / S1x-Jan-1350CE / B1x-Jan-1400CE` | A (Optimal) |
| **#12** | **TRENT.NS** | ₹3,221.50 | Neutral | **9.5** | Iron Condor | `B1x-Jan-2950PE / S1x-Jan-3050PE / S1x-Jan-3350CE / B1x-Jan-3450CE` | A (Optimal) |
| **#13** | **ITC.NS** | ₹300.75 | Bull | **9.3** | Broken Wing Butterfly | `B1x-Jan-280PE / S2x-Jan-290PE / B1x-Jan-295PE` | A (Optimal) |
| **#14** | **TCS.NS** | ₹2,494.40 | Bull | **9.1** | Broken Wing Butterfly | `B1x-Jan-2300PE / S2x-Jan-2400PE / B1x-Jan-2450PE` | A (Optimal) |
| **#15** | **ADANIPORTS.NS** | ₹1,839.50 | Bull | **8.8** | Iron Condor | `B1x-Jan-1700PE / S1x-Jan-1750PE / S1x-Jan-1950CE / B1x-Jan-2000CE` | A (Optimal) |
| **#16** | **DRREDDY.NS** | ₹1,377.50 | Neutral | **8.8** | Iron Condor | `B1x-Jan-1200PE / S1x-Jan-1300PE / S1x-Jan-1500CE / B1x-Jan-1600CE` | A (Optimal) |
| **#17** | **HDFCLIFE.NS** | ₹597.95 | Neutral | **8.8** | Iron Condor | `B1x-Jan-555PE / S1x-Jan-570PE / S1x-Jan-630CE / B1x-Jan-645CE` | A (Optimal) |
| **#18** | **RELIANCE.NS** | ₹1,241.40 | Bear | **8.8** | Broken Wing Butterfly | `B1x-Jan-1100PE / S2x-Jan-1200PE / B1x-Jan-1250PE` | A (Optimal) |
| **#19** | **TITAN.NS** | ₹4,680.10 | Bull | **8.7** | Iron Condor | `B1x-Jan-4400PE / S1x-Jan-4500PE / S1x-Jan-4900CE / B1x-Jan-5000CE` | A (Optimal) |
| **#20** | **POWERGRID.NS** | ₹266.45 | Bear | **8.7** | Broken Wing Butterfly | `B1x-Jan-250PE / S2x-Jan-260PE / B1x-Jan-265PE` | A (Optimal) |
| **#21** | **ITC.NS** | ₹300.75 | Bull | **8.3** | Iron Condor | `B1x-Jan-280PE / S1x-Jan-285PE / S1x-Jan-315CE / B1x-Jan-320CE` | A (Optimal) |
| **#22** | **HCLTECH.NS** | ₹1,422.00 | Bull | **8.3** | Broken Wing Butterfly | `B1x-Jan-1300PE / S2x-Jan-1400PE / B1x-Jan-1450PE` | A (Optimal) |
| **#23** | **SBIN.NS** | ₹1,077.60 | Bull | **8.1** | Broken Wing Butterfly | `B1x-Jan-950PE / S2x-Jan-1050PE / B1x-Jan-1100PE` | A (Optimal) |
| **#24** | **INFY.NS** | ₹1,100.00 | Bear | **7.9** | Broken Wing Butterfly | `B1x-Jan-950PE / S2x-Jan-1050PE / B1x-Jan-1100PE` | B (Good) |
| **#25** | **POWERGRID.NS** | ₹266.45 | Bear | **7.8** | Iron Condor | `B1x-Jan-245PE / S1x-Jan-250PE / S1x-Jan-280CE / B1x-Jan-285CE` | B (Good) |
| **#26** | **TCS.NS** | ₹2,494.40 | Bull | **7.8** | Iron Condor | `B1x-Jan-2350PE / S1x-Jan-2400PE / S1x-Jan-2600CE / B1x-Jan-2650CE` | B (Good) |
| **#27** | **WIPRO.NS** | ₹187.16 | Bear | **7.7** | Broken Wing Butterfly | `B1x-Jan-170PE / S2x-Jan-180PE / B1x-Jan-185PE` | B (Good) |
| **#28** | **RELIANCE.NS** | ₹1,241.40 | Bear | **7.6** | Iron Condor | `B1x-Jan-1150PE / S1x-Jan-1200PE / S1x-Jan-1300CE / B1x-Jan-1350CE` | B (Good) |
| **#29** | **BEL.NS** | ₹420.30 | Bull | **7.6** | Broken Wing Butterfly | `B1x-Jan-385PE / S2x-Jan-405PE / B1x-Jan-415PE` | B (Good) |
| **#30** | **BHARTIARTL.NS** | ₹2,028.10 | Neutral | **7.4** | Broken Wing Butterfly | `B1x-Jan-1850PE / S2x-Jan-1950PE / B1x-Jan-2000PE` | B (Good) |

---

### 🛡️ Execution & Exit Guardrails
- **Cash Swing Exit Rules**: Medium-Term Position (2–6 Months). Target 1 (+15%) triggers partial profit taking & trailing stop loss at EMA20. Target 2 (+25% to 30%) exits full position. Let run as long as trend structure remains intact.
- **Target DTE Window (Derivatives)**: 30–60 DTE Target Expiration Cycle.
- **Take Profit (Derivatives)**: 50% max profit target for Spreads, Ratio Puts & Futures; 25% for Iron Flies & Jade Lizards.
- **21 DTE Review Gate**: Review trade at 21 DTE; close/roll if delta expands past 0.30.
- **14 DTE Mandatory Exit**: Hard exit at 14 DTE to eliminate gamma pin risk.
- **1:1 Stop Loss**: Close position if net loss equals 100% of initial credit collected.
