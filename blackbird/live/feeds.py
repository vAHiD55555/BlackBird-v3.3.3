"""فید قیمت — زنجیرهٔ تأمین با سقوط ایمن به سنتتیک (حیات حتی با قطع شبکه)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional, Protocol

from ..models import MarketData
from .http import LiveError, get_json, with_retries


@dataclass
class Candle:
    ts: float
    open: float
    high: float
    low: float
    close: float
    volume: float


class Feed(Protocol):
    name: str

    def ticker(self, symbol: str) -> float: ...
    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]: ...


class BybitFeed:
    """Bybit v5 — داده عمومی (بدون کلید)."""

    name = "bybit"
    BASE = "https://api.bybit.com"

    def ticker(self, symbol: str) -> float:
        data = get_json(f"{self.BASE}/v5/market/tickers?category=linear&symbol={symbol}")
        rows = (data or {}).get("result", {}).get("list") or []
        if not rows:
            raise LiveError("bybit: empty ticker")
        return float(rows[0]["lastPrice"])

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        q = urllib_quote(symbol)
        data = get_json(
            f"{self.BASE}/v5/market/kline?category=linear&symbol={q}"
            f"&interval={interval}&limit={limit}")
        rows = (data or {}).get("result", {}).get("list") or []
        out: List[Candle] = []
        for r in reversed(rows):   # bybit: newest first
            out.append(Candle(ts=float(r[0]), open=float(r[1]), high=float(r[2]),
                              low=float(r[3]), close=float(r[4]),
                              volume=float(r[5])))
        return out


class BinanceFeed:
    """Binance — داده عمومی (بدون کلید)."""

    name = "binance"
    BASE = "https://api.binance.com"

    def ticker(self, symbol: str) -> float:
        q = urllib_quote(symbol)
        data = get_json(f"{self.BASE}/api/v3/ticker/price?symbol={q}")
        return float((data or {})["price"])

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        q = urllib_quote(symbol)
        data = get_json(f"{self.BASE}/api/v3/klines?symbol={q}"
                        f"&interval={interval}m&limit={limit}")
        out: List[Candle] = []
        for r in (data or []):
            out.append(Candle(ts=float(r[0]), open=float(r[1]), high=float(r[2]),
                              low=float(r[3]), close=float(r[4]),
                              volume=float(r[5])))
        return out


class SyntheticFeed:
    """آخرین سنگر: منبع داخلی؛ با قطع کامل شبکه هم سیستم زنده می‌ماند."""

    name = "synthetic"

    def __init__(self, seed: int | None = None) -> None:
        import random
        self.rng = random.Random(seed)
        self.price = 100_000.0
        self._candles: List[Candle] = []
        self._regime_left = 0
        self._drift = 0.0

    def _roll(self) -> None:
        # رژیم‌های رونددار (مثل بازار واقعی): هر چند کندل، جهت عوض می‌شود
        if self._regime_left <= 0:
            self._regime_left = self.rng.randint(25, 55)
            self._drift = self.rng.choice([-0.0016, -0.0009, 0.0009, 0.0018])
        self._regime_left -= 1
        drift = self._drift + self.rng.uniform(-0.0006, 0.0006)
        self.price = max(1.0, self.price * (1.0 + drift))
        o = self.price * (1.0 + self.rng.uniform(-0.001, 0.001))
        c = self.price
        hi = max(o, c) * (1.0 + self.rng.uniform(0.0, 0.0012))
        lo = min(o, c) * (1.0 - self.rng.uniform(0.0, 0.0012))
        self._candles.append(Candle(ts=time.time(), open=o, high=hi, low=lo,
                                    close=c, volume=self.rng.uniform(10, 100)))
        if len(self._candles) > 400:
            self._candles = self._candles[-400:]

    def ticker(self, symbol: str) -> float:
        self._roll()
        return round(self.price, 2)

    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        while len(self._candles) < limit:
            self._roll()
        return self._candles[-limit:]


def urllib_quote(symbol: str) -> str:
    import urllib.parse
    return urllib.parse.quote(symbol, safe="")


class AutoFeed:
    """زنجیرهٔ تأمین: bybit → binance → synthetic. با ثبت منبع فعال."""

    def __init__(self, mode: str = "auto") -> None:
        self.mode = mode
        self._cache: dict = {}
        self.active = "synthetic"
        self._synthetic = SyntheticFeed()
        self._chain: List[Feed] = []
        if mode in ("auto", "bybit"):
            self._chain.append(BybitFeed())
        if mode in ("auto", "binance"):
            self._chain.append(BinanceFeed())
        if not self._chain:
            self._chain = [self._synthetic]

    # ---------- تیکر ----------
    def ticker(self, symbol: str) -> float:
        for feed in self._chain:
            try:
                price = with_retries(lambda f=feed: f.ticker(symbol), attempts=2)
                self.active = feed.name
                return float(price)
            except LiveError:
                continue
        self.active = "synthetic"
        return self._synthetic.ticker(symbol)

    def dual(self, symbol: str, reference: float) -> tuple[float, float, str]:
        """دو قیمت مستقل برای Witness؛ با یک منبع، اختلاف صفر (بدون هشدار کاذب)."""
        a = b = reference
        src = "synthetic"
        got = 0
        for feed in self._chain[:2]:
            try:
                p = with_retries(lambda f=feed: f.ticker(symbol), attempts=1)
                if got == 0:
                    a, src = float(p), feed.name
                else:
                    b = float(p)
                    break
                got += 1
            except LiveError:
                continue
        if got < 2:
            b = a
        return a, b, src

    # ---------- کندل ----------
    def candles(self, symbol: str, interval: str, limit: int) -> List[Candle]:
        for feed in self._chain:
            try:
                rows = with_retries(lambda f=feed: f.candles(symbol, interval, limit),
                                    attempts=2)
                if rows:
                    self.active = feed.name
                    return rows
            except LiveError:
                continue
        self.active = "synthetic"
        return self._synthetic.candles(symbol, interval, limit)

    def market(self, symbol: str) -> MarketData:
        # Never combine a ticker from one exchange with candles from another.
        providers = list(self._chain)
        if self._synthetic not in providers:
            providers.append(self._synthetic)
        last_error = None
        for provider in providers:
            try:
                price = float(with_retries(lambda p=provider: p.ticker(symbol), attempts=2))
                rows = with_retries(lambda p=provider: p.candles(symbol, "5", 20), attempts=2)
                if price <= 0 or not rows:
                    raise LiveError(f"{provider.name}: incomplete market snapshot")
                closes = [float(c.close) for c in rows]
                if not closes or any(v <= 0 for v in closes):
                    raise LiveError(f"{provider.name}: invalid candle data")
                vwap = sum(closes) / len(closes)
                dev = (price - vwap) / max(1e-9, vwap)
                trend = "up" if dev > 0.0015 else ("down" if dev < -0.0015 else "range")
                self.active = provider.name
                return MarketData(symbol=symbol, price=round(price, 2),
                                  vwap=round(vwap, 2), trend=trend, timestamp=time.time())
            except Exception as exc:
                last_error = exc
                continue
        raise LiveError(f"no coherent market snapshot available: {type(last_error).__name__}")