"""Passive spread capture, simulated against the real trade tape.

The candle-based `SpreadCapture` strategy assumes a resting bid fills whenever an
hourly candle trades at or below it. This module replays Kalshi's public trade
tape instead, so a fill needs an actual taker on the other side:

* At each hourly candle where the spread is wide enough, rest a bid `improve`
  above the best bid. We create that price level, so we are first in its queue.
* After `latency_s`, the bid fills from prints on the tape. A print *below* our
  price means someone was willing to sell through our level (a seller sweeping
  the bids, or an ask resting below us that our bid would have crossed), so it
  fills us in full up to its size. A print *at* our price fills only
  `at_price_share` of its size (1 = we were alone at the level, 0 = assume we were
  always behind other orders). The strictest model also ignores prints where the
  taker was a buyer.
* The bid lives `quote_hours`; any partial fill is kept.
* Then offer the inventory `edge` above the entry for up to `exit_hours`, filled
  the same way by buyer-initiated trades. Whatever is unsold is either held to
  settlement or, with `flatten_hours`, sold as a taker at the candle bid then.
* Orders are only placed where the downloaded tape covers their whole life.
* Both legs pay maker fees (per series), taker fees on a flatten.

The NO side is the mirror image (NO bid = 1 - YES ask, a YES buyer is a NO seller),
so `sides="both"` quotes both books independently.

Adverse selection is not assumed away: fills happen exactly when takers trade
through our price, and the trade records "markouts" (how the mid moved 1h and 24h
after the fill) to measure it directly.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from .engine import _fee_kwargs
from .fees import trade_fee
from .strategies import scheduled_close

HOUR = 3600


@dataclass(frozen=True)
class MMParams:
    min_spread: float = 0.03
    max_spread: float = 0.20
    improve: float = 0.01
    edge: float = 0.03
    quote_hours: float = 6
    stop_hours_before_close: float = 6
    latency_s: int = 60
    at_price_share: float = 0.5
    both_sides: bool = True      # count prints from either taker side (see _fill)
    band: tuple[float, float] = (0.05, 0.95)
    sides: str = "both"          # "yes", "no" or "both"
    exit_hours: float = 48       # the offer is cancelled after this; leftovers go to settlement
    flatten_hours: float | None = None
    stake: float = 100.0

    def with_(self, **kw) -> "MMParams":
        return replace(self, **kw)


@dataclass
class Book:
    """One side's view of a market: quotes from candles, and the trade tape."""
    side: str
    c_ts: np.ndarray
    c_bid: np.ndarray
    c_ask: np.ndarray
    c_vol: np.ndarray
    t_ts: np.ndarray
    t_px: np.ndarray
    t_qty: np.ndarray
    t_sell: np.ndarray   # True when the taker sold this side (hit bids)

    @classmethod
    def build(cls, side: str, candles: pd.DataFrame, trades: pd.DataFrame) -> "Book":
        bid = candles["bid"].to_numpy(float)
        ask = candles["ask"].to_numpy(float)
        px = trades["price"].to_numpy(float)
        taker_yes = (trades["taker_side"] == "yes").to_numpy()
        if side == "yes":
            b, a, p, sell = bid, ask, px, ~taker_yes
        else:
            b, a, p, sell = 1.0 - ask, 1.0 - bid, 1.0 - px, taker_yes
        return cls(side, candles["ts"].to_numpy(np.int64), np.round(b, 4), np.round(a, 4),
                   candles["volume"].to_numpy(float), trades["ts"].to_numpy(np.int64), np.round(p, 4),
                   trades["count"].to_numpy(float), sell)

    def mid_at(self, ts: int) -> float | None:
        i = int(np.searchsorted(self.c_ts, ts, side="right")) - 1
        if i < 0:
            return None
        return float((self.c_bid[i] + self.c_ask[i]) / 2)


def _fill(book: Book, start: int, end: int, price: float, want: float, buying: bool,
          share: float, both_sides: bool) -> tuple[float, int | None]:
    """Contracts filled for a resting order at `price` between start and end.

    Any print at a better price than ours (below our bid, above our offer) means
    a counterparty was willing to trade through our level, so it fills us in full
    up to its size. A print exactly at our price fills `share` of its size. With
    `both_sides` False only prints where the taker came to our side of the book
    count (sellers for our bid, buyers for our offer).
    """
    lo = int(np.searchsorted(book.t_ts, start, side="left"))
    hi = int(np.searchsorted(book.t_ts, end, side="right"))
    got, last = 0.0, None
    eps = 1e-6
    for k in range(lo, hi):
        px = book.t_px[k]
        if buying:
            if px > price + eps or (not both_sides and not book.t_sell[k]):
                continue
            through = px < price - eps
        else:
            if px < price - eps or (not both_sides and book.t_sell[k]):
                continue
            through = px > price + eps
        q = book.t_qty[k] * (1.0 if through else share)
        if q <= 0:
            continue
        got += q
        last = int(book.t_ts[k])
        if got >= want:
            return want, last
    return got, last


def _covered(cov: list[list[int]], lo: int, hi: int) -> bool:
    return any(a <= lo and hi <= b for a, b in cov)


def simulate_side(market: dict, book: Book, p: MMParams, cov: list[list[int]]) -> list[dict]:
    fee_kw = _fee_kwargs(market)
    close = int(market["close_ts"])
    stop = scheduled_close(market) - int(p.stop_hours_before_close * HOUR)
    out: list[dict] = []
    n = len(book.c_ts)
    i = 0
    while i < n:
        ts = int(book.c_ts[i])
        if ts >= stop or ts >= close:
            break
        bid, ask = float(book.c_bid[i]), float(book.c_ask[i])
        spread = ask - bid
        life_end = min(close, ts + int((p.quote_hours + p.exit_hours) * HOUR) + 2 * p.latency_s)
        if (not _covered(cov, ts, life_end) or not (p.band[0] <= bid and ask <= p.band[1])
                or spread < p.min_spread - 1e-9 or spread > p.max_spread + 1e-9):
            i += 1
            continue
        q = round(bid + p.improve, 2)
        if q >= ask - 1e-9:
            i += 1
            continue
        want = float(max(1, math.floor(p.stake / q)))
        t0 = ts + p.latency_s
        t1 = min(ts + int(p.quote_hours * HOUR), close, stop)
        filled, t_fill = _fill(book, t0, t1, q, want, True, p.at_price_share, p.both_sides)
        filled = float(math.floor(filled))
        if filled < 1:
            i += 1
            continue
        # Exit: offer the inventory `edge` above entry from when buying stopped.
        t_exit_start = (t_fill if filled >= want else t1) + p.latency_s
        target = round(min(0.99, q + p.edge), 2)
        exit_end = min(close, t_exit_start + int(p.exit_hours * HOUR))
        if p.flatten_hours is not None:
            exit_end = min(exit_end, t_exit_start + int(p.flatten_hours * HOUR))
        sold, t_sold = _fill(book, t_exit_start, exit_end, target, filled, False, p.at_price_share,
                              p.both_sides)
        sold = float(math.floor(sold))
        rest = filled - sold
        fee_in = trade_fee(q, int(filled), maker=True, **fee_kw)
        fee_out = trade_fee(target, int(sold), maker=True, **fee_kw) if sold else 0.0
        gross = sold * (target - q)
        reason = "offer filled" if rest == 0 else ("partly sold" if sold else "")
        exit_ts = t_sold if rest == 0 else exit_end
        if rest:
            settle_val = 1.0 if market["result"] == book.side else 0.0
            flat_px = None
            if p.flatten_hours is not None and exit_end < close:
                j = int(np.searchsorted(book.c_ts, exit_end, side="right")) - 1
                if j >= 0 and book.c_bid[j] > 0:
                    flat_px = float(book.c_bid[j])
            if flat_px is not None:
                gross += rest * (flat_px - q)
                fee_out += trade_fee(flat_px, int(rest), maker=False, **fee_kw)
                reason = (reason + ", rest flattened").lstrip(", ") or "flattened"
            else:
                gross += rest * (settle_val - q)
                exit_ts = close
                reason = (reason + ", rest settled " + ("win" if settle_val else "loss")).lstrip(", ")
        cost = filled * q
        fees = fee_in + fee_out
        net = gross - fees
        # Markouts: mid move (per contract) after the fill, from this side's view.
        mo = {}
        for h in (1, 24):
            mid = book.mid_at((t_fill or t1) + h * HOUR)
            mo[h] = None if mid is None else round(mid - q, 4)
        j0 = max(0, i - 24)
        liq24 = float(np.nansum(book.c_vol[j0:i + 1]))
        out.append({
            "strategy": "mm_tape",
            "ticker": market["ticker"], "event": market["event_ticker"], "series": market["series_ticker"],
            "category": market.get("category", "Other"), "title": market.get("title", ""),
            "side": book.side, "signal": f"bid {q:.2f} into {spread:.2f} spread",
            "entry_ts": int(t_fill or t1), "quote_ts": ts, "exit_ts": int(exit_ts or close),
            "entry_price": q, "exit_price": target, "contracts": int(filled), "sold": int(sold),
            "fill_frac": round(filled / want, 3),
            "cost": round(cost, 2), "fees": round(fees, 2), "gross_pnl": round(gross, 2),
            "net_pnl": round(net, 2), "ret": round(net / cost, 5), "gross_ret": round(gross / cost, 5),
            "hold_h": round(((exit_ts or close) - (t_fill or t1)) / 3600.0, 1),
            "exit_reason": reason or "offer filled", "result": market["result"], "maker": True,
            "spread": round(spread, 2), "hours_to_close": round((scheduled_close(market) - ts) / 3600.0, 1),
            "liq24": liq24, "markout_1h": mo[1], "markout_24h": mo[24],
        })
        # Resume quoting after this round trip ends.
        # (a real MM could keep quoting while holding inventory; one position at a time is simpler)
        nxt = exit_ts if rest == 0 else (exit_end if p.flatten_hours is not None else close)
        i = int(np.searchsorted(book.c_ts, nxt, side="right"))
    return out


def simulate(markets: list[dict], candles: dict[str, pd.DataFrame], trades: dict[str, pd.DataFrame],
             coverage: dict[str, list[list[int]]], p: MMParams) -> list[dict]:
    out: list[dict] = []
    sides = ("yes", "no") if p.sides == "both" else (p.sides,)
    for m in markets:
        c = candles.get(m["ticker"])
        t = trades.get(m["ticker"])
        if c is None or t is None or len(c) < 3:
            continue
        c = c[c["ts"] <= m["close_ts"]]
        for s in sides:
            out.extend(simulate_side(m, Book.build(s, c, t), p, coverage.get(m["ticker"], [])))
    return out
