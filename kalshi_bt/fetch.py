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
import hashlib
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
    ap.add_argument("--max-markets", type=int, default=2000, help="markets to sample")
    ap.add_argument("--min-volume", type=float, default=10000, help="minimum contracts traded per event")
    ap.add_argument("--per-event", type=int, default=6, help="markets sampled at random per event")
    ap.add_argument("--seed", type=int, default=7, help="sampling seed")
    ap.add_argument("--series", type=int, default=250, help="most-traded series to scan")
    ap.add_argument("--pages", type=int, default=1, help="pages of 1,000 settled markets per series and source")
    ap.add_argument("--skip-frequency", default="fifteen_min,hourly",
                    help="series frequencies to skip (too short for hourly candles)")
    ap.add_argument("--max-days", type=float, default=60, help="only fetch the last N days of each market")
    ap.add_argument("--per-series", type=int, default=12, help="approximate cap on markets per series")
    ap.add_argument("--out", default=DATA_DIR)
    ap.add_argument("--rescan", action="store_true", help="ignore a saved market scan")
    ap.add_argument("--also", nargs="*", default=[],
                    help="CSV files of earlier samples (ticker column) to include as well")
    ap.add_argument("--cached-only", action="store_true",
                    help="skip markets whose candles aren't cached yet (e.g. when rate-limited)")
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    client = KalshiClient()

    cutoff = client.historical_cutoff()
    print(f"historical cutoff: {cutoff}", file=sys.stderr)

    # Kalshi now settles thousands of 15-minute and hourly markets a day, so a plain
    # scan of /markets only covers the last few hours. Instead pick the most-traded
    # series and pull settled markets from each, which spreads the sample across
    # categories and months.
    scan_path = os.path.join(args.out, "scan_pool.json")
    if os.path.exists(scan_path) and not args.rescan:
        with open(scan_path, encoding="utf-8") as sf:
            pool = json.load(sf)
        print(f"reusing scan of {len(pool)} markets (pass --rescan to redo)", file=sys.stderr)
    else:
        pool = scan(client, args, scan_path)
    markets = select(pool, args)
    if args.also:
        # Union with earlier samples (also chosen without regard to outcome) so their
        # cached candles keep counting.
        by_ticker = {m["ticker"]: m for m in pool}
        have = {m["ticker"] for m in markets}
        for path in args.also:
            with open(path, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    m = by_ticker.get(row["ticker"])
                    if m and m["ticker"] not in have:
                        markets.append(m)
                        have.add(m["ticker"])
        print(f"{len(markets)} markets after adding earlier samples", file=sys.stderr)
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
                # No per-market volume filter: lifetime volume depends on the outcome
                # (winners and upsets attract trading), so filtering on it biases results.
                if not m or m["ticker"] in seen:
                    continue
                m.update(source=source, series_ticker=st, category=sr.get("category") or "Other",
                         series_title=sr.get("title") or st, frequency=sr.get("frequency") or "",
                         fee_type=sr.get("fee_type") or "quadratic_with_maker_fees",
                         fee_multiplier=num(sr.get("fee_multiplier")) if sr.get("fee_multiplier") is not None else 1.0)
                seen[m["ticker"]] = m
                by_series.setdefault(st, []).append(m)
        if i % 25 == 0:
            print(f"  series {i}/{len(chosen)} ({len(seen)} qualifying markets)", file=sys.stderr)

    pool = [m for ms in by_series.values() for m in ms]
    with open(scan_path, "w", encoding="utf-8") as sf:
        json.dump(pool, sf)
    print(f"scanned {len(pool)} settled markets", file=sys.stderr)
    return pool


def _key(seed: int, *parts: str) -> str:
    return hashlib.sha256("|".join([str(seed), *parts]).encode()).hexdigest()


def select(pool: list[dict], args) -> list[dict]:
    """Pick markets without looking at anything that depends on the outcome.

    Whole events are sampled at random within each series (events must have
    traded at least --min-volume contracts in total, so dead events drop out),
    and within an event markets are sampled at random rather than by volume.
    Picking the most-traded markets instead skews the sample towards winners
    and upsets, because those are the markets people pile into.

    Every random choice is a hash of the seed and the ticker, so samples are
    nested: raising --per-series or --max-markets only adds markets, and
    candles already cached for a smaller sample are reused.
    """
    events: dict[tuple[str, str], list[dict]] = {}
    for m in pool:
        events.setdefault((m["series_ticker"], m["event_ticker"]), []).append(m)
    by_series: dict[str, list[tuple[str, list[dict]]]] = {}
    for (st, ev), ms in events.items():
        if sum(x["volume"] for x in ms) < args.min_volume:
            continue
        ms = sorted(ms, key=lambda x: _key(args.seed, x["ticker"]))[: args.per_event]
        by_series.setdefault(st, []).append((_key(args.seed, ev), ms))
    picked: list[tuple[str, list[dict]]] = []
    for st, evs in by_series.items():
        n = 0
        for k, ms in sorted(evs, key=lambda e: e[0]):
            if n >= args.per_series:
                break
            picked.append((k, ms))
            n += len(ms)
    markets: list[dict] = []
    for _, ms in sorted(picked, key=lambda e: e[0]):
        if len(markets) + len(ms) > args.max_markets:
            continue
        markets.extend(ms)
    print(f"selected {len(markets)} markets in {len({m['event_ticker'] for m in markets})} events across "
          f"{len({m['series_ticker'] for m in markets})} series", file=sys.stderr)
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
        elif args.cached_only:
            continue  # selection order is random, so the uncached rest are a random subset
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
