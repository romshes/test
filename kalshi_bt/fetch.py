"""Download settled Kalshi markets and their hourly candlesticks.

Usage:
    python -m kalshi_bt.fetch --max-markets 1500 --min-volume 5000

Writes data/markets.csv and data/candles.csv. Read-only; public endpoints only.
"""
from __future__ import annotations

import argparse
import csv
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
    return {
        "ticker": m["ticker"],
        "event_ticker": m.get("event_ticker", ""),
        "series_ticker": series_of(m),
        "title": (m.get("title") or "").strip(),
        "subtitle": (m.get("yes_sub_title") or m.get("subtitle") or "").strip(),
        "open_ts": open_ts,
        "close_ts": close_ts,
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
    ap.add_argument("--pages", type=int, default=25, help="pages of 1,000 markets per source to scan")
    ap.add_argument("--max-days", type=float, default=60, help="only fetch the last N days of each market")
    ap.add_argument("--per-series", type=int, default=60, help="cap markets per series for diversity")
    ap.add_argument("--out", default=DATA_DIR)
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    client = KalshiClient()

    cutoff = client.historical_cutoff()
    print(f"historical cutoff: {cutoff}", file=sys.stderr)

    seen: dict[str, dict] = {}
    for source, it in (("live", client.settled_markets(max_pages=args.pages)),
                       ("historical", client.historical_markets(max_pages=args.pages))):
        n = 0
        for raw in it:
            m = parse_market(raw)
            if not m or m["volume"] < args.min_volume or m["ticker"] in seen:
                continue
            m["source"] = source
            seen[m["ticker"]] = m
            n += 1
        print(f"{source}: {n} qualifying markets", file=sys.stderr)

    # Diversify: cap per series, then keep the most traded.
    by_series: dict[str, list[dict]] = {}
    for m in sorted(seen.values(), key=lambda x: -x["volume"]):
        by_series.setdefault(m["series_ticker"], []).append(m)
    pool = [m for ms in by_series.values() for m in ms[: args.per_series]]
    markets = sorted(pool, key=lambda x: -x["volume"])[: args.max_markets]
    print(f"selected {len(markets)} markets across {len({m['series_ticker'] for m in markets})} series",
          file=sys.stderr)

    # Series metadata (category) for breakdowns.
    cats: dict[str, tuple[str, str]] = {}
    for s in sorted({m["series_ticker"] for m in markets}):
        info = client.series(s)
        cats[s] = (info.get("category") or "Other", info.get("title") or s)
    for m in markets:
        m["category"], m["series_title"] = cats.get(m["series_ticker"], ("Other", m["series_ticker"]))

    candle_rows: list[dict] = []
    for i, m in enumerate(markets, 1):
        start = max(m["open_ts"], m["close_ts"] - int(args.max_days * 86400))
        raw = client.candlesticks(m["series_ticker"], m["ticker"], start, m["close_ts"],
                                  period=60, historical=m["source"] == "historical")
        rows = [r for r in (parse_candle(m["ticker"], c) for c in raw) if r]
        m["n_candles"] = len(rows)
        candle_rows.extend(rows)
        if i % 50 == 0:
            print(f"  candles {i}/{len(markets)} ({len(candle_rows)} rows)", file=sys.stderr)

    markets = [m for m in markets if m.get("n_candles", 0) >= 3]
    mfields = ["ticker", "event_ticker", "series_ticker", "series_title", "category", "title", "subtitle",
               "open_ts", "close_ts", "result", "volume", "source", "n_candles"]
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
        import json
        json.dump(meta, f, indent=2)
    print(f"wrote {meta['markets']} markets and {meta['candles']} candles to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
