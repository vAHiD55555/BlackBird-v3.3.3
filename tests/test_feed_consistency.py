"""Regression tests for coherent exchange market snapshots."""
import unittest

from blackbird.live.feeds import AutoFeed, Candle
from blackbird.live.http import LiveError


class Provider:
    def __init__(self, name, price=None, candle_error=False):
        self.name = name
        self.price = price
        self.candle_error = candle_error

    def ticker(self, symbol):
        if self.price is None:
            raise LiveError("ticker unavailable")
        return self.price

    def candles(self, symbol, interval, limit):
        if self.candle_error:
            raise LiveError("candles unavailable")
        return [Candle(ts=1, open=100, high=101, low=99,
                       close=100, volume=10)]


class TestCoherentAutoFeed(unittest.TestCase):
    def test_ticker_and_candles_fall_back_as_one_provider(self):
        feed = AutoFeed("auto")
        feed._chain = [
            Provider("first", price=110, candle_error=True),
            Provider("second", price=102),
        ]
        data = feed.market("BTCUSDT")
        self.assertEqual(feed.active, "second")
        self.assertEqual(data.price, 102)
        self.assertEqual(data.vwap, 100)

    def test_failed_ticker_does_not_mix_with_other_provider_candles(self):
        feed = AutoFeed("auto")
        feed._chain = [
            Provider("first", price=None),
            Provider("second", price=105),
        ]
        data = feed.market("BTCUSDT")
        self.assertEqual(feed.active, "second")
        self.assertEqual(data.price, 105)
        self.assertEqual(data.vwap, 100)


if __name__ == "__main__":
    unittest.main()
