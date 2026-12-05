"""بروکر کاغذی (Paper) — پیش‌فرض پروژه؛ بدون کلید، بدون ریسک واقعی.

از معاملات بلند و کوتاه (long/short) پشتیبانی می‌کند — مثل یک بروکر
مشتقهٔ واقعی. قوانین سخت: کارمزد، بدون لغزش برای Maker، رد سفارش اگر
موجودی/وثیقه کافی نیست. حالت در `var/broker_paper.json` ذخیره می‌شود
تا بعد از ری‌استارت هم زنده بماند.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

from ...models import Order, Side
from ..http import LiveError


class PaperBroker:
    name = "paper"
    live = False

    def __init__(self, balance: float, maker_fee: float = 0.0002,
                 taker_fee: float = 0.0006, path: Path | None = None,
                 margin_frac: float = 0.2) -> None:
        self.maker_fee = maker_fee
        self.taker_fee = taker_fee
        self.margin_frac = margin_frac
        self.path = path
        self.cash = float(balance)
        self.qty = 0.0          # مثبت = بلند، منفی = کوتاه
        self.entry = 0.0
        self.opened = 0.0
        self.fees = 0.0
        self._load()

    # ---------- ذخیره/بازیابی ----------
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.cash = float(d.get("cash", self.cash))
            self.qty = float(d.get("qty", 0.0))
            self.entry = float(d.get("entry", 0.0))
            self.opened = float(d.get("opened", 0.0))
            self.fees = float(d.get("fees", 0.0))
        except (json.JSONDecodeError, OSError, ValueError):
            pass   # فایل خراب → شروع تازه با موجودی اولیه

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "cash": self.cash, "qty": self.qty, "entry": self.entry,
            "opened": self.opened, "fees": self.fees, "ts": time.time(),
        }), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------- واسط ----------
    def available(self) -> float:
        return max(0.0, self.cash)

    def equity(self, mark: float) -> float:
        return self.cash + self.qty * mark

    def position(self) -> Optional[dict]:
        if self.qty == 0:
            return None
        return {"qty": self.qty, "entry": self.entry, "opened": self.opened}

    def submit(self, order: Order) -> Order:
        """باز کردن یک پوزیشن جدید (بلند یا کوتاه)."""
        if self.qty != 0:
            raise LiveError("paper: پوزیشن باز تکراری رد شد.")
        fee_rate = self.maker_fee if order.maker else self.taker_fee
        notional = order.quantity * order.price
        fee = notional * fee_rate
        if order.side == Side.BUY:
            if notional + fee > self.cash:
                raise LiveError(f"paper: موجودی ناکافی ({self.cash:.2f}).")
            self.cash -= notional + fee
            self.qty = order.quantity
        else:  # SELL → باز کردن کوتاه (شورت)
            margin = notional * self.margin_frac
            if margin + fee > self.cash:
                raise LiveError(f"paper: وثیقه ناکافی برای شورت ({self.cash:.2f}).")
            self.cash += notional - fee
            self.qty = -order.quantity
        self.entry = order.price
        self.opened = time.time()
        self.fees += fee
        order.filled = True
        order.slippage = fee_rate if not order.maker else 0.0
        self._save()
        return order

    def close(self, qty: float, mark: float, reason: str) -> float:
        """بستن پوزیشن باز و برگرداندن سود/زیان واقعی‌شده."""
        if self.qty == 0:
            return 0.0
        q = min(abs(qty), abs(self.qty))
        fee = q * mark * (self.maker_fee)
        if self.qty > 0:   # بلند → فروش برای بستن
            pnl = (mark - self.entry) * q - fee
            self.cash += q * mark - fee
        else:              # کوتاه → خرید برای بستن
            pnl = (self.entry - mark) * q - fee
            self.cash -= q * mark + fee
        self.qty = 0.0
        self.entry = 0.0
        self.fees += fee
        self._save()
        return pnl