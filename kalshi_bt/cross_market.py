"""Cross-market ("event consistency") strategies.

Every strategy before this one looked at a single market's own price history. These
look at an event as a whole and trade when its markets disagree with each other:

1. NO-basket arbitrage (mutually exclusive events). At most one leg of a mutually
   exclusive event can resolve YES, so a set of NO contracts on every leg pays at
   least n-1 dollars. If the YES bids sum to more than $1 plus fees, buying NO on
   every leg locks in a profit whatever happens.
2. YES-basket arbitrage (mutually exclusive events). If the YES asks sum to less than
   $1, buying YES on every leg pays $1 *if one leg wins*. Only riskless when the legs
   cover every outcome, which isn't guaranteed (a game can be postponed, "Other" may be
   missing), so this is reported but flagged.
3. Ladder arbitrage (threshold ladders such as "above 70°", "above 75°"). P(above a
   lower strike) can never be below P(above a higher strike). If the lower strike's YES
   ask is below the higher strike's YES bid, buy YES low / NO high: pays >= $1 always.
4. Event-consensus relative value (statistical, not riskless). Normalise the mids of
   a mutually exclusive event so they sum to 1 and treat that as each leg's fair
   value. Buy a leg's YES when its ask is well below fair, or its NO when its bid is
   well above fair, and hold to settlement. The idea: a thin leg whose quotes have
   gone stale can be priced from the rest of the event.

All fills are taker fills at the hourly candle's closing best bid/ask (legs share
timestamps because they come from the event-candlestick endpoint). Fees use each
series' own fee multiplier. A snapshot is only used while every leg in the event is
still open (known in real time) and before the event's scheduled end.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass

import numpy as np

from .fees import trade_fee
from .fetch import price_field

HOUR = 3600


@dataclass
class EventFrame:
    meta: dict
    legs: list[dict]          # market meta, same order as columns
    ts: np.ndarray            # (T,)
    bid: np.ndarray           # (T, L) yes bid, NaN = no bid
    ask: np.ndarray           # (T, L) yes ask, NaN = no ask
    vol: np.ndarray           # (T, L) contracts traded in the hour
    fresh: np.ndarray | None = None  # (T, L) leg has a candle this hour

    @property
    def n(self) -> int:
        return len(self.legs)


def load_events(data_dir: str, fill_gaps: bool = False) -> list[EventFrame]:
    """fill_gaps=True carries a leg's last candle forward through hours in which it has
    no candle (the API omits some quiet hours) and marks those hours fresh. An empty
    book side (bid 0 / ask $1) is never filled from an older quote."""
    evs = {e["event_ticker"]: e for e in json.load(open(os.path.join(data_dir, "events.json")))}
    frames = []
    for line in open(os.path.join(data_dir, "event_candles.jsonl")):
        rec = json.loads(line)
        e = evs.get(rec["event_ticker"])
        if not e or not rec["candles"]:
            continue
        by_t = {m["ticker"]: m for m in e["markets"]}
        cols = [(t, c) for t, c in zip(rec["market_tickers"], rec["candles"]) if t in by_t]
        if len(cols) < 2 or len(cols) != len(e["markets"]) or len(rec["market_tickers"]) != len(cols):
            # need every leg of the event, settled, with candles; otherwise baskets and
            # normalisation are wrong (season futures often have unresolved legs)
            continue
        ts = sorted({int(c["end_period_ts"]) for _, cs in cols for c in cs})
        idx = {t: i for i, t in enumerate(ts)}
        T, L = len(ts), len(cols)
        bid = np.full((T, L), np.nan)
        ask = np.full((T, L), np.nan)
        vol = np.zeros((T, L))
        for j, (_, cs) in enumerate(cols):
            for c in cs:
                i = idx[int(c["end_period_ts"])]
                b, a = price_field(c.get("yes_bid"), "close"), price_field(c.get("yes_ask"), "close")
                bid[i, j] = b if b is not None and b > 0 else np.nan
                ask[i, j] = a if a is not None and a < 1 else np.nan
                v = c.get("volume_fp", c.get("volume"))
                vol[i, j] = float(v) if v not in (None, "") else 0.0
        # A leg with no candle in an hour has no quote we can trust for that hour, so
        # it stays NaN (no forward fill: an earlier version carried old quotes forward
        # and "found" arbitrage against prices that were hours stale).
        fresh = np.zeros((T, L), bool)
        for j, (_, cs) in enumerate(cols):
            for c in cs:
                fresh[idx[int(c["end_period_ts"])], j] = True
        if fill_gaps:
            for j in range(L):
                seen = np.where(fresh[:, j])[0]
                if not len(seen):
                    continue
                for i in range(seen[0] + 1, T):
                    if not fresh[i, j]:
                        bid[i, j], ask[i, j] = bid[i - 1, j], ask[i - 1, j]
                fresh[seen[0]:, j] = True
        frames.append(EventFrame(e, [by_t[t] for t, _ in cols], np.array(ts), bid, ask, vol, fresh))
    return frames


def live_rows(ev: EventFrame, min_lead_h: float = 0.0) -> np.ndarray:
    """Snapshot indices where every leg is still open and the scheduled end is ahead."""
    first_close = min(m["close_ts"] for m in ev.legs)
    sched = min(m["sched_close_ts"] for m in ev.legs)
    ok = (ev.ts < first_close) & (ev.ts <= sched - min_lead_h * HOUR)
    if ev.fresh is not None:
        ok &= ev.fresh.all(axis=1)  # every leg has a candle at this timestamp
    return np.where(ok)[0]


def _fee(price: float, contracts: int, ev: EventFrame) -> float:
    mult = ev.meta.get("fee_multiplier")
    mult = 1.0 if mult is None or mult != mult else float(mult)
    return trade_fee(price, contracts, maker=False, multiplier=mult)


def _trade(strategy: str, ev: EventFrame, ts: int, cost: float, fees: float, payout: float,
           exit_ts: int, **extra) -> dict:
    gross = payout - cost
    net = gross - fees
    return {
        "strategy": strategy, "event": ev.meta["event_ticker"], "series": ev.meta["series_ticker"],
        "category": ev.meta.get("category", "Other"), "title": ev.meta.get("title", ""),
        "entry_ts": int(ts), "exit_ts": int(exit_ts), "cost": round(cost, 4), "fees": round(fees, 4),
        "gross_pnl": round(gross, 4), "net_pnl": round(net, 4),
        "ret": net / cost if cost else 0.0, "gross_ret": gross / cost if cost else 0.0,
        "hold_h": round((exit_ts - ts) / HOUR, 1), **extra,
    }


def _settle_ts(ev: EventFrame) -> int:
    return max(m["close_ts"] for m in ev.legs)


# ------------------------------------------------------------- 1 & 2: baskets
def basket_arbs(ev: EventFrame, contracts: int = 100, min_edge: float = 0.0,
                min_lead_h: float = 0.0, persist: int = 1) -> list[dict]:
    """First moment (if any) each basket is profitable after fees; one trade per event.
    persist=k requires the opportunity in k consecutive hourly snapshots (entering on
    the k-th), which filters out one-candle quote glitches."""
    if not ev.meta.get("mutually_exclusive"):
        return []
    out, done = [], set()
    streak = {"no": 0, "yes": 0}
    prev = None
    yes_wins = sum(m["result"] == "yes" for m in ev.legs)
    for i in live_rows(ev, min_lead_h):
        if prev is not None and i != prev + 1:
            streak = {"no": 0, "yes": 0}
        prev = i
        b, a = ev.bid[i], ev.ask[i]
        if "no" not in done and not np.isnan(b).any():
            no_px = 1.0 - b
            cost = float(no_px.sum()) * contracts
            fees = sum(_fee(p, contracts, ev) for p in no_px)
            guaranteed = (ev.n - 1) * contracts
            ok = guaranteed - cost - fees > min_edge * contracts
            streak["no"] = streak["no"] + 1 if ok else 0
            if ok and streak["no"] >= persist:
                payout = (ev.n - yes_wins) * contracts
                out.append(_trade("arb_no_basket", ev, ev.ts[i], cost, fees, payout, _settle_ts(ev),
                                  legs=ev.n, sum_px=float(b.sum()), side="no", entry_price=float(b.sum()),
                                  locked=(guaranteed - cost - fees)))
                done.add("no")
        if "yes" not in done and not np.isnan(a).any():
            cost = float(a.sum()) * contracts
            fees = sum(_fee(p, contracts, ev) for p in a)
            ok = contracts - cost - fees > min_edge * contracts
            streak["yes"] = streak["yes"] + 1 if ok else 0
            if ok and streak["yes"] >= persist:
                payout = yes_wins * contracts
                out.append(_trade("arb_yes_basket", ev, ev.ts[i], cost, fees, payout, _settle_ts(ev),
                                  legs=ev.n, sum_px=float(a.sum()), side="yes", entry_price=float(a.sum()),
                                  locked=(contracts - cost - fees)))
                done.add("yes")
        if len(done) == 2:
            break
    return out


# ----------------------------------------------------------------- 3: ladders
def _subject(ticker: str) -> str:
    """'KXNBATEAMTOTAL-26NOV20CHAATL-CHA104' -> 'CHA'. Spread and team-total events
    hold one ladder per team, which must be checked separately."""
    last = ticker.rsplit("-", 1)[-1]
    return last.rstrip("0123456789.")


def ladder_groups(ev: EventFrame) -> list[list[int]]:
    """Ladders inside an event ('above X' or 'below X' on one underlying), each as
    column indices ordered from the most to the least likely strike."""
    if ev.meta.get("mutually_exclusive"):
        return []
    groups: dict[tuple[str, str], list[int]] = {}
    for j, m in enumerate(ev.legs):
        t = m["strike_type"]
        if t not in ("greater", "greater_or_equal", "less", "less_or_equal"):
            return []
        groups.setdefault((_subject(m["ticker"]), t), []).append(j)
    out = []
    for (_, t), cols in groups.items():
        key = "floor_strike" if t.startswith("greater") else "cap_strike"
        strikes = [ev.legs[j][key] for j in cols]
        if len(cols) < 2 or any(x is None for x in strikes) or len(set(strikes)) != len(strikes):
            continue
        order = sorted(cols, key=lambda j: ev.legs[j][key])
        out.append(order if t.startswith("greater") else order[::-1])
    return out


def ladder_arbs(ev: EventFrame, contracts: int = 100, min_edge: float = 0.0,
                min_lead_h: float = 0.0, persist: int = 1) -> list[dict]:
    groups = ladder_groups(ev)
    if not groups:
        return []
    pairs = [(o[x], o[y]) for o in groups for x in range(len(o)) for y in range(x + 1, len(o))]
    out, used = [], set()
    streak: dict[tuple[int, int], int] = {}
    prev = None
    for i in live_rows(ev, min_lead_h):
        if prev is not None and i != prev + 1:
            streak = {}
        prev = i
        for lo, hi in pairs:                      # P(lo) must be >= P(hi)
            if (lo, hi) in used:
                continue
            a_lo, b_hi = ev.ask[i, lo], ev.bid[i, hi]
            if np.isnan(a_lo) or np.isnan(b_hi):
                streak[(lo, hi)] = 0
                continue
            cost = (a_lo + (1 - b_hi)) * contracts
            fees = _fee(a_lo, contracts, ev) + _fee(1 - b_hi, contracts, ev)
            ok = contracts - cost - fees > min_edge * contracts
            streak[(lo, hi)] = streak.get((lo, hi), 0) + 1 if ok else 0
            if ok and streak[(lo, hi)] >= persist:
                r_lo, r_hi = ev.legs[lo]["result"], ev.legs[hi]["result"]
                payout = ((r_lo == "yes") + (r_hi == "no")) * contracts
                out.append(_trade("arb_ladder", ev, ev.ts[i], cost, fees, payout, _settle_ts(ev),
                                  legs=2, side="pair", entry_price=float(a_lo), locked=contracts - cost - fees,
                                  gap=float(b_hi - a_lo)))
                used.add((lo, hi))
    return out


# ------------------------------------------------- 4: event-consensus fair value
def robust_mid(b: np.ndarray, a: np.ndarray) -> np.ndarray:
    """Mid where both sides are quoted; with only an ask, half the ask; with only a
    bid, the bid; with neither, 0 (an empty book carries no probability)."""
    return np.where(~np.isnan(b) & ~np.isnan(a), (b + a) / 2,
                    np.where(np.isnan(b), np.where(np.isnan(a), 0.0, a / 2), b))


def consensus_rv(ev: EventFrame, theta: float = 0.03, stake: float = 100.0, max_spread: float = 0.10,
                 min_lead_h: float = 1.0, band: tuple[float, float] = (0.03, 0.97)) -> list[dict]:
    """Trade a leg against the event's normalised consensus; one entry per leg."""
    if not ev.meta.get("mutually_exclusive") or ev.n < 3:
        return []  # with two legs the normalised mid is just the complement's mid
    out, traded = [], set()
    for i in live_rows(ev, min_lead_h):
        b, a = ev.bid[i], ev.ask[i]
        mid = robust_mid(b, a)
        s = mid.sum()
        if s <= 0.5 or s >= 2.0:
            continue
        fair = mid / s
        for j in range(ev.n):
            if j in traded or np.isnan(b[j]) or np.isnan(a[j]) or a[j] - b[j] > max_spread:
                continue
            side = None
            if fair[j] - a[j] >= theta and band[0] <= a[j] <= band[1]:
                side, px = "yes", float(a[j])
            elif b[j] - fair[j] >= theta and band[0] <= 1 - b[j] <= band[1]:
                side, px = "no", float(1 - b[j])
            if not side:
                continue
            c = max(1, int(stake // px))
            fees = _fee(px, c, ev)
            won = ev.legs[j]["result"] == side
            out.append(_trade("consensus_rv", ev, ev.ts[i], px * c, fees, c * won, ev.legs[j]["close_ts"],
                              ticker=ev.legs[j]["ticker"], side=side, entry_price=px,
                              fair=float(fair[j]), mid=float(mid[j]), overround=float(s - 1), legs=ev.n))
            traded.add(j)
    return out


def calibration_rows(ev: EventFrame, lead_h: float = 6.0) -> list[dict]:
    """One snapshot per mutually exclusive event, lead_h hours before the scheduled
    end: each leg's raw mid, normalised fair value and outcome, for a Brier comparison."""
    if not ev.meta.get("mutually_exclusive") or ev.n < 3:
        return []
    rows = live_rows(ev, lead_h)
    if not len(rows):
        return []
    i = rows[-1]
    b, a = ev.bid[i], ev.ask[i]
    if np.isnan(b).all():
        return []
    mid = robust_mid(b, a)
    s = mid.sum()
    if s <= 0:
        return []
    return [{"event": ev.meta["event_ticker"], "mid": float(mid[j]), "fair": float(mid[j] / s),
             "spread": float((a[j] if not np.isnan(a[j]) else 1) - (b[j] if not np.isnan(b[j]) else 0)),
             "y": float(ev.legs[j]["result"] == "yes"), "overround": float(s - 1), "ts": int(ev.ts[i])}
            for j in range(ev.n)]


# --------------------------------------------------- 5: fade the event's tail
def tail_fade(ev: EventFrame, max_yes: float = 0.10, hours_before: float = 24.0, min_legs: int = 5,
              stake: float = 100.0, max_spread: float = 0.05) -> list[dict]:
    """Many-outcome events (tournaments, award races, temperature ranges) quote every
    outsider at a few cents, so the YES prices of an event add up to well over $1.
    Buy NO on every outsider (YES bid at least 1c, YES ask at most max_yes) at a fixed
    time before the scheduled end, and hold to settlement."""
    if not ev.meta.get("mutually_exclusive") or ev.n < min_legs:
        return []
    out = []
    for j, m in enumerate(ev.legs):
        t_dec = m["sched_close_ts"] - hours_before * HOUR
        ok = (ev.ts <= t_dec) & (ev.ts < m["close_ts"]) & (ev.ts >= m["open_ts"])
        if ev.fresh is not None:
            ok &= ev.fresh[:, j]
        rows = np.where(ok)[0]
        if not len(rows):
            continue
        i = rows[-1]
        if t_dec - ev.ts[i] > 6 * HOUR:
            continue  # no recent quote for this leg
        b, a = ev.bid[i, j], ev.ask[i, j]
        if np.isnan(b) or np.isnan(a) or a > max_yes or a - b > max_spread:
            continue
        px = float(1 - b)
        c = max(1, int(stake // px))
        fees = _fee(px, c, ev)
        won = m["result"] == "no"
        out.append(_trade("tail_fade", ev, ev.ts[i], px * c, fees, c * won, m["close_ts"],
                          ticker=m["ticker"], side="no", entry_price=px, legs=ev.n))
    return out


def price_calibration(evs: list[EventFrame], hours_before: float = 24.0, min_legs: int = 3,
                      edges=(0, .02, .05, .10, .20, .35, .50, .65, .80, .90, .95, .98, 1.0),
                      n_boot: int = 1000, seed: int = 5) -> list[dict]:
    """Implied probability (mid) vs realised YES frequency by price bucket, for legs
    of mutually exclusive events, with an event-clustered bootstrap CI."""
    rows = []
    for ev in evs:
        if not ev.meta.get("mutually_exclusive") or ev.n < min_legs:
            continue
        for j, m in enumerate(ev.legs):
            t_dec = m["sched_close_ts"] - hours_before * HOUR
            ok = (ev.ts <= t_dec) & (ev.ts < m["close_ts"])
            if ev.fresh is not None:
                ok &= ev.fresh[:, j]
            r = np.where(ok)[0]
            if not len(r) or t_dec - ev.ts[r[-1]] > 6 * HOUR:
                continue
            b, a = ev.bid[r[-1], j], ev.ask[r[-1], j]
            if np.isnan(b) and np.isnan(a):
                continue
            mid = float(robust_mid(np.array([b]), np.array([a]))[0])
            rows.append((ev.meta["event_ticker"], mid, float(m["result"] == "yes")))
    out = []
    rng = np.random.default_rng(seed)
    for lo, hi in zip(edges[:-1], edges[1:]):
        sub = [r for r in rows if lo <= r[1] < hi]
        if len(sub) < 10:
            continue
        by_ev: dict[str, list] = {}
        for e, p, y in sub:
            by_ev.setdefault(e, []).append((p, y))
        groups = list(by_ev.values())
        ys = np.array([sum(y for _, y in g) for g in groups])
        ks = np.array([len(g) for g in groups])
        idx = rng.integers(0, len(groups), size=(n_boot, len(groups)))
        freq = ys[idx].sum(1) / ks[idx].sum(1)
        out.append({"bucket": f"{lo:.2f}-{hi:.2f}", "legs": len(sub), "events": len(groups),
                    "avg_price": float(np.mean([p for _, p, _ in sub])),
                    "freq": float(ys.sum() / ks.sum()),
                    "freq_ci": [float(np.percentile(freq, 2.5)), float(np.percentile(freq, 97.5))]})
    return out


# ---------------------------------------- 6: back the favourite of a multi-way event
def multiway_favourite(ev: EventFrame, hours_before: float = 24.0, band: tuple[float, float] = (0.45, 0.70),
                       min_legs: int = 3, max_legs: int = 3, stake: float = 100.0,
                       max_spread: float = 0.05) -> list[dict]:
    """Hypothesis from the calibration table: in 3-way events (mostly soccer
    home/draw/away) the favourite wins more often than its price says and the other
    legs are overpriced. At a fixed time before the scheduled end, buy YES on the
    leg with the highest mid if its ask is inside `band`; hold to settlement."""
    if not ev.meta.get("mutually_exclusive") or not (min_legs <= ev.n <= max_legs):
        return []
    sched = min(m["sched_close_ts"] for m in ev.legs)
    t_dec = sched - hours_before * HOUR
    rows = [i for i in live_rows(ev) if ev.ts[i] <= t_dec]
    if not rows or t_dec - ev.ts[rows[-1]] > 6 * HOUR:
        return []
    i = rows[-1]
    mid = robust_mid(ev.bid[i], ev.ask[i])
    j = int(np.argmax(mid))
    a, b = ev.ask[i, j], ev.bid[i, j]
    if np.isnan(a) or np.isnan(b) or a - b > max_spread or not band[0] <= a <= band[1]:
        return []
    c = max(1, int(stake // a))
    fees = _fee(float(a), c, ev)
    won = ev.legs[j]["result"] == "yes"
    return [_trade("multiway_fav", ev, ev.ts[i], float(a) * c, fees, c * won, ev.legs[j]["close_ts"],
                   ticker=ev.legs[j]["ticker"], side="yes", entry_price=float(a), legs=ev.n)]


def frames_from_market_sample(markets_csv: str, candles_csv: str, legs: int, me_series: set[str]) -> list[EventFrame]:
    """Rebuild whole events from a per-market sample (data/markets.csv + candles.csv
    format) where every leg of the event was sampled. Only events in series known to be
    mutually exclusive with exactly `legs` legs are kept. Hourly candles end on the hour,
    so legs share timestamps."""
    import pandas as pd
    mk = pd.read_csv(markets_csv, keep_default_na=False)
    mk = mk[mk["series_ticker"].isin(me_series)]
    sizes = mk.groupby("event_ticker")["ticker"].transform("size")
    mk = mk[sizes == legs]
    cd = pd.read_csv(candles_csv)
    cd = cd[cd["ticker"].isin(set(mk["ticker"]))]
    by_t = {t: g for t, g in cd.groupby("ticker")}
    frames = []
    for ev_t, g in mk.groupby("event_ticker"):
        g = g.sort_values("ticker")
        if any(t not in by_t for t in g["ticker"]):
            continue
        ts = sorted(set().union(*[set(by_t[t]["ts"].astype(int)) for t in g["ticker"]]))
        idx = {t: i for i, t in enumerate(ts)}
        T, L = len(ts), len(g)
        bid, ask = np.full((T, L), np.nan), np.full((T, L), np.nan)
        fresh = np.zeros((T, L), bool)
        legs_meta = []
        for j, m in enumerate(g.to_dict("records")):
            c = by_t[m["ticker"]]
            ii = np.array([idx[int(x)] for x in c["ts"]])
            b, a = c["bid"].to_numpy(float), c["ask"].to_numpy(float)
            bid[ii, j] = np.where(b > 0, b, np.nan)
            ask[ii, j] = np.where(a < 1, a, np.nan)
            fresh[ii, j] = True
            legs_meta.append({"ticker": m["ticker"], "result": m["result"], "open_ts": int(m["open_ts"]),
                              "close_ts": int(m["close_ts"]), "sched_close_ts": int(m["sched_close_ts"]),
                              "strike_type": "", "floor_strike": None, "cap_strike": None,
                              "subtitle": m.get("subtitle", "")})
        first = g.iloc[0]
        fm = first.get("fee_multiplier")
        meta = {"event_ticker": ev_t, "series_ticker": first["series_ticker"], "title": first.get("title", ""),
                "category": first.get("category", "Other"), "mutually_exclusive": True,
                "fee_multiplier": float(fm) if fm not in ("", None) else 1.0}
        frames.append(EventFrame(meta, legs_meta, np.array(ts), bid, ask, np.zeros((T, L)), fresh))
    return frames
