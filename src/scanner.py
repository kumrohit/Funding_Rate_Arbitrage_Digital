"""
Funding Rate Scanner

Standalone script to monitor funding rates across BTC/ETH perpetuals
on Delta Exchange India and log opportunities.

Run:  python -m src.scanner
"""

import time
import json
import csv
from datetime import datetime, timezone
from pathlib import Path

from .delta_client import DeltaClient
from .logger import get_logger

logger = get_logger(__name__)

DATA_DIR = Path(__file__).parent.parent / "data"
DATA_DIR.mkdir(exist_ok=True)

SYMBOLS = ["BTCUSD", "ETHUSD"]

# Annualised rate thresholds
ENTRY_ANN_PCT = 9.8    # 0.03%/8h × 3 × 365
CAUTION_ANN_PCT = 5.0  # worth watching
EXIT_ANN_PCT = 7.3     # 0.02%/8h × 3 × 365


def annualise(rate_8h: float) -> float:
    return rate_8h * 3 * 365 * 100


def scan_once(client: DeltaClient) -> list[dict]:
    results = []
    for symbol in SYMBOLS:
        try:
            ticker = client.get_ticker(symbol)
            rate = float(ticker.get("funding_rate", 0))
            mark = float(ticker.get("mark_price", 0))
            index = float(ticker.get("spot_price", 0))
            premium_pct = (mark - index) / index * 100 if index else 0
            ann = annualise(rate)

            if ann >= ENTRY_ANN_PCT:
                signal = "🟢 ENTRY"
            elif ann >= CAUTION_ANN_PCT:
                signal = "🟡 WATCH"
            else:
                signal = "⚪ SKIP"

            row = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "symbol": symbol,
                "funding_rate_8h_pct": round(rate * 100, 5),
                "annualised_pct": round(ann, 2),
                "mark_price": round(mark, 2),
                "index_price": round(index, 2),
                "premium_pct": round(premium_pct, 4),
                "signal": signal,
            }
            results.append(row)
            logger.info("%-8s | %s | rate=%.4f%%/8h | ann=%.1f%% | premium=%.4f%%",
                        symbol, signal, rate * 100, ann, premium_pct)

        except Exception as exc:
            logger.error("Failed to fetch ticker for %s: %s", symbol, exc)

    return results


def save_scan(results: list[dict]) -> None:
    if not results:
        return
    csv_path = DATA_DIR / "funding_scan.csv"
    write_header = not csv_path.exists()
    with open(csv_path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=results[0].keys())
        if write_header:
            w.writeheader()
        w.writerows(results)


def run_scanner(api_key: str, api_secret: str,
                interval_seconds: int = 300, dry_run: bool = True) -> None:
    """
    Continuously scan funding rates. Logs to console + CSV.
    interval_seconds: how often to poll (default 5 min)
    """
    client = DeltaClient(api_key=api_key, api_secret=api_secret, dry_run=dry_run)
    logger.info("Scanner started | symbols=%s | interval=%ds", SYMBOLS, interval_seconds)

    while True:
        try:
            results = scan_once(client)
            save_scan(results)
            time.sleep(interval_seconds)
        except KeyboardInterrupt:
            logger.info("Scanner stopped")
            break
        except Exception as exc:
            logger.exception("Scanner error: %s", exc)
            time.sleep(60)


if __name__ == "__main__":
    import os
    from dotenv import load_dotenv
    load_dotenv()
    run_scanner(
        api_key=os.getenv("DELTA_API_KEY", ""),
        api_secret=os.getenv("DELTA_API_SECRET", ""),
        interval_seconds=int(os.getenv("SCAN_INTERVAL", "300")),
        dry_run=os.getenv("DRY_RUN", "true").lower() == "true",
    )
