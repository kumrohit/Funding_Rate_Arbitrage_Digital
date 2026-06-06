"""
Backtester for funding rate arbitrage strategy.

Fetches historical 8h OHLC candles from Delta Exchange India API,
simulates the entry/exit logic, and produces a P&L report.

Usage:
    python -m src.backtest --symbol BTCUSD --days 90 --capital 1000000

Key assumptions:
  - Spot hedge perfectly mirrors perp notional (delta-neutral)
  - Funding income = funding_rate × perp_notional at each 8h window
  - Entry cost: 0.1% taker fee × 2 legs + 1% TDS on spot leg (one-time)
  - Exit cost: 0.1% maker fee × 2 legs
  - Tax: income slab rate applied to perp (F&O) gains; 30% VDA on spot residual
"""

import argparse
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from .delta_client import DeltaClient
from .logger import get_logger

logger = get_logger(__name__)


@dataclass
class BacktestConfig:
    symbol: str = "BTCUSD"
    capital_inr: float = 1_000_000     # ₹10L
    entry_rate_threshold: float = 0.0003  # 0.03%/8h
    exit_rate_threshold: float = 0.0002   # 0.02%/8h
    exit_consecutive: int = 3
    spot_fraction: float = 0.50
    margin_fraction: float = 0.25
    leverage: float = 2.0
    taker_fee_pct: float = 0.001       # 0.1%
    maker_fee_pct: float = 0.001
    spot_tds_pct: float = 0.01         # 1% TDS on spot entry (one-time)
    tax_rate_fo: float = 0.30          # F&O taxed at slab (conservative: 30%)
    days: int = 90


@dataclass
class TradeRecord:
    entry_window: int
    entry_price: float
    entry_rate: float
    exit_window: Optional[int] = None
    exit_price: Optional[float] = None
    gross_funding_inr: float = 0.0
    entry_cost_inr: float = 0.0
    exit_cost_inr: float = 0.0
    tax_inr: float = 0.0

    @property
    def net_pnl_inr(self) -> float:
        return self.gross_funding_inr - self.entry_cost_inr - self.exit_cost_inr - self.tax_inr


def run_backtest(client: DeltaClient, cfg: BacktestConfig) -> dict:
    """
    Simulate strategy on historical funding rate data.
    Returns performance summary dict.
    """
    logger.info("Fetching %d days of 8h candles for %s...", cfg.days, cfg.symbol)

    candles = client.get_funding_rate_history(cfg.symbol, days=cfg.days)
    if not candles:
        logger.error("No historical data returned")
        return {}

    logger.info("Loaded %d candles", len(candles))

    spot_notional = cfg.capital_inr * cfg.spot_fraction
    perp_margin = cfg.capital_inr * cfg.margin_fraction
    perp_notional = perp_margin * cfg.leverage

    trades: list[TradeRecord] = []
    current_trade: Optional[TradeRecord] = None
    below_exit_count = 0
    cumulative_pnl = 0.0

    for i, candle in enumerate(candles):
        # Extract funding rate from candle (close = funding rate for 8h period)
        # Delta returns close as funding rate for that period
        try:
            rate = float(candle.get("close", candle.get("funding_rate", 0)))
            price = float(candle.get("mark_price", candle.get("close", 0)))
            if price == 0:
                price = float(candle.get("open", 1))
        except (TypeError, ValueError):
            continue

        if current_trade is None:
            # Check entry
            if rate >= cfg.entry_rate_threshold:
                size_btc = perp_notional / price
                entry_fee = (spot_notional + perp_notional) * cfg.taker_fee_pct
                spot_tds = spot_notional * cfg.spot_tds_pct

                current_trade = TradeRecord(
                    entry_window=i,
                    entry_price=price,
                    entry_rate=rate,
                    entry_cost_inr=entry_fee + spot_tds,
                )
                logger.debug("Entry | window=%d | rate=%.4f%% | price=₹%.0f",
                             i, rate * 100, price)
        else:
            # Accumulate funding income
            funding_income = perp_notional * rate
            current_trade.gross_funding_inr += funding_income

            # Check exit
            if rate < cfg.exit_rate_threshold:
                below_exit_count += 1
                if below_exit_count >= cfg.exit_consecutive:
                    exit_fee = (spot_notional + perp_notional) * cfg.maker_fee_pct
                    gross = current_trade.gross_funding_inr
                    tax = max(0, gross) * cfg.tax_rate_fo
                    current_trade.exit_window = i
                    current_trade.exit_price = price
                    current_trade.exit_cost_inr = exit_fee
                    current_trade.tax_inr = tax

                    cumulative_pnl += current_trade.net_pnl_inr
                    trades.append(current_trade)

                    logger.debug("Exit | window=%d | gross_funding=₹%.0f | net_pnl=₹%.0f",
                                 i, gross, current_trade.net_pnl_inr)
                    current_trade = None
                    below_exit_count = 0
            else:
                below_exit_count = 0

    # Close any open position at end of data
    if current_trade is not None:
        exit_fee = (spot_notional + perp_notional) * cfg.maker_fee_pct
        gross = current_trade.gross_funding_inr
        tax = max(0, gross) * cfg.tax_rate_fo
        current_trade.exit_window = len(candles) - 1
        current_trade.tax_inr = tax
        current_trade.exit_cost_inr = exit_fee
        cumulative_pnl += current_trade.net_pnl_inr
        trades.append(current_trade)

    if not trades:
        logger.info("No trades triggered over the backtest period")
        return {"trades": 0, "total_net_pnl_inr": 0, "return_pct": 0}

    gross_funding = sum(t.gross_funding_inr for t in trades)
    total_costs = sum(t.entry_cost_inr + t.exit_cost_inr for t in trades)
    total_tax = sum(t.tax_inr for t in trades)
    trade_durations = [
        (t.exit_window - t.entry_window) if t.exit_window else 0 for t in trades
    ]

    summary = {
        "symbol": cfg.symbol,
        "backtest_days": cfg.days,
        "capital_inr": cfg.capital_inr,
        "total_trades": len(trades),
        "gross_funding_inr": round(gross_funding, 2),
        "total_costs_inr": round(total_costs, 2),
        "total_tax_inr": round(total_tax, 2),
        "net_pnl_inr": round(cumulative_pnl, 2),
        "return_pct": round(cumulative_pnl / cfg.capital_inr * 100, 2),
        "avg_trade_duration_8h_windows": round(
            sum(trade_durations) / len(trade_durations), 1) if trade_durations else 0,
        "trades": [
            {
                "entry_window": t.entry_window,
                "exit_window": t.exit_window,
                "entry_rate_8h_pct": round(t.entry_rate * 100, 4),
                "gross_funding_inr": round(t.gross_funding_inr, 2),
                "net_pnl_inr": round(t.net_pnl_inr, 2),
            }
            for t in trades
        ],
    }

    logger.info("Backtest complete | trades=%d | net_pnl=₹%.0f | return=%.2f%%",
                len(trades), cumulative_pnl, summary["return_pct"])

    return summary


if __name__ == "__main__":
    import os
    from dotenv import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(description="Backtest funding rate arb")
    parser.add_argument("--symbol", default="BTCUSD")
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--capital", type=float, default=1_000_000)
    args = parser.parse_args()

    client = DeltaClient(
        api_key=os.getenv("DELTA_API_KEY", ""),
        api_secret=os.getenv("DELTA_API_SECRET", ""),
        dry_run=True,
    )
    cfg = BacktestConfig(
        symbol=args.symbol,
        capital_inr=args.capital,
        days=args.days,
    )
    result = run_backtest(client, cfg)
    print(json.dumps(result, indent=2))
