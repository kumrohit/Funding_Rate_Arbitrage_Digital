"""
Unit tests for funding rate arbitrage strategy components.
Run: pytest tests/ -v
"""

import pytest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.risk_manager import RiskManager, Position
from src.strategy import StrategyConfig, FundingRateArbStrategy
from src.notifier import Notifier


# ------------------------------------------------------------------ #
#  Risk Manager Tests                                                  #
# ------------------------------------------------------------------ #

class TestRiskManager:

    def test_pre_trade_check_passes(self):
        rm = RiskManager(max_leverage=2.0, min_capital_inr=50_000)
        assert rm.pre_trade_check(
            spot_notional=500_000,
            perp_notional=500_000,
            mark_price=6_800_000,
        ) is True

    def test_pre_trade_check_fails_below_min_capital(self):
        rm = RiskManager(min_capital_inr=200_000)
        assert rm.pre_trade_check(
            spot_notional=50_000,   # below min
            perp_notional=50_000,
            mark_price=6_800_000,
        ) is False

    def test_pre_trade_check_fails_if_position_exists(self):
        rm = RiskManager()
        pos = Position(
            symbol="BTCUSD",
            entry_time=datetime.now(timezone.utc),
            perp_size_btc=0.001,
            perp_entry_price=6_800_000,
            spot_notional_inr=500_000,
            entry_funding_rate=0.0005,
            perp_order_id="test-123",
        )
        rm.register_position(pos)
        assert rm.pre_trade_check(500_000, 500_000, 6_800_000) is False

    def test_position_pnl_delta_neutral(self):
        """For a delta-neutral position, net unrealised P&L should be near zero."""
        pos = Position(
            symbol="BTCUSD",
            entry_time=datetime.now(timezone.utc),
            perp_size_btc=0.1,
            perp_entry_price=6_800_000,
            spot_notional_inr=680_000,  # exactly 0.1 BTC at entry price
            entry_funding_rate=0.0005,
            perp_order_id="test-123",
        )
        pos.update_pnl(7_000_000)  # BTC moved up ₹200k
        # Perp short loses, spot long gains — should nearly cancel
        assert abs(pos.net_unrealised_pnl) < 100  # within ₹100 (rounding)

    def test_funding_yield_annualisation(self):
        rm = RiskManager()
        # 0.05%/8h = 0.0005 * 3 windows/day * 365 days * 100 = 54.75% annualised
        ann = rm.funding_yield_annualised(0.0005)
        assert abs(ann - 54.75) < 0.5

    def test_register_deregister_position(self):
        rm = RiskManager()
        pos = Position(
            symbol="BTCUSD",
            entry_time=datetime.now(timezone.utc),
            perp_size_btc=0.01,
            perp_entry_price=6_800_000,
            spot_notional_inr=68_000,
            entry_funding_rate=0.0003,
            perp_order_id="test-456",
        )
        rm.register_position(pos)
        assert rm.get_position_summary() is not None
        rm.deregister_position()
        assert rm.get_position_summary() is None

    def test_required_min_spread(self):
        spread = RiskManager.required_min_spread(tds_pct=0.01, fee_pct=0.002)
        # 1% TDS + 0.4% fees over 90 windows = 0.0156% per window
        assert 0.0001 < spread < 0.001


# ------------------------------------------------------------------ #
#  Strategy Tests                                                      #
# ------------------------------------------------------------------ #

class TestStrategy:

    def _make_strategy(self):
        cfg = StrategyConfig(
            entry_funding_rate=0.0003,
            exit_funding_rate=0.0002,
            exit_consecutive_windows=3,
            poll_interval_seconds=1,
        )
        delta = MagicMock()
        risk = RiskManager()
        notifier = Notifier()  # console only
        return FundingRateArbStrategy(cfg, delta, risk, notifier)

    def test_rolling_avg_returns_none_when_insufficient_data(self):
        s = self._make_strategy()
        s.funding_history = [0.0005] * 5
        assert s._rolling_avg_funding(21) is None

    def test_rolling_avg_correct(self):
        s = self._make_strategy()
        s.funding_history = [0.0004] * 30
        avg = s._rolling_avg_funding(21)
        assert abs(avg - 0.0004) < 1e-9

    def test_no_entry_below_threshold(self):
        s = self._make_strategy()
        s._check_entry(funding_rate=0.0001, mark_price=6_800_000)
        assert s.position is None

    def test_entry_skipped_when_balance_zero(self):
        s = self._make_strategy()
        s.delta.get_wallet_balance.return_value = {"balance": "0"}
        s._check_entry(funding_rate=0.0005, mark_price=6_800_000)
        # Should not open — capital too low for min check
        assert s.position is None

    def test_get_status_no_position(self):
        s = self._make_strategy()
        status = s.get_status()
        assert status["position_open"] is False
        assert status["position"] is None


# ------------------------------------------------------------------ #
#  Utility tests                                                       #
# ------------------------------------------------------------------ #

class TestAnnualisation:
    def test_annualise_formula(self):
        """0.03%/8h = 0.0003 → 0.0003 × 3 × 365 × 100 = 32.85%... wait:
           0.03%/8h × 3 windows/day × 365 days = 32.85% gross"""
        rate = 0.0003
        ann = rate * 3 * 365 * 100
        assert abs(ann - 32.85) < 0.01

    def test_entry_threshold_sensible(self):
        """Entry threshold 0.0003/8h should be ~9.86% annualised (not 32%) ...
           Actually 0.0003 × 3 × 365 = 0.3285 = 32.85%. But common convention
           is that 0.0003 is already expressed per-8h as a fraction, so 9.86% is:
           0.0003 × (24/8) × 365 = 0.0003 × 3 × 365 = 0.3285 = 32.85%
           Let's verify the annualisation direction is consistent."""
        rate_8h = 0.0003
        ann_pct = rate_8h * 3 * 365 * 100
        assert ann_pct > 9  # must be materially positive to bother
        assert ann_pct < 200  # sanity upper bound


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
