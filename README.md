# Funding Rate Arbitrage Bot — Delta Exchange India

A delta-neutral carry strategy that collects funding payments from perpetual futures on **Delta Exchange India** while hedging with a spot position on CoinDCX.

---

## Strategy Overview

When crypto perpetual futures trade at a premium to spot, longs pay shorts a **funding rate** every 8 hours. By holding:

- **Long spot BTC/ETH** on CoinDCX
- **Short perp BTC/ETH** of equal notional on Delta Exchange India

…the two price exposures cancel out (delta-neutral), leaving only the funding carry as profit.

```
Net P&L = Funding earned − Entry/exit fees − TDS (spot leg) − Tax
```

### Why Delta Exchange India?

| Feature | Detail |
|---|---|
| Regulatory | FIU-IND registered VASP |
| Tax treatment | F&O gains taxed at income slab rate, **not** 30% VDA flat tax |
| TDS on perp trades | **None** (only spot leg attracts 1% TDS, once on entry) |
| F&O loss offset | Yes — perp losses can offset other F&O income |
| INR settlement | All perp contracts margined and settled in INR |
| Funding windows | 5:30 AM / 1:30 PM / 9:30 PM IST (3× daily, since Sep 2025) |

---

## Architecture

```
main.py
├── src/strategy.py      ← Main loop: entry, monitoring, exit
├── src/delta_client.py  ← Delta Exchange India REST API wrapper
├── src/risk_manager.py  ← Pre-trade checks, P&L tracking, margin alerts
├── src/scanner.py       ← Standalone funding rate monitor (no trading)
├── src/backtest.py      ← Historical simulation using 8h OHLC candles
└── src/notifier.py      ← Telegram + console alerts
```

**Capital allocation (default, ₹10L example):**

| Bucket | Fraction | Purpose |
|---|---|---|
| Spot hedge (CoinDCX) | 50% | Buy BTC/ETH to hedge perp short |
| Perp margin (Delta) | 25% | 2× leverage → matches 50% spot notional |
| Liquidation buffer | 25% | Cash buffer on Delta to absorb BTC moves |

---

## Quickstart

### 1. Clone & install

```bash
git clone https://github.com/YOUR_USERNAME/funding-rate-arb.git
cd funding-rate-arb
pip install -r requirements.txt
```

### 2. Configure

```bash
cp .env.example .env
# Edit .env — add your Delta API key, set DRY_RUN=true
```

Get API keys from: `india.delta.exchange → Settings → API Keys`
Permissions needed: **Read + Trade** (do NOT grant Withdraw).

### 3. Run tests

```bash
pytest tests/ -v
```

### 4. Run scanner (read-only, safe)

```bash
python main.py --mode scan
```

Logs funding rates for BTC and ETH every 5 minutes. No orders placed.

### 5. Run backtest

```bash
python main.py --mode backtest --days 90 --capital 1000000
```

Fetches historical 8h candles from Delta API and simulates strategy P&L.

### 6. Run strategy (dry run first)

```bash
# Dry run — logs signals, places NO real orders
python main.py --mode strategy

# Live — only when ready, after thorough testing
DRY_RUN=false python main.py --mode strategy
```

---

## Configuration Reference

| Variable | Default | Description |
|---|---|---|
| `DELTA_API_KEY` | — | Delta India API key |
| `DELTA_API_SECRET` | — | Delta India API secret |
| `SYMBOL` | `BTCUSD` | Perpetual contract symbol |
| `ENTRY_FUNDING_RATE` | `0.0003` | Min 8h rate to open (0.03%/8h ≈ 9.8% ann.) |
| `EXIT_FUNDING_RATE` | `0.0002` | 7d rolling avg below this → exit |
| `MAX_LEVERAGE` | `2.0` | Perp leverage (keep ≤ 3×) |
| `DRY_RUN` | `true` | Set `false` for live trading |
| `TELEGRAM_BOT_TOKEN` | — | Optional Telegram alerts |
| `TELEGRAM_CHAT_ID` | — | Optional Telegram chat ID |

---

## Risk Factors

| Risk | Mitigation |
|---|---|
| **Funding flip** | Monitor 7d rolling avg; exit trigger at 3 consecutive windows below threshold |
| **Liquidation** | 25% cash buffer; margin alert at 50% utilisation; max 2× leverage |
| **Execution lag** | Pre-fund both exchanges; automate via API; limit orders near mid |
| **Exchange risk** | Split spot hedge across CoinDCX + ZebPay for large capital |
| **Tax** | Keep transaction log; file perp F&O as business income; consult a crypto CA |

---

## India-Specific Notes

- **Spot leg (CoinDCX):** 1% TDS deducted on entry. Factor into break-even analysis.
- **Perp leg (Delta India):** No TDS. Profits taxed at your income slab rate (not 30%).
- **Cross-border:** This strategy uses only FIU-IND registered exchanges. No FEMA exposure.
- **Break-even:** With 1% TDS + 0.2% fees, you need the position to run ≥ 30 windows (~10 days) at 0.03%/8h to net positive.

---

## Funding Rate Formula (Delta Exchange India)

```
Premium = (Mark Price − Index Price) / Index Price
Funding Rate = Avg_Premium + clamp(Interest Rate − Avg_Premium, −0.05%, +0.05%)
Interest Rate = 0.01% / 8h (fixed)
```

Premium is TWAP-averaged over each 8-hour window. Funding cap: ±1% per window.

---

## Disclaimer

This software is for **educational and research purposes**. Crypto derivatives trading involves substantial risk of loss. This is not financial advice. Always consult a SEBI-registered investment adviser and a qualified CA before deploying real capital.

The authors are not responsible for any financial losses incurred using this software.
