"""Download the public trade tape for sampled markets.

Usage:
    python -m kalshi_bt.trades [--max-pages 40]

Reads data/markets.csv and candles.csv (from kalshi_bt.fetch) and writes
data/trades.csv with one row per trade: ticker, ts, yes price, contracts and which
side the taker was on. The tape is what lets the market-making backtest decide
whether a resting order would really have filled.

Busy markets print hundreds of thousands of trades, and Kalshi's rate limit is
tight, so only the stretches the market maker could act in are downloaded: from
each hourly candle where the spread is at least --min-spread (and the book is
inside the price band, before the scheduled close) to --window-hours later.
data/trade_coverage.json lists the covered intervals per market; the backtest
only places orders whose whole life falls inside one. Raw pages are cached in
data/trade_cache.jsonl, so an interrupted run resumes. Read-only; public
endpoints only.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime

import pandas as pd

from .client import KalshiClient
from .fetch import DATA_DIR, num, to_ts


def parse_trade(t: dict) -> tuple[int, float, float, str] | None:
    ts = to_ts(t.get("created_time"))
    p = num(t.get("yes_price_dollars"))
    if p is None:
        p = num(t.get("yes_price"))
        if p is not None and p > 1:
            p /= 100.0
    c = num(t.get("count_fp"))
    if c is None:
        c = num(t.get("count"))
    side = str(t.get("taker_side") or "").lower()
    if ts is None or p is None or not c or side not in ("yes", "no"):
        return None
    return ts, round(p, 4), c, side


def windows(c: pd.DataFrame, sched_close: int, close: int, min_spread: float, band: tuple[float, float],
            stop_h: float, window_h: float) -> list[list[int]]:
    """Merged [start, end] intervals in which a quote could be placed and worked."""
    ok = ((c["ask"] - c["bid"] >= min_spread - 1e-9) & (c["bid"] >= band[0]) & (c["ask"] <= band[1])
          & (c["ts"] < sched_close - int(stop_h * 3600)) & (c["ts"] < close))
    out: list[list[int]] = []
    for ts in c.loc[ok, "ts"].astype(int):
        lo, hi = ts, min(close, ts + int(window_h * 3600))
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


def fetch_interval(client: KalshiClient, ticker: str, lo: int, hi: int, cutoff: int,
                   max_pages: int) -> tuple[list, list[int]]:
    """Trades in [lo, hi] (live and/or historical tape) and the span fully covered.

    Pages come newest first, so if the cap is hit the covered span starts at the
    oldest trade fetched."""
    rows: list[tuple[int, float, float, str]] = []
    covered_lo = lo
    parts = []
    if hi > cutoff:
        parts.append(("markets/trades", max(lo, cutoff), hi))
    if lo < cutoff:
        parts.append(("historical/trades", lo, min(hi, cutoff)))
    for path, a, b in parts:
        params = {"ticker": ticker, "limit": 1000, "min_ts": a, "max_ts": b}
        pages = 0
        while True:
            data = client.get(path, params)
            pages += 1
            for t in data.get("trades", []) or []:
                r = parse_trade(t)
                if r:
                    rows.append(r)
            cur = data.get("cursor")
            if not cur:
                break
            if pages >= max_pages:
                covered_lo = max(covered_lo, min((r[0] for r in rows), default=b))
                return rows, [covered_lo, hi]
            params["cursor"] = cur
    return rows, [covered_lo, hi]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=DATA_DIR)
    ap.add_argument("--markets", default=None, help="markets CSV (default data/markets.csv)")
    ap.add_argument("--min-spread", type=float, default=0.02, help="narrowest spread the backtest quotes into")
    ap.add_argument("--window-hours", type=float, default=56,
                    help="tape kept after each quotable candle (6h quote + 48h offer + slack)")
    ap.add_argument("--max-pages", type=int, default=20, help="pages of 1,000 trades per interval")
    ap.add_argument("--cached-only", action="store_true")
    args = ap.parse_args(argv)

    client = KalshiClient()
    cutoff_raw = client.historical_cutoff().get("trades_created_ts")
    cutoff = to_ts(cutoff_raw) or int(datetime.now().timestamp())
    print(f"trade archive cutoff: {cutoff_raw}", file=sys.stderr)

    with open(args.markets or os.path.join(args.data, "markets.csv"), newline="", encoding="utf-8") as f:
        markets = list(csv.DictReader(f))

    cache_path = os.path.join(args.data, "trade_cache.jsonl")
    cache: dict[str, dict] = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as cf:
            for line in cf:
                try:
                    rec = json.loads(line)
                    cache[rec["ticker"]] = rec
                except (ValueError, KeyError):
                    continue
        print(f"resuming with {len(cache)} cached markets", file=sys.stderr)

    candles = pd.read_csv(os.path.join(args.data, "candles.csv"), usecols=["ticker", "ts", "bid", "ask"])
    by_t = {t: g.sort_values("ts") for t, g in candles.groupby("ticker")}

    out_rows, coverage, calls0 = 0, {}, 0
    with open(os.path.join(args.data, "trades.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["ticker", "ts", "price", "count", "taker_side"])
        for i, m in enumerate(markets, 1):
            tk = m["ticker"]
            rec = cache.get(tk)
            if rec is None:
                c = by_t.get(tk)
                if c is None:
                    continue
                close = int(float(m["close_ts"]))
                sched = int(float(m.get("sched_close_ts") or close))
                wins = windows(c, sched, close, args.min_spread, (0.05, 0.95), 1.0, args.window_hours)
                if args.cached_only and wins:
                    continue
                rows, cov = [], []
                for lo, hi in wins:
                    r, span = fetch_interval(client, tk, lo, hi, cutoff, args.max_pages)
                    rows.extend(r)
                    cov.append(span)
                rec = {"ticker": tk, "intervals": cov, "trades": rows}
                with open(cache_path, "a", encoding="utf-8") as cf:
                    cf.write(json.dumps(rec) + "\n")
            cov = rec["intervals"] if "intervals" in rec else [[rec["from_ts"], rec["to_ts"]]]
            coverage[tk] = cov
            for ts, p, c_, side in sorted(map(tuple, rec["trades"])):
                w.writerow([tk, ts, p, c_, side])
                out_rows += 1
            if i % 100 == 0:
                print(f"  trades {i}/{len(markets)} ({out_rows} rows, {client.calls} calls, "
                      f"{client.throttled} throttled)", file=sys.stderr)
    with open(os.path.join(args.data, "trade_coverage.json"), "w") as f:
        json.dump(coverage, f)
    print(f"wrote {out_rows} trades for {len(coverage)} markets", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
