"""Extensive backtest of passive spread capture against the real trade tape.

Usage:
    python -m kalshi_bt.run_mm            # -> dashboard/data/mm_results.json

Needs data/markets.csv + candles.csv (kalshi_bt.fetch) and data/trades.csv +
trade_coverage.csv (kalshi_bt.trades).
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import engine
from .mm import MMParams, simulate
from .run_backtest import ROOT, load
from .strategies import SpreadCapture

BASE = MMParams()
FILL_MODELS = {
    "optimistic": ("Tape, optimistic", "Every print at or through our price fills us; no latency.",
                   dict(at_price_share=1.0, latency_s=0, both_sides=True)),
    "base": ("Tape, realistic", "Prints through our price fill us; half the size printed at our price does; 60s latency.",
             dict(at_price_share=0.5, latency_s=60, both_sides=True)),
    "strict": ("Tape, pessimistic", "Only takers hitting our side, strictly through our price; 5 min latency.",
               dict(at_price_share=0.0, latency_s=300, both_sides=False)),
}
VARIANTS = {
    "yes_only": ("YES book only", "The original design: bid on YES only.", dict(sides="yes")),
    "flatten24": ("Flatten after 24h", "Unsold inventory is sold as a taker after 24 hours instead of held to settlement.",
                  dict(flatten_hours=24)),
    "tight_band": ("Mid-priced only (20–80¢)", "Quote only when the book sits between 20¢ and 80¢.",
                   dict(band=(0.20, 0.80))),
    "near_close": ("Quote until 1h before close", "Keep quoting until an hour before the scheduled end.",
                   dict(stop_hours_before_close=1)),
}
GRID = {"min_spread": [0.02, 0.03, 0.04, 0.06], "edge": [0.01, 0.02, 0.03, 0.05]}


def load_trades(data_dir: str, tickers: set[str]):
    tr = pd.read_csv(os.path.join(data_dir, "trades.csv"))
    tr = tr[tr["ticker"].isin(tickers)]
    trades = {t: g.sort_values("ts").reset_index(drop=True) for t, g in tr.groupby("ticker")}
    with open(os.path.join(data_dir, "trade_coverage.json")) as f:
        coverage = json.load(f)
    trades = {t: trades.get(t, pd.DataFrame(columns=["ticker", "ts", "price", "count", "taker_side"]))
              for t in coverage if t in tickers}
    return trades, coverage


def summarize(trades: list[dict]) -> dict:
    m = engine.metrics(trades, "net")
    if not trades:
        return m
    g = engine.metrics(trades, "gross")
    w = np.array([t["contracts"] for t in trades], float)
    out = {k: m.get(k) for k in ("n", "events", "roi", "roi_ci", "total_pnl", "capital_deployed", "fees",
                                 "win_rate", "sharpe", "max_drawdown", "avg_hold_h", "worst", "best")}
    out["gross_roi"] = g.get("roi")
    out["gross_roi_ci"] = g.get("roi_ci")
    out["markets"] = len({t["ticker"] for t in trades})
    # Where the money comes from: the spread earned on contracts sold back, versus
    # the leftover inventory that was held to settlement (or flattened), versus fees.
    rt = sum(t["sold"] * (t["exit_price"] - t["entry_price"]) for t in trades)
    out["pnl_round_trips"] = round(rt, 2)
    out["pnl_inventory"] = round(sum(t["gross_pnl"] for t in trades) - rt, 2)
    out["pnl_fees"] = round(-sum(t["fees"] for t in trades), 2)
    out["fully_sold"] = float(np.mean([t["sold"] == t["contracts"] for t in trades]))
    out["avg_fill_frac"] = float(np.mean([t["fill_frac"] for t in trades]))
    for h in ("1h", "24h"):
        v = [(t[f"markout_{h}"], c) for t, c in zip(trades, w) if t[f"markout_{h}"] is not None]
        out[f"markout_{h}"] = float(sum(a * c for a, c in v) / sum(c for _, c in v)) if v else None
    return out


def split(trades: list[dict], split_ts: int):
    return [t for t in trades if t["quote_ts"] < split_ts], [t for t in trades if t["quote_ts"] >= split_ts]


def periods(trades: list[dict], split_ts: int) -> dict:
    is_, oos = split(trades, split_ts)
    return {"all": summarize(trades), "is": summarize(is_), "oos": summarize(oos)}


def bucketize(t: dict, field: str, liq_edges) -> str:
    if field == "spread":
        s = t["spread"]
        return "2¢" if s < 0.025 else "3¢" if s < 0.035 else "4–5¢" if s < 0.055 else "6–10¢" if s < 0.105 else ">10¢"
    if field == "hours_to_close":
        h = t["hours_to_close"]
        return "<12h" if h < 12 else "12–24h" if h < 24 else "1–3d" if h < 72 else "3–7d" if h < 168 else ">7d"
    if field == "liquidity":
        v = t["liq24"]
        return ("low" if v <= liq_edges[0] else "mid" if v <= liq_edges[1] else "high") + " 24h volume"
    if field == "price":
        p = t["entry_price"]
        return "5–20¢" if p < 0.2 else "20–40¢" if p < 0.4 else "40–60¢" if p < 0.6 else "60–80¢" if p < 0.8 else "80–95¢"
    if field == "quarter":
        d = datetime.fromtimestamp(t["quote_ts"], timezone.utc)
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    return str(t[field])


def breakdowns(trades: list[dict], split_ts: int, liq_edges) -> dict:
    out = {}
    for field in ("category", "spread", "hours_to_close", "liquidity", "price", "side", "quarter"):
        groups: dict[str, list[dict]] = defaultdict(list)
        for t in trades:
            groups[bucketize(t, field, liq_edges)].append(t)
        rows = []
        for k, ts in groups.items():
            is_, oos = split(ts, split_ts)
            a, i, o = summarize(ts), summarize(is_), summarize(oos)
            rows.append({"key": k, "n": a["n"], "roi": a.get("roi"), "roi_ci": a.get("roi_ci"),
                         "is_n": i["n"], "is_roi": i.get("roi"), "is_ci": i.get("roi_ci"),
                         "oos_n": o["n"], "oos_roi": o.get("roi"), "oos_ci": o.get("roi_ci"),
                         "markout_24h": a.get("markout_24h")})
        key = (lambda r: r["key"]) if field == "quarter" else (lambda r: -r["n"])
        out[field] = sorted(rows, key=key)
    return out


def walk_forward(grid_trades: dict[tuple, list[dict]], min_n: int = 100) -> dict:
    """Each quarter, pick the grid cell with the best ROI on all earlier quarters and
    trade it in that quarter. Only the chosen cells' next-quarter trades are scored."""
    qs = sorted({bucketize(t, "quarter", None) for ts in grid_trades.values() for t in ts})
    chosen, oos = [], []
    for q in qs:
        best, best_roi = None, -1e9
        for cell, ts in grid_trades.items():
            past = [t for t in ts if bucketize(t, "quarter", None) < q]
            if len(past) < min_n:
                continue
            r = sum(t["net_pnl"] for t in past) / sum(t["cost"] for t in past)
            if r > best_roi:
                best, best_roi = cell, r
        if best is None:
            continue
        now = [t for t in grid_trades[best] if bucketize(t, "quarter", None) == q]
        s = summarize(now)
        chosen.append({"quarter": q, "cell": dict(zip(GRID, best)), "past_roi": best_roi,
                       "n": s["n"], "roi": s.get("roi"), "roi_ci": s.get("roi_ci")})
        oos.extend(now)
    return {"quarters": chosen, "combined": summarize(oos)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", default=os.path.join(ROOT, "data"))
    ap.add_argument("--oos-frac", type=float, default=0.3)
    ap.add_argument("--out", default=os.path.join(ROOT, "dashboard", "data", "mm_results.json"))
    args = ap.parse_args(argv)

    markets, candles = load(args.data)
    trades, coverage = load_trades(args.data, {m["ticker"] for m in markets})
    markets = [m for m in markets if m["ticker"] in coverage]
    print(f"{len(markets)} markets with candles and trade tape", file=sys.stderr)
    closes = sorted(m["close_ts"] for m in markets)
    split_ts = int(np.quantile(closes, 1 - args.oos_frac))

    def run(**kw):
        return simulate(markets, candles, trades, coverage, BASE.with_(**kw))

    models = {}
    for key, (name, desc, kw) in FILL_MODELS.items():
        print(f"fill model {key} ...", file=sys.stderr)
        tr = run(**kw)
        models[key] = {"name": name, "description": desc, "metrics": periods(tr, split_ts), "_trades": tr}
    # The old candle model on the same markets, for comparison.
    cand = SpreadCapture("mm_spread", "", "", "", {"min_spread": 0.03, "edge": 0.03, "quote_hours": 6,
                                                   "stop_hours_before_close": 6})
    ct = engine.run_strategy(cand, markets, candles, 100.0)
    for t in ct:
        t["quote_ts"] = t["entry_ts"]
        t.update(contracts=t["contracts"], sold=t["contracts"] if t["exit_reason"] == "offer filled" else 0,
                 fill_frac=1.0, markout_1h=None, markout_24h=None)
    models["candle"] = {"name": "Hourly candles (old model)",
                        "description": "Fills whenever an hourly candle trades at or below the bid. YES only.",
                        "metrics": periods(ct, split_ts), "_trades": ct}

    base_kw = FILL_MODELS["base"][2]
    variants = {}
    for key, (name, desc, kw) in VARIANTS.items():
        print(f"variant {key} ...", file=sys.stderr)
        variants[key] = {"name": name, "description": desc, "metrics": periods(run(**base_kw, **kw), split_ts)}

    grid_trades = {}
    cells = []
    for ms, ed in itertools.product(GRID["min_spread"], GRID["edge"]):
        print(f"grid spread>={ms} edge={ed} ...", file=sys.stderr)
        tr = run(**base_kw, min_spread=ms, edge=ed)
        grid_trades[(ms, ed)] = tr
        p = periods(tr, split_ts)
        cells.append({"min_spread": ms, "edge": ed,
                      **{f"{k}_{f}": p[k].get(f) for k in ("is", "oos") for f in ("n", "roi", "roi_ci")}})

    base_tr = models["base"]["_trades"]
    liq = sorted(t["liq24"] for t in base_tr)
    liq_edges = (liq[len(liq) // 3], liq[2 * len(liq) // 3]) if liq else (0, 0)
    res = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data": {"markets": len(markets), "events": len({m["event_ticker"] for m in markets}),
                 "series": len({m["series_ticker"] for m in markets}),
                 "trades_on_tape": int(sum(len(v) for v in trades.values())),
                 "first_close": closes[0], "last_close": closes[-1], "split_ts": split_ts,
                 "is_markets": sum(c < split_ts for c in closes), "oos_markets": sum(c >= split_ts for c in closes),
                 "liq_edges": liq_edges},
        "params": {k: (list(v) if isinstance(v, tuple) else v) for k, v in BASE.__dict__.items()},
        "fill_models": {k: {kk: vv for kk, vv in v.items() if kk != "_trades"} for k, v in models.items()},
        "variants": variants,
        "grid": {"x": "min_spread", "y": "edge", "x_values": GRID["min_spread"], "y_values": GRID["edge"],
                 "cells": cells},
        "walk_forward": walk_forward(grid_trades),
        "breakdowns": {k: breakdowns(models[k]["_trades"], split_ts, liq_edges) for k in ("base", "strict")},
        "equity": {k: _equity(models[k]["_trades"]) for k in models},
        "trades": sorted(({k: t[k] for k in ("ticker", "category", "side", "quote_ts", "entry_ts", "exit_ts",
                                             "spread", "entry_price", "exit_price", "contracts", "sold",
                                             "net_pnl", "ret", "exit_reason", "hours_to_close",
                                             "markout_24h")} for t in base_tr), key=lambda t: t["quote_ts"]),
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(res, f, separators=(",", ":"), default=_json)
    print(f"wrote {args.out}", file=sys.stderr)
    for k, v in models.items():
        a, i, o = (v["metrics"][p] for p in ("all", "is", "oos"))
        print(f"{k:11s} n={a['n']:6d} all={_pct(a)} is={_pct(i)} oos={_pct(o)}", file=sys.stderr)
    return 0


def _equity(trades: list[dict]) -> list[list]:
    by_day: dict[str, float] = defaultdict(float)
    for t in trades:
        by_day[datetime.fromtimestamp(t["exit_ts"], timezone.utc).strftime("%Y-%m-%d")] += t["net_pnl"]
    cum, out = 0.0, []
    for d in sorted(by_day):
        cum += by_day[d]
        out.append([d, round(cum, 2)])
    return out


def _pct(m: dict) -> str:
    if not m.get("n"):
        return "n/a"
    ci = m.get("roi_ci") or [None, None]
    f = lambda x: "?" if x is None else f"{x * 100:+.1f}%"
    return f"{f(m['roi'])} [{f(ci[0])}, {f(ci[1])}] (n={m['n']})"


def _json(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    raise TypeError(type(o))


if __name__ == "__main__":
    raise SystemExit(main())
