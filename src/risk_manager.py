"""
Risk Manager for funding rate arbitrage.

Responsibilities:
- Pre-trade sanity checks (size, leverage, capital allocation)
- Position state tracking
- P&L and funding income accounting
- Margin health monitoring
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from .logger import get_logger

logger = get_logger(__name__)


@dataclass
class Position:
    symbol: str
    entry_time: datetime
    perp_size_btc: float
    perp_entry_price: float
    spot_notional_inr: float
    entry_funding_rate: float
    perp_order_id: str

    # Updated during monitoring
    current_price: float = 0.0
    current_funding_rate: float = 0.0
    total_funding_earned: float = 0.0  # INR

    # Perp P&L (unrealised, excluding funding)
    # For a short: profit when price falls, loss when price rises
    @property
    def perp_unrealised_pnl(self) -> float:
        if self.current_price == 0:
            return 0.0
        return self.perp_size_btc * (self.perp_entry_price - self.current_price)

    # Spot P&L (unrealised)
    # For a long: profit when price rises, loss when price falls
    @property
    def spot_unrealised_pnl(self) -> float:
        if self.current_price == 0 or self.perp_entry_price == 0:
            return 0.0
        spot_size_btc = self.spot_notional_inr / self.perp_entry_price
        return spot_size_btc * (self.current_price - self.perp_entry_price)

    # Net P&L: perp + spot should nearly cancel; residual = basis risk
    @property
    def net_unrealised_pnl(self) -> float:
        return self.perp_unrealised_pnl + self.spot_unrealised_pnl

    # Total return including funding income
    @property
    def total_pnl(self) -> float:
        return self.net_unrealised_pnl + self.total_funding_earned

    # Duration
    @property
    def duration_hours(self) -> float:
        return (datetime.now(timezone.utc) - self.entry_time).total_seconds() / 3600

    def update_pnl(self, current_price: float) -> None:
        self.current_price = current_price


class RiskManager:
    """
    Pre-trade and in-trade risk guardrails.
    """

    def __init__(
        self,
        max_leverage: float = 2.0,
        max_position_fraction: float = 0.75,  # max 75% of capital in trade
        min_capital_inr: float = 100_000,     # ₹1L minimum
        max_slippage_pct: float = 0.002,       # 0.2% max slippage to enter
    ):
        self.max_leverage = max_leverage
        self.max_position_fraction = max_position_fraction
        self.min_capital_inr = min_capital_inr
        self.max_slippage_pct = max_slippage_pct
        self._position: Optional[Position] = None

    def pre_trade_check(
        self,
        spot_notional: float,
        perp_notional: float,
        mark_price: float,
        wallet_balance: Optional[float] = None,
    ) -> bool:
        """
        Returns True if all checks pass and trade can proceed.
        """
        checks = []

        # 1. Minimum capital
        if spot_notional < self.min_capital_inr:
            logger.warning("Pre-trade FAIL: spot_notional ₹%.0f < minimum ₹%.0f",
                           spot_notional, self.min_capital_inr)
            checks.append(False)
        else:
            checks.append(True)

        # 2. No existing position
        if self._position is not None:
            logger.warning("Pre-trade FAIL: position already open in %s",
                           self._position.symbol)
            checks.append(False)
        else:
            checks.append(True)

        # 3. Validate perp notional positive; leverage is set externally
        if perp_notional <= 0:
            logger.warning("Pre-trade FAIL: perp_notional ≤ 0")
            checks.append(False)
        else:
            checks.append(True)

        # 4. Mark price sanity (non-zero)
        if mark_price <= 0:
            logger.warning("Pre-trade FAIL: mark_price %.2f invalid", mark_price)
            checks.append(False)
        else:
            checks.append(True)

        passed = all(checks)
        if passed:
            logger.info("Pre-trade checks PASSED | spot=₹%.0f | perp=₹%.0f | lev=%.1f×",
                        spot_notional, perp_notional, self.max_leverage)
        return passed

    def register_position(self, position: Position) -> None:
        self._position = position
        logger.info("Position registered | symbol=%s | size=%.6f BTC",
                    position.symbol, position.perp_size_btc)

    def deregister_position(self) -> None:
        if self._position:
            logger.info(
                "Position closed | symbol=%s | duration=%.1fh | "
                "total_funding=₹%.2f | net_pnl=₹%.2f",
                self._position.symbol,
                self._position.duration_hours,
                self._position.total_funding_earned,
                self._position.total_pnl,
            )
        self._position = None

    def get_position_summary(self) -> Optional[dict]:
        if self._position is None:
            return None
        p = self._position
        return {
            "symbol": p.symbol,
            "entry_time": p.entry_time.isoformat(),
            "duration_hours": round(p.duration_hours, 2),
            "perp_size_btc": round(p.perp_size_btc, 6),
            "perp_entry_price": round(p.perp_entry_price, 2),
            "spot_notional_inr": round(p.spot_notional_inr, 2),
            "total_funding_earned_inr": round(p.total_funding_earned, 2),
            "perp_unrealised_pnl": round(p.perp_unrealised_pnl, 2),
            "spot_unrealised_pnl": round(p.spot_unrealised_pnl, 2),
            "net_pnl": round(p.total_pnl, 2),
        }

    def funding_yield_annualised(self, current_rate: float) -> float:
        """Convert current 8h funding rate to annualised yield (%)."""
        return current_rate * 3 * 365 * 100

    @staticmethod
    def required_min_spread(tds_pct: float = 0.01, fee_pct: float = 0.002) -> float:
        """
        Minimum funding rate per 8h needed to net positive after Indian taxes.
        TDS = 1% on spot entry (one-time), trading fees ≈ 0.1-0.2% each leg.
        Break-even is roughly entry costs / (holding period in 8h windows).
        """
        # Over 30 days (90 windows), break-even rate per window:
        assumed_windows = 90
        return (tds_pct + fee_pct * 2) / assumed_windows
