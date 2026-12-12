"""Download whole settled events (every market in the event) with synchronous hourly
candles, for cross-market strategies.

Usage:
    python -m kalshi_bt.fetch_events --series 300 --events 1200

Uses Kalshi's event-candlestick endpoint, which returns hourly candles for all of an
event's markets in one call (so legs share timestamps). That endpoint only serves
events settled after the historical cutoff, so this data covers roughly the last two
months. Events are sampled at random within each series (never by volume).

Writes data/events/events.json (event + market metadata) and
data/events/event_candles.jsonl (raw candles, one event per line, resumable).
Read-only; public endpoints only.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys

from .client import KalshiClient
from .fetch import DATA_DIR, num, to_ts

OUT_DIR = os.path.join(DATA_DIR, "events")


def market_meta(m: dict) -> dict | None:
    result = str(m.get("result", "")).lower()
    if result not in ("yes", "no"):
        return None
    open_ts, close_ts = to_ts(m.get("open_time")), to_ts(m.get("close_time"))
    if not open_ts or not close_ts or close_ts <= open_ts:
        return None
    sched = to_ts(m.get("expected_expiration_time")) or to_ts(m.get("latest_expiration_time")) or close_ts
    return {
        "ticker": m["ticker"],
        "subtitle": (m.get("yes_sub_title") or m.get("subtitle") or "").strip(),
        "open_ts": open_ts, "close_ts": close_ts, "sched_close_ts": max(sched, open_ts + 1),
        "result": result, "volume": num(m.get("volume_fp")) or num(m.get("volume")) or 0.0,
        "strike_type": m.get("strike_type") or "",
        "floor_strike": num(m.get("floor_strike")), "cap_strike": num(m.get("cap_strike")),
    }


def scan(client: KalshiClient, args) -> list[dict]:
    skip = set(args.skip_frequency.split(","))
    series = [s for s in client.series_list() if s.get("frequency") not in skip]
    series.sort(key=lambda s: -(num(s.get("volume_fp")) or num(s.get("volume")) or 0.0))
    events: list[dict] = []
    for i, sr in enumerate(series[: args.series], 1):
        data = client.get("events", {"status": "settled", "series_ticker": sr["ticker"], "limit": 200,
                                     "with_nested_markets": "true"})
        for ev in data.get("events", []) or []:
            mks = [x for x in (market_meta(m) for m in ev.get("markets") or []) if x]
            if len(mks) < 2:
                continue  # cross-market strategies need at least two legs
            events.append({
                "event_ticker": ev["event_ticker"], "series_ticker": sr["ticker"],
                "title": ev.get("title") or "", "category": sr.get("category") or "Other",
                "mutually_exclusive": bool(ev.get("mutually_exclusive")),
                "fee_type": sr.get("fee_type") or "quadratic_with_maker_fees",
                "fee_multiplier": num(sr.get("fee_multiplier")) if sr.get("fee_multiplier") is not None else 1.0,
                "markets": mks,
            })
        if i % 25 == 0:
            print(f"  series {i}: {len(events)} multi-leg events", file=sys.stderr)
    return events


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--series", type=int, default=300, help="most-traded series to scan")
    ap.add_argument("--events", type=int, default=1200, help="events to fetch candles for")
    ap.add_argument("--per-series", type=int, default=8, help="max events sampled per series")
    ap.add_argument("--max-days", type=float, default=14, help="candle history per event (days before close)")
    ap.add_argument("--max-legs", type=int, default=60, help="skip events with more legs than this")
    ap.add_argument("--skip-frequency", default="fifteen_min,hourly")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--rescan", action="store_true")
    ap.add_argument("--legs", type=int, default=0, help="only events with exactly this many legs")
    ap.add_argument("--me-only", action="store_true", help="only mutually exclusive events")
    ap.add_argument("--out-name", default="", help="write to data/events/<name>/ (a fresh sample)")
    ap.add_argument("--exclude", default="", help="events.json whose events must not be reused")
    args = ap.parse_args(argv)

    out_dir = os.path.join(OUT_DIR, args.out_name) if args.out_name else OUT_DIR
    os.makedirs(out_dir, exist_ok=True)
    client = KalshiClient()
    cutoff_ts = to_ts(client.historical_cutoff().get("market_settled_ts")) or 0

    scan_path = os.path.join(OUT_DIR, "event_scan.json")
    if os.path.exists(scan_path) and not args.rescan:
        pool = json.load(open(scan_path))
    else:
        pool = scan(client, args)
        json.dump(pool, open(scan_path, "w"))
    pool = [e for e in pool if min(m["close_ts"] for m in e["markets"]) > cutoff_ts
            and len(e["markets"]) <= args.max_legs]
    if args.legs:
        pool = [e for e in pool if len(e["markets"]) == args.legs]
    if args.me_only:
        pool = [e for e in pool if e["mutually_exclusive"]]
    if args.exclude:
        used = {e["event_ticker"] for e in json.load(open(args.exclude))}
        pool = [e for e in pool if e["event_ticker"] not in used]
    print(f"{len(pool)} multi-leg events settled after the cutoff", file=sys.stderr)

    # random events per series, then a random interleave across series
    rng = random.Random(args.seed)
    by_series: dict[str, list[dict]] = {}
    for e in sorted(pool, key=lambda e: e["event_ticker"]):
        by_series.setdefault(e["series_ticker"], []).append(e)
    picked = []
    for st in sorted(by_series):
        evs = by_series[st][:]
        rng.shuffle(evs)
        picked.extend(evs[: args.per_series])
    rng.shuffle(picked)
    picked = picked[: args.events]

    json.dump(picked, open(os.path.join(out_dir, "events.json"), "w"))
    cache_path = os.path.join(out_dir, "event_candles.jsonl")
    done = set()
    if os.path.exists(cache_path):
        for line in open(cache_path):
            try:
                done.add(json.loads(line)["event_ticker"])
            except (ValueError, KeyError):
                pass
    print(f"fetching candles for {len(picked)} events ({len(done & {e['event_ticker'] for e in picked})} cached)",
          file=sys.stderr)
    for i, e in enumerate(picked, 1):
        if e["event_ticker"] in done:
            continue
        end = max(m["close_ts"] for m in e["markets"])
        start = max(min(m["open_ts"] for m in e["markets"]), end - int(args.max_days * 86400))
        data = client.get(f"series/{e['series_ticker']}/events/{e['event_ticker']}/candlesticks",
                          {"start_ts": start, "end_ts": end, "period_interval": 60})
        rec = {"event_ticker": e["event_ticker"], "market_tickers": data.get("market_tickers") or [],
               "candles": data.get("market_candlesticks") or []}
        with open(cache_path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        if i % 50 == 0:
            print(f"  {i}/{len(picked)} events, {client.calls} calls, {client.throttled} throttled",
                  file=sys.stderr)
    print("done", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
