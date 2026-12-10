"""Kalshi trading fees (general fee schedule).

taker fee = ceil_to_cent(0.07   * C * P * (1 - P))
maker fee = ceil_to_cent(0.0175 * C * P * (1 - P))

P is the contract price in dollars, C the number of contracts. No fee is
charged when a contract settles. Each series publishes a `fee_type` and a
`fee_multiplier`: the multiplier scales both rates (some sports series use
0.5), and series whose fee_type is plain "quadratic" charge no maker fee.
Source: https://kalshi.com/docs/kalshi-fee-schedule.pdf
"""
from __future__ import annotations

import math

TAKER_RATE = 0.07
MAKER_RATE = 0.0175


def _ceil_cent(x: float) -> float:
    return math.ceil(round(x * 100, 6)) / 100.0


def trade_fee(price: float, contracts: int, maker: bool = False,
              multiplier: float = 1.0, maker_fees: bool = True) -> float:
    if contracts <= 0 or price <= 0 or price >= 1 or multiplier <= 0:
        return 0.0
    if maker and not maker_fees:
        return 0.0
    rate = (MAKER_RATE if maker else TAKER_RATE) * multiplier
    return _ceil_cent(rate * contracts * price * (1.0 - price))
