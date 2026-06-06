"""
Funding Rate Arbitrage Strategy Engine
Delta Exchange India (Perp Short) + Spot Exchange (Spot Long)

Strategy: Buy spot BTC/ETH on CoinDCX, short equal notional perpetual on
Delta Exchange India. Collect funding payments while remaining delta-neutral.

Author: FX Arb Bot
Exchange: Delta Exchange India (FIU-IND registered)
Tax note: Perp gains taxed at income slab rate (not 30% VDA flat tax)
"""

import time
import logging
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Optional

from .delta_client import DeltaClient
from .risk_manager import RiskManager, Position
from .notifier import Notifier
from .logger import get_logger

logger = get_logger(__name__)


@dataclass
class StrategyConfig:
    # Symbols
    symbol: str = "BTCUSD"               # Delta perp symbol
    spot_symbol: str = "BTC"             # Spot exchange asset code

    # Capital allocation (as fraction of total capital)
    spot_fraction: float = 0.50          # 50% → spot hedge
    margin_fraction: float = 0.25        # 25% → perp margin (2× leverage)
    buffer_fraction: float = 0.25        # 25% → liquidation buffer

    # Entry / exit thresholds
    entry_funding_rate: float = 0.0003   # Enter when 8h rate ≥ 0.03% (≈9.8% ann.)
    exit_funding_rate: float = 0.0002    # Exit when 7-day rolling avg < 0.02%
    exit_consecutive_windows: int = 3    # Confirm exit after N windows below threshold

    # Risk
    max_leverage: float = 2.0
    liquidation_buffer_pct: float = 0.25  # keep 25% as margin buffer
    margin_alert_pct: float = 0.50        # alert at 50% of initial margin used

    # Operational
    poll_interval_seconds: int = 60       # funding rate polling frequency
    rebalance_drift_pct: float = 0.05    # rebalance if notional drifts >5%

    # Funding windows IST (hour, minute) — 5:30, 13:30, 21:30
    funding_windows_ist: list = field(default_factory=lambda: [
        (5, 30), (13, 30), (21, 30)
    ])


class FundingRateArbStrategy:
    """
    Delta-neutral funding rate arbitrage strategy.

    Lifecycle:
        scan() → check_entry() → open_position()
               → monitor_position() → check_exit() → close_position()
    """

    def __init__(self, config: StrategyConfig, delta_client: DeltaClient,
                 risk_manager: RiskManager, notifier: Notifier):
        self.cfg = config
        self.delta = delta_client
        self.risk = risk_manager
        self.notifier = notifier

        self.position: Optional[Position] = None
        self.funding_history: list[float] = []
        self._below_exit_count: int = 0
        self.running: bool = False

    # ------------------------------------------------------------------ #
    #  Main loop                                                           #
    # ------------------------------------------------------------------ #

    def run(self) -> None:
        """Main event loop. Runs until interrupted."""
        logger.info("Strategy started | symbol=%s | entry_threshold=%.4f%%/8h",
                    self.cfg.symbol, self.cfg.entry_funding_rate * 100)
        self.notifier.send(f"🚀 Funding arb bot started | {self.cfg.symbol}")
        self.running = True

        while self.running:
            try:
                self._tick()
            except KeyboardInterrupt:
                logger.info("Shutdown requested")
                self.running = False
            except Exception as exc:
                logger.exception("Unexpected error in main loop: %s", exc)
                self.notifier.send(f"⚠️ Error: {exc}")
                time.sleep(self.cfg.poll_interval_seconds)

        logger.info("Strategy stopped")

    def _tick(self) -> None:
        ticker = self.delta.get_ticker(self.cfg.symbol)
        funding_rate = float(ticker["funding_rate"])
        mark_price = float(ticker["mark_price"])
        index_price = float(ticker["spot_price"])
        premium = (mark_price - index_price) / index_price

        self.funding_history.append(funding_rate)
        if len(self.funding_history) > 1000:
            self.funding_history = self.funding_history[-1000:]

        logger.info(
            "Tick | funding=%.5f%% | mark=%.2f | index=%.2f | premium=%.4f%%",
            funding_rate * 100, mark_price, index_price, premium * 100
        )

        if self.position is None:
            self._check_entry(funding_rate, mark_price)
        else:
            self._monitor_position(funding_rate, mark_price)

        time.sleep(self.cfg.poll_interval_seconds)

    # ------------------------------------------------------------------ #
    #  Entry logic                                                         #
    # ------------------------------------------------------------------ #

    def _check_entry(self, funding_rate: float, mark_price: float) -> None:
        if funding_rate < self.cfg.entry_funding_rate:
            logger.debug("Entry condition not met | rate=%.5f%% < threshold=%.5f%%",
                         funding_rate * 100, self.cfg.entry_funding_rate * 100)
            return

        ann_rate = funding_rate * 3 * 365 * 100
        logger.info("Entry signal | funding=%.5f%% | annualised≈%.1f%%",
                    funding_rate * 100, ann_rate)

        balance = self.delta.get_wallet_balance()
        total_capital = float(balance["balance"])

        spot_notional = total_capital * self.cfg.spot_fraction
        perp_margin = total_capital * self.cfg.margin_fraction
        perp_notional = perp_margin * self.cfg.max_leverage

        size_btc = perp_notional / mark_price

        if not self.risk.pre_trade_check(spot_notional, perp_notional, mark_price):
            logger.warning("Pre-trade risk check failed — skipping entry")
            return

        logger.info(
            "Opening position | spot_notional=₹%.0f | perp_size=%.6f BTC | leverage=%.1f×",
            spot_notional, size_btc, self.cfg.max_leverage
        )

        # --- Execute perp short on Delta ---
        order = self.delta.place_order(
            product_symbol=self.cfg.symbol,
            size=size_btc,
            side="sell",
            order_type="limit",
            limit_price=mark_price * 0.9999,  # 1bp inside mid
        )

        self.position = Position(
            symbol=self.cfg.symbol,
            entry_time=datetime.now(timezone.utc),
            perp_size_btc=size_btc,
            perp_entry_price=mark_price,
            spot_notional_inr=spot_notional,
            entry_funding_rate=funding_rate,
            perp_order_id=order["id"],
        )

        self.risk.register_position(self.position)
        self.notifier.send(
            f"✅ Position opened\n"
            f"Symbol: {self.cfg.symbol}\n"
            f"Perp short: {size_btc:.6f} BTC @ ₹{mark_price:,.0f}\n"
            f"Funding rate: {funding_rate*100:.4f}%/8h (≈{ann_rate:.1f}% ann.)\n"
            f"Spot to hedge: ₹{spot_notional:,.0f} on CoinDCX"
        )
        logger.info("⚠️  ACTION REQUIRED: Buy %.6f BTC on CoinDCX now (spot hedge leg)",
                    size_btc)

    # ------------------------------------------------------------------ #
    #  Position monitoring                                                 #
    # ------------------------------------------------------------------ #

    def _monitor_position(self, funding_rate: float, mark_price: float) -> None:
        self.position.current_price = mark_price
        self.position.current_funding_rate = funding_rate
        self.position.update_pnl(mark_price)

        # Margin health check
        margin_status = self.delta.get_position(self.cfg.symbol)
        margin_used_pct = float(margin_status.get("margin_used_fraction", 0))

        if margin_used_pct >= self.cfg.margin_alert_pct:
            msg = (f"⚠️ Margin alert | {self.cfg.symbol} | "
                   f"margin used: {margin_used_pct*100:.1f}% — consider topping up")
            logger.warning(msg)
            self.notifier.send(msg)

        # Rebalance check: if BTC price moved, spot and perp notionals drift
        current_perp_notional = self.position.perp_size_btc * mark_price
        original_perp_notional = self.position.perp_size_btc * self.position.perp_entry_price
        drift = abs(current_perp_notional - original_perp_notional) / original_perp_notional

        if drift > self.cfg.rebalance_drift_pct:
            logger.info("Notional drift %.1f%% > threshold — rebalance recommended", drift * 100)
            self.notifier.send(
                f"🔄 Rebalance signal | drift={drift*100:.1f}% | "
                f"BTC moved from ₹{self.position.perp_entry_price:,.0f} → ₹{mark_price:,.0f}"
            )

        # Funding income logging at snapshot windows
        self._log_funding_income(funding_rate)

        # Exit check
        self._check_exit(funding_rate)

    def _log_funding_income(self, funding_rate: float) -> None:
        now_ist = datetime.now(timezone.utc)
        h, m = now_ist.hour, now_ist.minute  # IST = UTC+5:30

        ist_h = (now_ist.hour + 5) % 24
        ist_m = now_ist.minute + 30
        if ist_m >= 60:
            ist_h = (ist_h + 1) % 24
            ist_m -= 60

        for wh, wm in self.cfg.funding_windows_ist:
            if ist_h == wh and abs(ist_m - wm) <= 1:
                income = self.position.perp_size_btc * self.position.current_price * funding_rate
                self.position.total_funding_earned += income
                logger.info(
                    "💰 Funding collected | ₹%.2f | total earned: ₹%.2f",
                    income, self.position.total_funding_earned
                )

    # ------------------------------------------------------------------ #
    #  Exit logic                                                          #
    # ------------------------------------------------------------------ #

    def _check_exit(self, funding_rate: float) -> None:
        rolling_avg = self._rolling_avg_funding(windows=21)  # 7 days × 3/day

        if rolling_avg is None:
            return

        if rolling_avg < self.cfg.exit_funding_rate:
            self._below_exit_count += 1
            logger.info(
                "Exit condition %d/%d | rolling_avg=%.5f%% < threshold=%.5f%%",
                self._below_exit_count, self.cfg.exit_consecutive_windows,
                rolling_avg * 100, self.cfg.exit_funding_rate * 100
            )
            if self._below_exit_count >= self.cfg.exit_consecutive_windows:
                self._close_position()
        else:
            self._below_exit_count = 0

    def _close_position(self) -> None:
        logger.info("Closing position | symbol=%s", self.cfg.symbol)

        ticker = self.delta.get_ticker(self.cfg.symbol)
        close_price = float(ticker["mark_price"])

        self.delta.place_order(
            product_symbol=self.cfg.symbol,
            size=self.position.perp_size_btc,
            side="buy",
            order_type="market",
        )

        duration_hours = (
            datetime.now(timezone.utc) - self.position.entry_time
        ).total_seconds() / 3600

        pnl_summary = (
            f"📊 Position closed\n"
            f"Symbol: {self.cfg.symbol}\n"
            f"Duration: {duration_hours:.1f}h\n"
            f"Total funding earned: ₹{self.position.total_funding_earned:,.2f}\n"
            f"Entry price: ₹{self.position.perp_entry_price:,.0f}\n"
            f"Exit price: ₹{close_price:,.0f}\n"
            f"⚠️  ACTION REQUIRED: Sell BTC spot on CoinDCX"
        )

        self.notifier.send(pnl_summary)
        logger.info(pnl_summary)

        self.risk.deregister_position()
        self.position = None
        self._below_exit_count = 0

    # ------------------------------------------------------------------ #
    #  Helpers                                                             #
    # ------------------------------------------------------------------ #

    def _rolling_avg_funding(self, windows: int) -> Optional[float]:
        if len(self.funding_history) < windows:
            return None
        return sum(self.funding_history[-windows:]) / windows

    def get_status(self) -> dict:
        return {
            "running": self.running,
            "position_open": self.position is not None,
            "position": self.position.__dict__ if self.position else None,
            "latest_funding_rate": self.funding_history[-1] if self.funding_history else None,
            "rolling_7d_avg": self._rolling_avg_funding(21),
        }
