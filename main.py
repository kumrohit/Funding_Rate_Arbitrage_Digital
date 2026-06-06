"""
Funding Rate Arbitrage Bot — Entry Point

Usage:
    # Dry run (default, safe — no real orders):
    python main.py

    # Live trading (set DRY_RUN=false in .env):
    DRY_RUN=false python main.py

    # Run scanner only:
    python main.py --mode scan

    # Run backtest:
    python main.py --mode backtest --days 90 --capital 1000000

Environment variables (copy .env.example → .env and fill in):
    DELTA_API_KEY, DELTA_API_SECRET   — from india.delta.exchange → Settings → API
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID — optional, for push alerts
    DRY_RUN=true                       — set false only when ready to go live
"""

import argparse
import json
import os
import sys

from dotenv import load_dotenv

load_dotenv()


def _require_env(key: str) -> str:
    val = os.getenv(key, "").strip()
    if not val:
        print(f"ERROR: {key} not set in .env — cannot proceed")
        sys.exit(1)
    return val


def run_strategy() -> None:
    from src.delta_client import DeltaClient
    from src.risk_manager import RiskManager
    from src.notifier import Notifier
    from src.strategy import FundingRateArbStrategy, StrategyConfig

    api_key = _require_env("DELTA_API_KEY")
    api_secret = _require_env("DELTA_API_SECRET")
    dry_run = os.getenv("DRY_RUN", "true").lower() != "false"

    client = DeltaClient(api_key=api_key, api_secret=api_secret, dry_run=dry_run)
    risk = RiskManager(
        max_leverage=float(os.getenv("MAX_LEVERAGE", "2.0")),
        min_capital_inr=float(os.getenv("MIN_CAPITAL_INR", "100000")),
    )
    notifier = Notifier(
        telegram_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
    )
    config = StrategyConfig(
        symbol=os.getenv("SYMBOL", "BTCUSD"),
        entry_funding_rate=float(os.getenv("ENTRY_FUNDING_RATE", "0.0003")),
        exit_funding_rate=float(os.getenv("EXIT_FUNDING_RATE", "0.0002")),
        poll_interval_seconds=int(os.getenv("POLL_INTERVAL", "60")),
    )

    strategy = FundingRateArbStrategy(
        config=config,
        delta_client=client,
        risk_manager=risk,
        notifier=notifier,
    )
    strategy.run()


def run_scanner() -> None:
    from src.scanner import run_scanner as _scan
    _scan(
        api_key=_require_env("DELTA_API_KEY"),
        api_secret=_require_env("DELTA_API_SECRET"),
        interval_seconds=int(os.getenv("SCAN_INTERVAL", "300")),
        dry_run=True,
    )


def run_backtest(days: int, capital: float, symbol: str) -> None:
    from src.delta_client import DeltaClient
    from src.backtest import run_backtest as _bt, BacktestConfig

    client = DeltaClient(
        api_key=os.getenv("DELTA_API_KEY", ""),
        api_secret=os.getenv("DELTA_API_SECRET", ""),
        dry_run=True,
    )
    cfg = BacktestConfig(symbol=symbol, capital_inr=capital, days=days)
    result = _bt(client, cfg)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Funding Rate Arb Bot")
    parser.add_argument("--mode", choices=["strategy", "scan", "backtest"],
                        default="strategy",
                        help="strategy=live trading | scan=monitor only | backtest=historical")
    parser.add_argument("--days", type=int, default=90, help="Backtest period in days")
    parser.add_argument("--capital", type=float, default=1_000_000, help="Capital in INR")
    parser.add_argument("--symbol", default="BTCUSD", help="Perp symbol")
    args = parser.parse_args()

    if args.mode == "strategy":
        run_strategy()
    elif args.mode == "scan":
        run_scanner()
    elif args.mode == "backtest":
        run_backtest(args.days, args.capital, args.symbol)
