"""Kalshi trading fees (general fee schedule).

taker fee = ceil_to_cent(0.07   * C * P * (1 - P))
maker fee = ceil_to_cent(0.0175 * C * P * (1 - P))

P is the contract price in dollars, C the number of contracts. No fee is
charged when a contract settles. Some series use other multipliers; the
general rates are used here for every market, which is the common case.
Source: https://kalshi.com/docs/kalshi-fee-schedule.pdf
"""
from __future__ import annotations

import math

TAKER_RATE = 0.07
MAKER_RATE = 0.0175


def _ceil_cent(x: float) -> float:
    return math.ceil(round(x * 100, 6)) / 100.0


def trade_fee(price: float, contracts: int, maker: bool = False) -> float:
    if contracts <= 0 or price <= 0 or price >= 1:
        return 0.0
    rate = MAKER_RATE if maker else TAKER_RATE
    return _ceil_cent(rate * contracts * price * (1.0 - price))
