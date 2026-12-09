"""Download settled Kalshi markets and their hourly candlesticks.

Usage:
    python -m kalshi_bt.fetch --max-markets 1500 --min-volume 2000 --series 250

Writes data/markets.csv and data/candles.csv. Read-only; public endpoints only.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any

from .client import KalshiClient

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


# ----------------------------------------------------------------- parsing
def to_ts(v: Any) -> int | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def num(v: Any) -> float | None:
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def price_field(obj: dict | None, name: str) -> float | None:
    """Read an OHLC field as dollars from any of Kalshi's schema variants.

    Live endpoints use `close_dollars` strings, historical uses `close` dollar
    strings, and older responses used integer cents in `close`.
    """
    if not obj:
        return None
    v = num(obj.get(f"{name}_dollars"))
    if v is not None:
        return v
    v = num(obj.get(name))
    if v is None:
        return None
    return v / 100.0 if v > 1.0 else v


def market_volume(m: dict) -> float:
    for k in ("volume_fp", "volume"):
        v = num(m.get(k))
        if v is not None:
            return v
    return 0.0


def series_of(m: dict) -> str:
    s = m.get("series_ticker")
    if s:
        return s
    return str(m.get("event_ticker", m.get("ticker", ""))).split("-")[0]


def parse_market(m: dict) -> dict | None:
    result = str(m.get("result", "")).lower()
    if result not in ("yes", "no"):
        return None  # voided / scalar / unresolved markets are skipped
    open_ts = to_ts(m.get("open_time"))
    close_ts = to_ts(m.get("close_time")) or to_ts(m.get("expiration_time"))
    if not open_ts or not close_ts or close_ts <= open_ts:
        return None
    # The scheduled end, known in advance. close_time is the *actual* close, which for
    # markets that can close early (an event happening, a game ending) is only known
    # after the fact, so strategies time their entries off this instead.
    sched = (to_ts(m.get("expected_expiration_time")) or to_ts(m.get("latest_expiration_time"))
             or close_ts)
    return {
        "ticker": m["ticker"],
        "event_ticker": m.get("event_ticker", ""),
        "series_ticker": series_of(m),
        "title": (m.get("title") or "").strip(),
        "subtitle": (m.get("yes_sub_title") or m.get("subtitle") or "").strip(),
        "open_ts": open_ts,
        "close_ts": close_ts,
        "sched_close_ts": max(sched, open_ts + 1),
        "result": result,
        "volume": market_volume(m),
    }


def parse_candle(ticker: str, c: dict) -> dict | None:
    ts = to_ts(c.get("end_period_ts"))
    bid = price_field(c.get("yes_bid"), "close")
    ask = price_field(c.get("yes_ask"), "close")
    if ts is None or bid is None or ask is None:
        return None
    price = c.get("price") or {}
    vol = num(c.get("volume_fp")) if c.get("volume_fp") is not None else num(c.get("volume"))
    oi = num(c.get("open_interest_fp")) if c.get("open_interest_fp") is not None else num(c.get("open_interest"))
    return {
        "ticker": ticker,
        "ts": ts,
        "bid": round(bid, 4),
        "ask": round(ask, 4),
        "last": price_field(price, "close"),
        "high": price_field(price, "high"),
        "low": price_field(price, "low"),
        "volume": vol or 0.0,
        "open_interest": oi or 0.0,
    }


# -------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--max-markets", type=int, default=1500, help="most-traded markets to keep")
    ap.add_argument("--min-volume", type=float, default=2000, help="minimum lifetime contracts traded")
    ap.add_argument("--series", type=int, default=250, help="most-traded series to scan")
    ap.add_argument("--pages", type=int, default=1, help="pages of 1,000 settled markets per series and source")
    ap.add_argument("--skip-frequency", default="fifteen_min,hourly",
                    help="series frequencies to skip (too short for hourly candles)")
    ap.add_argument("--max-days", type=float, default=60, help="only fetch the last N days of each market")
    ap.add_argument("--per-series", type=int, default=15, help="cap markets per series for diversity")
    ap.add_argument("--out", default=DATA_DIR)
    ap.add_argument("--rescan", action="store_true", help="ignore a saved market scan")
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    client = KalshiClient()

    cutoff = client.historical_cutoff()
    print(f"historical cutoff: {cutoff}", file=sys.stderr)

    # Kalshi now settles thousands of 15-minute and hourly markets a day, so a plain
    # scan of /markets only covers the last few hours. Instead pick the most-traded
    # series and pull settled markets from each, which spreads the sample across
    # categories and months.
    scan_path = os.path.join(args.out, "scan.json")
    if os.path.exists(scan_path) and not args.rescan:
        with open(scan_path, encoding="utf-8") as sf:
            markets = json.load(sf)
        print(f"reusing scan with {len(markets)} markets (pass --rescan to redo)", file=sys.stderr)
    else:
        markets = scan(client, args, scan_path)
    return fetch_candles(client, args, markets, cutoff)


def scan(client: KalshiClient, args, scan_path: str) -> list[dict]:
    skip_freq = set(args.skip_frequency.split(",")) if args.skip_frequency else set()
    all_series = [s for s in client.series_list() if s.get("frequency") not in skip_freq]
    all_series.sort(key=lambda s: -(num(s.get("volume_fp")) or num(s.get("volume")) or 0.0))
    chosen = all_series[: args.series]
    print(f"scanning {len(chosen)} most-traded series", file=sys.stderr)

    seen: dict[str, dict] = {}
    by_series: dict[str, list[dict]] = {}
    for i, sr in enumerate(chosen, 1):
        st = sr["ticker"]
        for source, it in (("live", client.settled_markets(max_pages=args.pages, series_ticker=st)),
                           ("historical", client.historical_markets(max_pages=args.pages, series_ticker=st))):
            for raw in it:
                m = parse_market(raw)
                if not m or m["volume"] < args.min_volume or m["ticker"] in seen:
                    continue
                m.update(source=source, series_ticker=st, category=sr.get("category") or "Other",
                         series_title=sr.get("title") or st, frequency=sr.get("frequency") or "",
                         fee_type=sr.get("fee_type") or "quadratic_with_maker_fees",
                         fee_multiplier=num(sr.get("fee_multiplier")) if sr.get("fee_multiplier") is not None else 1.0)
                seen[m["ticker"]] = m
                by_series.setdefault(st, []).append(m)
        if i % 25 == 0:
            print(f"  series {i}/{len(chosen)} ({len(seen)} qualifying markets)", file=sys.stderr)

    # Diversify: cap per series (most traded first), then keep the most traded overall.
    pool = [m for ms in by_series.values() for m in sorted(ms, key=lambda x: -x["volume"])[: args.per_series]]
    markets = sorted(pool, key=lambda x: -x["volume"])[: args.max_markets]
    with open(scan_path, "w", encoding="utf-8") as sf:
        json.dump(markets, sf)
    print(f"selected {len(markets)} markets across {len({m['series_ticker'] for m in markets})} series",
          file=sys.stderr)

    return markets


def fetch_candles(client: KalshiClient, args, markets: list[dict], cutoff) -> int:
    # Raw candles are cached line by line so an interrupted run can resume.
    cache_path = os.path.join(args.out, "candle_cache.jsonl")
    cache: dict[str, list] = {}
    if os.path.exists(cache_path):
        with open(cache_path, encoding="utf-8") as cf:
            for line in cf:
                try:
                    rec = json.loads(line)
                    cache[rec["ticker"]] = rec["candles"]
                except (ValueError, KeyError):
                    continue
        print(f"resuming with {len(cache)} cached markets", file=sys.stderr)

    candle_rows: list[dict] = []
    for i, m in enumerate(markets, 1):
        start = max(m["open_ts"], m["close_ts"] - int(args.max_days * 86400))
        if m["ticker"] in cache:
            raw = cache[m["ticker"]]
        else:
            raw = client.candlesticks(m["series_ticker"], m["ticker"], start, m["close_ts"],
                                      period=60, historical=m["source"] == "historical")
            with open(cache_path, "a", encoding="utf-8") as cf:
                cf.write(json.dumps({"ticker": m["ticker"], "candles": raw}) + "\n")
        rows = [r for r in (parse_candle(m["ticker"], c) for c in raw) if r]
        m["n_candles"] = len(rows)
        candle_rows.extend(rows)
        if i % 50 == 0:
            print(f"  candles {i}/{len(markets)} ({len(candle_rows)} rows)", file=sys.stderr)

    markets = [m for m in markets if m.get("n_candles", 0) >= 3]
    mfields = ["ticker", "event_ticker", "series_ticker", "series_title", "category", "title", "subtitle",
               "open_ts", "close_ts", "sched_close_ts", "result", "volume", "source", "n_candles", "frequency",
               "fee_type", "fee_multiplier"]
    with open(os.path.join(args.out, "markets.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=mfields, extrasaction="ignore")
        w.writeheader()
        w.writerows(markets)
    keep = {m["ticker"] for m in markets}
    cfields = ["ticker", "ts", "bid", "ask", "last", "high", "low", "volume", "open_interest"]
    with open(os.path.join(args.out, "candles.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cfields)
        w.writeheader()
        w.writerows(r for r in candle_rows if r["ticker"] in keep)
    meta = {"fetched_at": datetime.now(timezone.utc).isoformat(), "cutoff": cutoff,
            "markets": len(markets), "candles": sum(1 for r in candle_rows if r["ticker"] in keep)}
    with open(os.path.join(args.out, "fetch_meta.json"), "w") as f:
        json.dump(meta, f, indent=2)
    print(f"wrote {meta['markets']} markets and {meta['candles']} candles to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
