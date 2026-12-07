"""Tests for paper runner tick and P&L math."""
import os
import tempfile
import threading
import unittest

from blackbird import server as srv
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import MarketData
from blackbird.live.runner import run_one_tick
from blackbird.live.brokers.paper import PaperBroker
from blackbird.models import Account
from blackbird.lifecycle import BlackBird


class FakeFeed:
    def __init__(self, price=100.0):
        self.price = price
        self.active = "fake"
        self.calls = 0

    def market(self, symbol):
        self.calls += 1
        return MarketData(symbol=symbol, price=self.price, vwap=self.price,
                          trend="range", timestamp=__import__("time").time())


class TestPaperRunnerTick(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        cfg = LiveConfig.from_env()
        cfg.symbol = "BTCUSDT"
        cfg.var_dir = __import__("pathlib").Path(self.tmp)
        cfg.ensure_dirs()
        self.cfg = cfg
        self.bird = BlackBird(Account(cfg.balance, cfg.balance, cfg.balance))
        self.feed = FakeFeed(100.0)
        self.broker = PaperBroker(cfg.balance, path=cfg.var_dir / "broker_paper.json")
        self.state = {}
        self.lock = threading.RLock()

    def test_one_tick_updates_state(self):
        res = run_one_tick(self.cfg, self.bird, self.feed, self.broker, self.state, self.lock)
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(self.feed.calls, 1)
        self.assertEqual(self.state.get("feed_source"), "fake")
        self.assertIsNotNone(self.state.get("feed_price"))
        self.assertIsNotNone(self.state.get("last"))
        self.assertIsNone(self.state.get("runner_last_error"))

    def test_feed_error_recorded_no_crash(self):
        class BadFeed:
            active = "bad"
            def market(self, symbol):
                raise RuntimeError("boom")
        res = run_one_tick(self.cfg, self.bird, BadFeed(), self.broker, self.state, self.lock)
        self.assertFalse(res.get("ok"))
        self.assertIn("feed error", res.get("error", ""))
        self.assertIn("feed error", self.state.get("runner_last_error", ""))

    def test_broker_submit_failure_is_not_reported_as_success(self):
        from types import SimpleNamespace
        from blackbird.models import Order, Side

        class OrderBird:
            account = type("AccountState", (), {"halted": False})()
            def run_cycle(self, data):
                return SimpleNamespace(
                    order=Order(symbol="BTCUSDT", side=Side.BUY, quantity=0.1, price=100.0),
                    proposal=object(),
                )

        class FailingBroker:
            def position(self):
                return None
            def submit(self, order):
                raise RuntimeError("paper write failed")

        state = {}
        result = run_one_tick(self.cfg, OrderBird(), self.feed, FailingBroker(), state, self.lock)
        self.assertFalse(result["ok"])
        self.assertIn("broker error", result["error"])
        self.assertIn("broker error", state["runner_last_error"])

    def test_halted_skips(self):
        self.bird.account.halted = True
        res = run_one_tick(self.cfg, self.bird, self.feed, self.broker, self.state, self.lock)
        self.assertEqual(res.get("error"), "halted")
        self.assertEqual(self.feed.calls, 0)


class TestPnLMath(unittest.TestCase):
    def test_unrealized_and_total(self):
        b = PaperBroker(1000.0)
        import types
        # open long
        from blackbird.models import Order, Side
        order = Order(symbol="BTCUSDT", side=Side.BUY, quantity=2.0, price=50.0, maker=True)
        b.submit(order)
        b.mark = 60.0
        self.assertAlmostEqual(b.unrealized_pnl(60.0), 20.0)
        self.assertAlmostEqual(b.total_pnl(60.0), 20.0)  # no realized yet
        # close
        pnl = b.close(2.0, 60.0, "test")
        b.record_trade(pnl)
        self.assertAlmostEqual(b.realized_pnl, pnl)
        self.assertAlmostEqual(b.unrealized_pnl(60.0), 0.0)
        self.assertEqual(b.trades, 1)
        self.assertEqual(b.wins, 1)
        self.assertAlmostEqual(b.win_rate(), 1.0)

    def test_short_pnl(self):
        b = PaperBroker(1000.0)
        from blackbird.models import Order, Side
        order = Order(symbol="BTCUSDT", side=Side.SELL, quantity=2.0, price=50.0, maker=True)
        b.submit(order)
        # price drops to 40 -> short profit
        self.assertAlmostEqual(b.unrealized_pnl(40.0), 20.0)
        pnl = b.close(2.0, 40.0, "test")
        b.record_trade(pnl)
        self.assertGreater(pnl, 0)
        self.assertAlmostEqual(b.win_rate(), 1.0)

    def test_partial_close_preserves_remaining_position(self):
        from blackbird.models import Order, Side
        b = PaperBroker(1000.0)
        b.submit(Order(symbol="BTCUSDT", side=Side.BUY, quantity=4.0, price=50.0, maker=True))
        pnl = b.close(1.5, 60.0, "partial")
        self.assertAlmostEqual(b.qty, 2.5)
        self.assertAlmostEqual(b.entry, 50.0)
        self.assertGreater(pnl, 0)

    def test_corrupt_state_blocks_new_orders(self):
        from pathlib import Path
        from blackbird.models import Order, Side
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "broker.json"
            path.write_text("{broken", encoding="utf-8")
            b = PaperBroker(1000.0, path=path)
            self.assertTrue(b.load_error)
            self.assertTrue(b.snapshot()["state_error"])
            with self.assertRaises(Exception):
                b.submit(Order(symbol="BTCUSDT", side=Side.BUY, quantity=1.0, price=50.0, maker=True))

    def test_win_rate_zero_trades(self):
        b = PaperBroker(1000.0)
        self.assertAlmostEqual(b.win_rate(), 0.0)

    def test_snapshot(self):
        b = PaperBroker(1000.0)
        snap = b.snapshot()
        self.assertIn("equity", snap)
        self.assertIn("realized_pnl", snap)
        self.assertIn("unrealized_pnl", snap)
        self.assertIn("win_rate", snap)


if __name__ == "__main__":
    unittest.main()
