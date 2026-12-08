# Project Rules

- Do not spend extra effort writing or running unit tests unless explicitly requested by the user.
- Never fill missing or null market data, prices, or indicator values with 0. Either forward-fill previous valid values, drop null rows, or mark as invalid/None.
- Always display the locally rendered dashboard/tables in the response for user review BEFORE committing and pushing code to Git.
- **Market Scheduling Rules for Recommendations ("recos")**:
  - **Daytime (Up to 4:00 PM IST)**: Run and display recommendations **only for Indian markets (NSE/BSE)** unless explicitly requested otherwise.
  - **After 4:00 PM IST**: Run and display recommendations **only for U.S. markets (NYSE/NASDAQ)** unless explicitly requested otherwise.
  - Keep Indian and U.S. market recommendations strictly separate.
