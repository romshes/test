"""Run every strategy on the downloaded data and write dashboard/data/results.json.

Usage:
    python -m kalshi_bt.run_backtest [--stake 100] [--oos-frac 0.3]
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import engine
from .fees import MAKER_RATE, TAKER_RATE
from .strategies import SWEEPS, default_strategies

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(data_dir: str):
    mk = pd.read_csv(os.path.join(data_dir, "markets.csv"), keep_default_na=False)
    cd = pd.read_csv(os.path.join(data_dir, "candles.csv"))
    mk["open_ts"] = mk["open_ts"].astype(int)
    mk["close_ts"] = mk["close_ts"].astype(int)
    markets = mk.to_dict("records")
    for m in markets:
        m["category"] = m.get("category") or "Other"
    return markets, engine.prepare_candles(cd)


def run(markets, candles, stake: float, oos_frac: float, max_log: int = 25_000) -> dict:
    markets = sorted(markets, key=lambda m: m["close_ts"])
    split_ts = int(np.quantile([m["close_ts"] for m in markets], 1 - oos_frac))
    is_mk = [m for m in markets if m["close_ts"] < split_ts]
    oos_mk = [m for m in markets if m["close_ts"] >= split_ts]

    strategies = default_strategies()
    all_trades: dict[str, list[dict]] = {}
    for s in strategies:
        print(f"running {s.key} ...", file=sys.stderr)
        all_trades[s.key] = engine.run_strategy(s, markets, candles, stake)

    flat = [t for ts in all_trades.values() for t in ts]
    if flat:
        d0 = pd.to_datetime(min(t["exit_ts"] for t in flat), unit="s", utc=True).floor("D")
        d1 = pd.to_datetime(max(t["exit_ts"] for t in flat), unit="s", utc=True).floor("D")
        dates = pd.date_range(d0, d1, freq="D")
    else:
        dates = pd.DatetimeIndex([])

    out_strats = []
    for s in strategies:
        tr = all_trades[s.key]
        tr_is = [t for t in tr if t["exit_ts"] < split_ts and t["entry_ts"] < split_ts]
        tr_oos = [t for t in tr if t["entry_ts"] >= split_ts or t["exit_ts"] >= split_ts]
        out_strats.append({
            "key": s.key, "name": s.name, "family": s.family, "description": s.description,
            "params": {k: (list(v) if isinstance(v, tuple) else v) for k, v in s.params.items()},
            "metrics": {
                period: {mode: engine.metrics(sub, mode) for mode in ("net", "gross")}
                for period, sub in (("all", tr), ("is", tr_is), ("oos", tr_oos))
            },
            "equity": {mode: engine.equity_curve(tr, mode, dates) for mode in ("net", "gross")},
            "by_category": engine.breakdown(tr, "category"),
            "by_side": engine.breakdown(tr, "side"),
            "by_exit": engine.breakdown(tr, "exit_reason"),
            "by_price": engine.price_buckets(tr),
            "histogram": {"net": engine.histogram(tr, "ret"), "gross": engine.histogram(tr, "gross_ret")},
            "monthly": engine.monthly(tr),
        })

    sweeps = {}
    base = {s.key: s for s in strategies}
    for key, grid in SWEEPS.items():
        (p1, v1), (p2, v2) = list(grid.items())
        cells = []
        for a, b in itertools.product(v1, v2):
            strat = base[key].with_params(**{p1: a, p2: b})
            if key == "flb_fav":
                strat = strat.with_params(max_price=0.97)
            r_is = engine.metrics(engine.run_strategy(strat, is_mk, candles, stake))
            r_oos = engine.metrics(engine.run_strategy(strat, oos_mk, candles, stake))
            cells.append({p1: a, p2: b,
                          "is_roi": r_is.get("roi"), "is_n": r_is["n"],
                          "oos_roi": r_oos.get("roi"), "oos_n": r_oos["n"]})
        eligible = [c for c in cells if c["is_n"] >= 30 and c["is_roi"] is not None]
        best = max(eligible, key=lambda c: c["is_roi"]) if eligible else None
        sweeps[key] = {"x": p1, "y": p2, "x_values": v1, "y_values": v2, "cells": cells, "best_is": best}
        print(f"sweep {key}: best IS {best}", file=sys.stderr)

    log = sorted(flat, key=lambda t: t["entry_ts"])
    truncated = len(log) > max_log
    if truncated:
        rng = np.random.default_rng(0)
        keep = set(rng.choice(len(log), size=max_log, replace=False).tolist())
        log = [t for i, t in enumerate(log) if i in keep]

    cats: dict[str, int] = {}
    for m in markets:
        cats[m["category"]] = cats.get(m["category"], 0) + 1

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config": {"stake": stake, "bankroll": 10_000, "oos_frac": oos_frac, "split_ts": split_ts,
                   "taker_rate": TAKER_RATE, "maker_rate": MAKER_RATE},
        "data": {
            "markets": len(markets),
            "candles": int(sum(len(v) for v in candles.values())),
            "series": len({m["series_ticker"] for m in markets}),
            "events": len({m["event_ticker"] for m in markets}),
            "first_close": int(markets[0]["close_ts"]) if markets else None,
            "last_close": int(markets[-1]["close_ts"]) if markets else None,
            "yes_rate": float(np.mean([m["result"] == "yes" for m in markets])) if markets else None,
            "categories": dict(sorted(cats.items(), key=lambda kv: -kv[1])),
            "is_markets": len(is_mk), "oos_markets": len(oos_mk),
        },
        "dates": [d.strftime("%Y-%m-%d") for d in dates],
        "strategies": out_strats,
        "sweeps": sweeps,
        "calibration": {f"{h}h": engine.calibration(markets, candles, h) for h in (1, 24, 168)},
        "trades": log,
        "trades_truncated": truncated,
        "assumptions": [
            "Hourly candles from Kalshi's public API; decisions use only data up to the candle being acted on.",
            "Taker orders fill at that candle's closing best bid/ask with no further slippage or size limit.",
            f"Fees follow Kalshi's schedule: taker {TAKER_RATE} and maker {MAKER_RATE} × C × P × (1−P), rounded up to the cent, scaled by each series' fee multiplier (some sports series use 0.5). Series with fee type 'quadratic' charge no maker fee. Settlement is free.",
            "Entry times are measured from each market's scheduled end, not its actual close, so markets that closed early (the event happened, the game ended) don't leak their outcome. A market that had already closed at the decision time is skipped.",
            "15-minute and hourly series (mostly crypto and FX) are excluded: hourly candles are too coarse to trade them.",
            f"Each trade risks about ${stake:.0f}; P&L is summed on a ${10_000:,} reference bankroll, without compounding or capital limits.",
            "Markets with spreads wider than 10¢ at the decision time are skipped.",
            "The market-making fill model is optimistic (no queue, partial fills or hidden adverse selection) and should be read as an upper bound.",
            "Markets are a random sample of whole events (and of markets within each event) from Kalshi's most-traded series, not the most-traded markets: a market's own volume depends on its outcome, so picking by it fills the sample with winners and upsets.",
            "Only settled YES/NO markets are included; the sample follows Kalshi's volume, so it is mostly sports.",
            f"The latest {int(oos_frac*100)}% of markets by close time are held out as out-of-sample; parameter sweeps pick the best in-sample cell.",
        ],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", default=os.path.join(ROOT, "data"))
    ap.add_argument("--out", default=os.path.join(ROOT, "dashboard", "data", "results.json"))
    ap.add_argument("--stake", type=float, default=100.0)
    ap.add_argument("--oos-frac", type=float, default=0.3)
    args = ap.parse_args(argv)
    markets, candles = load(args.data)
    res = run(markets, candles, args.stake, args.oos_frac)
    meta_path = os.path.join(args.data, "fetch_meta.json")
    if os.path.exists(meta_path):
        with open(meta_path) as f:
            res["data"]["fetch"] = json.load(f)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(res, f, separators=(",", ":"), default=lambda o: o.item() if hasattr(o, "item") else str(o))
    print(f"wrote {args.out} ({os.path.getsize(args.out)/1e6:.1f} MB)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
