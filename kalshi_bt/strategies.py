"""Trading strategies for binary Kalshi markets.

Every strategy sees one market at a time: its metadata and hourly candles
(`ts`, `bid`, `ask`, `mid`, `last`, `high`, `low`, `volume`), sorted by time.
Decisions at candle t use only data up to and including candle t, and taker
fills happen at that candle's closing quotes (buy YES at the ask, buy NO at
1 - bid, sell YES at the bid, sell NO at 1 - ask).

A strategy returns trade specs; the engine sizes them, applies fees and
computes P&L.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

HOUR = 3600


# ------------------------------------------------------------------ helpers
def side_ask(row, side: str) -> float:
    """Price to buy one contract of `side` as a taker."""
    return float(row["ask"]) if side == "yes" else 1.0 - float(row["bid"])


def side_bid(row, side: str) -> float:
    """Price received selling one contract of `side` as a taker."""
    return float(row["bid"]) if side == "yes" else 1.0 - float(row["ask"])


def side_mid(row, side: str) -> float:
    return float(row["mid"]) if side == "yes" else 1.0 - float(row["mid"])


def tradable(row, side: str, max_spread: float) -> bool:
    bid, ask = float(row["bid"]), float(row["ask"])
    if not (0.0 <= bid < ask <= 1.0) or ask - bid > max_spread:
        return False
    p = side_ask(row, side)
    return 0.0 < p < 1.0


def scheduled_close(market: dict) -> int:
    """The market's scheduled end, which a trader knows in advance.

    `close_ts` is when the market actually closed. Markets that close early
    (an event happens, a game ends) only reveal that time afterwards, so
    timing an entry off it would leak the outcome.
    """
    v = market.get("sched_close_ts")
    try:
        v = int(v)
    except (TypeError, ValueError):
        return int(market["close_ts"])
    return v if v > 0 else int(market["close_ts"])


def decision_time(market: dict, hours_before: float) -> int | None:
    """`hours_before` the scheduled close, or None if the market wasn't open then."""
    t = scheduled_close(market) - int(hours_before * HOUR)
    if t <= int(market["open_ts"]) or t >= int(market["close_ts"]):
        return None
    return t


def row_at_or_before(df: pd.DataFrame, ts: int):
    idx = int(np.searchsorted(df["ts"].to_numpy(), ts, side="right")) - 1
    return (idx, df.iloc[idx]) if idx >= 0 else (None, None)


@dataclass
class Strategy:
    key: str
    name: str
    family: str
    description: str
    params: dict[str, Any] = field(default_factory=dict)
    max_spread: float = 0.10

    def run(self, market: dict, df: pd.DataFrame) -> list[dict]:  # pragma: no cover
        raise NotImplementedError

    def with_params(self, **kw) -> "Strategy":
        p = {**self.params, **kw}
        return type(self)(self.key, self.name, self.family, self.description, p, self.max_spread)


def entry(df_row, side: str, signal: str, maker: bool = False, price: float | None = None) -> dict:
    return {"side": side, "entry_ts": int(df_row["ts"]),
            "entry_price": float(price if price is not None else side_ask(df_row, side)),
            "maker_entry": maker, "signal": signal}


# --------------------------------------------------- favourite / longshot
class FavoriteAtHorizon(Strategy):
    """Buy the favourite at a fixed time before close and hold to settlement.

    Exploits the favourite-longshot bias: low-priced contracts tend to win
    less often than their price implies, so the other side is underpriced.
    """

    def run(self, market, df):
        t = decision_time(market, self.params["hours_before"])
        if t is None:
            return []
        _, row = row_at_or_before(df, t)
        if row is None or t - int(row["ts"]) > 6 * HOUR:
            return []
        lo, hi = self.params["min_price"], self.params["max_price"]
        for side in ("yes", "no"):
            p = side_ask(row, side)
            if tradable(row, side, self.max_spread) and lo <= p <= hi:
                return [{**entry(row, side, f"favourite {side.upper()} @ {p:.2f}"), "exit": "settle"}]
        return []


class LongshotBuyer(Strategy):
    """Buy cheap YES contracts (the opposite of the FLB trade), as a control."""

    def run(self, market, df):
        t = decision_time(market, self.params["hours_before"])
        if t is None:
            return []
        _, row = row_at_or_before(df, t)
        if row is None or t - int(row["ts"]) > 6 * HOUR:
            return []
        p = side_ask(row, "yes")
        if tradable(row, "yes", self.max_spread) and self.params["min_price"] <= p <= self.params["max_price"]:
            return [{**entry(row, "yes", f"longshot YES @ {p:.2f}"), "exit": "settle"}]
        return []


class AlwaysYes(Strategy):
    """Baseline: buy YES at a fixed horizon in every market, whatever the price."""

    def run(self, market, df):
        t = decision_time(market, self.params["hours_before"])
        if t is None:
            return []
        _, row = row_at_or_before(df, t)
        if row is None or t - int(row["ts"]) > 6 * HOUR or not tradable(row, "yes", self.max_spread):
            return []
        return [{**entry(row, "yes", "baseline YES"), "exit": "settle"}]


# ------------------------------------------------------ time-series rules
class _PathStrategy(Strategy):
    """Shared loop for strategies that scan candles and may exit early.

    Works on numpy arrays for speed; `a` holds ts/bid/ask/mid arrays plus any
    indicators added by `prepare`.
    """

    def prepare(self, df: pd.DataFrame) -> dict[str, np.ndarray]:
        return {c: df[c].to_numpy(dtype=float) for c in ("ts", "bid", "ask", "mid")}

    def signal(self, a: dict, i: int) -> tuple[str, str] | None:
        raise NotImplementedError

    def should_exit(self, a: dict, i: int, pos: dict) -> str | None:
        return None

    def run(self, market, df):
        a = self.prepare(df)
        trades, pos = [], None
        hold = int(self.params.get("hold_hours", 24) * HOUR)
        cooldown_until = 0
        stop_ts = scheduled_close(market) - int(self.params.get("stop_hours_before_close", 1) * HOUR)
        ts_arr, bid_arr, ask_arr = a["ts"], a["bid"], a["ask"]
        for i in range(len(ts_arr)):
            ts = int(ts_arr[i])
            if pos is not None:
                reason = "time exit" if ts - pos["entry_ts"] >= hold else self.should_exit(a, i, pos)
                if reason and bid_arr[i] < ask_arr[i]:
                    row = {"ts": ts, "bid": bid_arr[i], "ask": ask_arr[i]}
                    px = side_bid(row, pos["side"])
                    if px > 0:
                        pos.update(exit="sell", exit_ts=ts, exit_price=px, exit_reason=reason)
                        trades.append(pos)
                        pos, cooldown_until = None, ts + hold
                continue
            if ts < cooldown_until or ts >= stop_ts:
                continue
            sig = self.signal(a, i)
            if sig:
                row = {"ts": ts, "bid": bid_arr[i], "ask": ask_arr[i]}
                if tradable(row, sig[0], self.max_spread):
                    pos = entry(row, sig[0], sig[1])
        if pos is not None:
            pos["exit"] = "settle"
            trades.append(pos)
        return trades


class Momentum(_PathStrategy):
    """Follow large moves: if the mid rose (fell) by >= threshold over the
    lookback window, buy YES (NO) and hold for `hold_hours` or to settlement."""

    def signal(self, a, i):
        lb = int(self.params["lookback_hours"])
        if i < lb:
            return None
        now = a["mid"][i]
        move = now - a["mid"][i - lb]
        lo, hi = self.params.get("band", (0.10, 0.90))
        if not (lo <= now <= hi):
            return None
        if move >= self.params["threshold"]:
            return "yes", f"up {move:+.2f} in {lb}h"
        if move <= -self.params["threshold"]:
            return "no", f"down {move:+.2f} in {lb}h"
        return None


class MeanReversion(_PathStrategy):
    """Fade stretched moves: when the mid sits >= z standard deviations (and
    >= min_move) away from its rolling mean, take the other side and exit
    when it reverts to the mean, or after `hold_hours`."""

    def prepare(self, df):
        a = super().prepare(df)
        lb = int(self.params["lookback_hours"])
        mid = df["mid"].astype(float)
        # statistics of the previous `lb` candles, excluding the current one
        a["mu"] = mid.rolling(lb).mean().shift(1).to_numpy()
        a["sd"] = mid.rolling(lb).std(ddof=0).shift(1).to_numpy()
        return a

    def signal(self, a, i):
        mu, sd, now = a["mu"][i], a["sd"][i], a["mid"][i]
        lo, hi = self.params.get("band", (0.10, 0.90))
        if np.isnan(mu) or np.isnan(sd) or sd < 1e-6 or not (lo <= now <= hi):
            return None
        z = (now - mu) / sd
        if abs(now - mu) < self.params["min_move"] or abs(z) < self.params["z"]:
            return None
        return ("no", f"z={z:+.1f} above mean") if z > 0 else ("yes", f"z={z:+.1f} below mean")

    def should_exit(self, a, i, pos):
        mu, now = a["mu"][i], a["mid"][i]
        if np.isnan(mu):
            return None
        if (pos["side"] == "yes" and now >= mu) or (pos["side"] == "no" and now <= mu):
            return "reverted"
        return None


# ------------------------------------------------------------ market making
class SpreadCapture(Strategy):
    """Approximate passive market making on the YES book.

    When the spread is at least `min_spread`, rest a bid one cent above the
    best bid. Assume it fills only if a later candle trades at or below that
    price. Then rest an offer `edge` above the fill and assume it fills if a
    later candle trades at or above it; otherwise carry to settlement. Both
    legs pay maker fees. Queue position and adverse selection beyond what the
    candles show are not modelled, so treat results as an upper bound.
    """

    def run(self, market, df):
        trades = []
        ts_a, bid_a, ask_a = (df[c].to_numpy(dtype=float) for c in ("ts", "bid", "ask"))
        low_a, high_a, vol_a = (df[c].to_numpy(dtype=float) for c in ("low", "high", "volume"))
        n = len(df)
        stop_ts = scheduled_close(market) - int(self.params.get("stop_hours_before_close", 6) * HOUR)
        qh = int(self.params["quote_hours"])
        i = 0
        while i < n - 1:
            bid, ask = bid_a[i], ask_a[i]
            if ts_a[i] >= stop_ts:
                break
            if not (0.05 <= bid and ask <= 0.95 and ask - bid >= self.params["min_spread"] - 1e-9):
                i += 1
                continue
            quote = round(bid + 0.01, 2)
            filled = None
            for j in range(i + 1, min(n, i + 1 + qh)):
                if not np.isnan(low_a[j]) and low_a[j] <= quote and vol_a[j] > 0:
                    filled = j
                    break
            if filled is None:
                i += 1
                continue
            t = {"side": "yes", "entry_ts": int(ts_a[filled]), "entry_price": quote, "maker_entry": True,
                 "signal": f"bid {quote:.2f} into {ask - bid:.2f} spread", "exit": "settle"}
            target = round(min(0.99, quote + self.params["edge"]), 2)
            k = filled + 1
            while k < n:
                if not np.isnan(high_a[k]) and high_a[k] >= target and vol_a[k] > 0:
                    t.update(exit="sell", exit_ts=int(ts_a[k]), exit_price=target,
                             maker_exit=True, exit_reason="offer filled")
                    break
                k += 1
            trades.append(t)
            i = k + 1 if t["exit"] == "sell" else n
        return trades


# ------------------------------------------------------------------ catalog
def default_strategies() -> list[Strategy]:
    return [
        FavoriteAtHorizon(
            "flb_fav", "Favourite-longshot: back favourites", "Favourite-longshot bias",
            "Three days before close, buy whichever side trades between 80¢ and 97¢ and hold to "
            "settlement. Bets that longshots are overpriced, so favourites are cheap.",
            {"hours_before": 72, "min_price": 0.80, "max_price": 0.97}),
        FavoriteAtHorizon(
            "expiry_conv", "Near-expiry convergence", "Favourite-longshot bias",
            "Three hours before close, buy the side priced 85¢ to 97¢ and hold to settlement. "
            "Bets that near-certain outcomes are still priced below their true odds.",
            {"hours_before": 3, "min_price": 0.85, "max_price": 0.97}),
        LongshotBuyer(
            "longshot", "Longshot lottery (control)", "Favourite-longshot bias",
            "Three days before close, buy YES contracts priced 1¢ to 15¢. This is the losing "
            "side of the favourite-longshot trade and is shown as a control.",
            {"hours_before": 72, "min_price": 0.01, "max_price": 0.15}),
        Momentum(
            "momentum", "Momentum (24h breakout)", "Trend",
            "When the mid moves at least 10¢ in 24 hours, buy in the direction of the move and "
            "hold for 24 hours or until settlement. Bets that news is absorbed slowly.",
            {"lookback_hours": 24, "threshold": 0.10, "hold_hours": 24, "band": (0.10, 0.90)}),
        MeanReversion(
            "mean_rev", "Mean reversion (z-score fade)", "Reversion",
            "When the mid sits 2+ standard deviations and 8¢+ away from its 48-hour mean, take "
            "the other side and exit on reversion or after 24 hours. Bets on overreaction.",
            {"lookback_hours": 48, "z": 2.0, "min_move": 0.08, "hold_hours": 24, "band": (0.10, 0.90)}),
        SpreadCapture(
            "mm_spread", "Spread capture (passive MM)", "Market making",
            "When the YES spread is 3¢ or wider, rest a bid 1¢ above the best bid, then offer 3¢ "
            "above the fill. Maker fees both legs. Hourly-candle fill model, which is optimistic: "
            "the Spread capture lab tab replays the real trade tape and finds it loses money.",
            {"min_spread": 0.03, "edge": 0.03, "quote_hours": 6, "stop_hours_before_close": 6}),
        AlwaysYes(
            "baseline_yes", "Baseline: always buy YES", "Baseline",
            "Three days before close, buy YES in every market regardless of price. Shows the "
            "raw cost of trading with taker fees and any YES-side overpricing.",
            {"hours_before": 72}),
    ]


SWEEPS: dict[str, dict[str, list]] = {
    "flb_fav": {"hours_before": [6, 24, 72, 168], "min_price": [0.60, 0.70, 0.80, 0.90]},
    "momentum": {"lookback_hours": [6, 12, 24, 48], "threshold": [0.05, 0.10, 0.15, 0.20]},
    "mean_rev": {"lookback_hours": [12, 24, 48, 96], "z": [1.5, 2.0, 2.5, 3.0]},
}
