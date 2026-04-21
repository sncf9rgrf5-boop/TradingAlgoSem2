# PMCC Algo Trading Engine
### Poor Man's Covered Call (PMCC) — Alpaca Paper/Live Trading

> **Algo Trading Competition Entry**  
> A physics-grade, backtested options strategy engine implementing a **Diagonal Calendar Spread (Poor Man's Covered Call)** on SPY. Validated at **+525% return over 2 years** with dynamic IV, ATR-scaled slippage, and full commission modeling.

---

## Strategy Summary

The **PMCC (Poor Man's Covered Call)** is a defined-risk, low-friction options strategy:

1. **Buy** a deep ITM LEAPS Call (~90 DTE, 0.80 delta) on SPY — acts as synthetic stock
2. **Sell** an OTM Weekly Call (~7 DTE, 0.30 delta) against it every week — collects premium
3. **Repeat** weekly rolls, compounding the collected credit into capital growth

**Why it works:**
- The LEAPS position is never naked — max loss is strictly capped to premium paid
- Zero early-assignment risk (short call is always OTM)
- Takes profit at **75% of credit captured** — exits before theta decay reverses
- Stop-Loss at **2.5x premium** for tail-risk protection

---

## Project Structure

```
TradingAlgoV3/
├── pmcc_engine.py              # 🚀 Main execution engine (paper/live)
├── options_chain.py            # Real-time Alpaca options chain module
├── strategy_research/
│   ├── sim_diagonal_calendar.py # Physics-grade historical backtester
│   ├── black_scholes.py         # BS pricing (backtester dependency)
│   └── __init__.py
├── requirements.txt
└── README.md
```

---

## Setup

### 1. Clone the Repo
```bash
git clone <repo-url>
cd TradingAlgoV3
```

### 2. Create Virtual Environment
```bash
python3 -m venv .venv
source .venv/bin/activate        # Mac/Linux
.venv\Scripts\activate           # Windows
pip install -r requirements.txt
```

### 3. Configure API Keys
Create a `.env` file in the project root (never commit this):
```
ALPACA_API_KEY="your_paper_api_key_here"
ALPACA_SECRET_KEY="your_paper_secret_key_here"
```

> Get free paper trading keys at: https://alpaca.markets  
> Enable **Options Trading (Level 2)** in your Alpaca account settings.

---

## Running the Engine

### Run a paper trading scan (recommended first step)
```bash
python pmcc_engine.py --mode paper
```
The engine will:
- Connect to your Alpaca paper account
- Check current positions
- Automatically select the best LEAPS + weekly contracts by delta
- Submit limit orders with slippage tolerance

### Check current position status
```bash
python pmcc_engine.py --mode status
```

### Run the 2-Year Historical Backtest
```bash
python -m strategy_research.sim_diagonal_calendar
```
Expected output: **+525% return, 78% win rate, 33% max drawdown** over 2 years.

---

## Key Parameters (pmcc_engine.py)

| Parameter | Default | Description |
|-----------|---------|-------------|
| `LEAPS_DELTA` | `0.80` | Target delta for LEAPS purchase |
| `LEAPS_DTE_TARGET` | `90` | Buy LEAPS with ~90 DTE |
| `LEAPS_DTE_ROLL` | `21` | Roll LEAPS when ≤ 21 DTE remaining |
| `WEEKLY_DELTA` | `0.30` | Target delta for weekly short call |
| `CAPITAL_PCT` | `0.40` | Fraction of buying power in LEAPS |
| `WEEKLY_TP` | `0.75` | Close weekly when 75% of credit captured |
| `WEEKLY_SL_MULT` | `2.5` | Close weekly at 2.5x the original credit |

---

## Backtesting Results (Physics-Grade Simulation)

All results include **dynamic IV, ATR-scaled slippage, and commissions:**

| Metric | Value |
|--------|-------|
| Final Capital (from $100k) | **$625,870** |
| Total Return (2 Years) | **+525.87%** |
| Win Rate | **78.23%** |
| Max Drawdown | **33.06%** |
| Total Trades | **147** |

---

## Requirements
- Python 3.11+
- Alpaca paper trading account with options enabled
- `alpaca-py`, `pandas`, `numpy`, `scipy`, `matplotlib`, `tabulate`, `pytz`

---

## Important Disclaimer

> This algorithm is for **educational and competition purposes only.**  
> Past backtest performance does not guarantee future returns.  
> All live trading involves substantial risk of loss.
