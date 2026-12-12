"""Backtest the cross-market strategies on whole events.

Usage:
    python -m kalshi_bt.fetch_events
    python -m kalshi_bt.run_cross_market [--oos-frac 0.3]

Writes dashboard/data/cross_market.json and prints a summary.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

import numpy as np

from . import cross_market as cm
from .engine import metrics
from .fetch import DATA_DIR

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def split(trades, split_ts):
    return ([t for t in trades if t["entry_ts"] < split_ts and t["exit_ts"] < split_ts],
            [t for t in trades if t["entry_ts"] >= split_ts])


def summarize(trades, split_ts):
    is_tr, oos_tr = split(trades, split_ts)
    return {p: metrics(tr, "net") for p, tr in (("all", trades), ("is", is_tr), ("oos", oos_tr))}


def brier(rows, key):
    p = np.clip(np.array([r[key] for r in rows]), 0, 1)
    y = np.array([r["y"] for r in rows])
    return float(np.mean((p - y) ** 2))


def logloss(rows, key):
    p = np.clip(np.array([r[key] for r in rows]), 0.005, 0.995)
    y = np.array([r["y"] for r in rows])
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def boot_diff(rows, n=1000, seed=3):
    """Event-clustered bootstrap CI of Brier(mid) - Brier(fair); >0 means fair is better."""
    by_ev: dict[str, list] = {}
    for r in rows:
        by_ev.setdefault(r["event"], []).append(r)
    evs = list(by_ev.values())
    d = np.array([sum((r["mid"] - r["y"]) ** 2 - (r["fair"] - r["y"]) ** 2 for r in rs) for rs in evs])
    k = np.array([len(rs) for rs in evs])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(evs), size=(n, len(evs)))
    stat = d[idx].sum(1) / k[idx].sum(1)
    return float(d.sum() / k.sum()), [float(np.percentile(stat, 2.5)), float(np.percentile(stat, 97.5))]


def lean(t):
    keep = ("strategy", "event", "series", "category", "entry_ts", "exit_ts", "cost", "fees", "net_pnl",
            "gross_pnl", "ret", "side", "entry_price", "legs", "locked", "fair", "overround", "ticker")
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in t.items() if k in keep}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(DATA_DIR, "events"))
    ap.add_argument("--oos-frac", type=float, default=0.3)
    ap.add_argument("--validation", default=os.path.join(DATA_DIR, "events", "threeway"),
                    help="fresh 3-way events for the pre-registered favourite rule")
    ap.add_argument("--market-sample", default="",
                    help="folder with a per-market sample (markets.csv, candles.csv[.gz]) for a second, "
                         "older validation of the 3-way favourite rule")
    ap.add_argument("--out", default=os.path.join(ROOT, "dashboard", "data", "cross_market.json"))
    args = ap.parse_args(argv)

    evs = cm.load_events(args.data)
    if not evs:
        print("no events loaded", file=sys.stderr)
        return 1
    ends = sorted(max(m["close_ts"] for m in e.legs) for e in evs)
    split_ts = int(np.quantile(ends, 1 - args.oos_frac))
    me = [e for e in evs if e.meta.get("mutually_exclusive")]
    ladders = [e for e in evs if cm.ladder_groups(e)]
    usable = [e for e in evs if len(cm.live_rows(e))]
    universe = {
        "events": len(evs), "events_with_live_snapshots": len(usable),
        "mutually_exclusive": len(me), "ladders": len(ladders),
        "series": len({e.meta["series_ticker"] for e in evs}),
        "legs": int(sum(e.n for e in evs)),
        "by_category": Counter(e.meta.get("category", "Other") for e in evs).most_common(),
        "first_close": int(ends[0]), "last_close": int(ends[-1]), "split_ts": split_ts,
    }
    print(json.dumps({k: v for k, v in universe.items() if k != "by_category"}), file=sys.stderr)

    # how often does each kind of event "overround" (sum of YES mids) sit away from 1?
    over = []
    for e in me:
        for i in cm.live_rows(e, 1.0):
            m = cm.robust_mid(e.bid[i], e.ask[i])
            bsum = np.nansum(e.bid[i]) if not np.isnan(e.bid[i]).all() else np.nan
            asum = e.ask[i].sum() if not np.isnan(e.ask[i]).any() else np.nan
            over.append((e.n, m.sum(), bsum, asum))
    over = np.array(over) if over else np.zeros((0, 4))

    results = {"universe": universe, "strategies": {}, "sweeps": {}}

    # ---- arbitrage variants
    arb_variants = {
        "basket_any": dict(persist=1, min_lead_h=0.0),
        "basket_persist2": dict(persist=2, min_lead_h=0.0),
        "basket_persist2_lead3h": dict(persist=2, min_lead_h=3.0),
    }
    for name, kw in arb_variants.items():
        tr = [t for e in me for t in cm.basket_arbs(e, **kw)]
        for s in ("arb_no_basket", "arb_yes_basket"):
            sub = [t for t in tr if t["strategy"] == s]
            key = f"{s}:{name}"
            results["strategies"][key] = {
                "metrics": summarize(sub, split_ts),
                "events_hit": len({t["event"] for t in sub}),
                "hit_rate": len({t["event"] for t in sub}) / max(1, len(me)),
                "locked_total": float(sum(t["locked"] for t in sub)),
                "realized_total": float(sum(t["net_pnl"] for t in sub)),
                "trades": [lean(t) for t in sub][:3000],
            }
    for name, kw in {"ladder_any": dict(persist=1), "ladder_persist2": dict(persist=2),
                     "ladder_persist2_lead3h": dict(persist=2, min_lead_h=3.0)}.items():
        sub = [t for e in ladders for t in cm.ladder_arbs(e, **kw)]
        results["strategies"][f"arb_ladder:{name}"] = {
            "metrics": summarize(sub, split_ts),
            "events_hit": len({t["event"] for t in sub}),
            "hit_rate": len({t["event"] for t in sub}) / max(1, len(ladders)),
            "locked_total": float(sum(t["locked"] for t in sub)),
            "realized_total": float(sum(t["net_pnl"] for t in sub)),
            "trades": [lean(t) for t in sub][:3000],
        }

    # ---- robustness: same arbitrage scans with quiet-hour gaps filled forward
    evs_f = cm.load_events(args.data, fill_gaps=True)
    me_f = [e for e in evs_f if e.meta.get("mutually_exclusive")]
    gap = {}
    for name, tr in (("basket", [t for e in me_f for t in cm.basket_arbs(e)]),
                     ("ladder", [t for e in evs_f for t in cm.ladder_arbs(e)])):
        for s in sorted({t["strategy"] for t in tr}):
            sub = [t for t in tr if t["strategy"] == s]
            gap[s] = {"metrics": summarize(sub, split_ts), "events_hit": len({t["event"] for t in sub}),
                      "losers": sum(t["net_pnl"] < 0 for t in sub)}
    results["gap_filled_arbs"] = gap

    # ---- consensus RV: sweep threshold on in-sample, report the pick out-of-sample
    grid = {}
    for theta in (0.02, 0.03, 0.05, 0.08, 0.12):
        for lead in (1.0, 6.0):
            tr = [t for e in me for t in cm.consensus_rv(e, theta=theta, min_lead_h=lead)]
            grid[(theta, lead)] = tr
    sweep = []
    for (theta, lead), tr in grid.items():
        is_tr, oos_tr = split(tr, split_ts)
        mi, mo = metrics(is_tr), metrics(oos_tr)
        sweep.append({"theta": theta, "lead_h": lead, "is": mi, "oos": mo})
    best = max((s for s in sweep if s["is"].get("n", 0) >= 30), key=lambda s: s["is"]["roi"], default=None)
    results["sweeps"]["consensus_rv"] = {"grid": sweep, "best_is": best and {"theta": best["theta"],
                                                                              "lead_h": best["lead_h"]}}
    for (theta, lead), tr in grid.items():
        if (theta, lead) in ((0.03, 1.0), (0.05, 6.0)) or (best and (theta, lead) == (best["theta"], best["lead_h"])):
            results["strategies"][f"consensus_rv:theta{theta}_lead{lead:g}h"] = {
                "metrics": summarize(tr, split_ts),
                "by_side": {sd: metrics([t for t in tr if t["side"] == sd]) for sd in ("yes", "no")},
                "trades": [lean(t) for t in tr][:5000],
            }

    # ---- tail fade: sweep on in-sample, report the pick out-of-sample
    tgrid = {}
    for max_yes in (0.05, 0.10, 0.15):
        for hb in (6.0, 24.0, 72.0):
            for ml in (3, 6):
                tgrid[(max_yes, hb, ml)] = [t for e in me for t in cm.tail_fade(e, max_yes, hb, ml)]
    tsweep = []
    for (mx, hb, ml), tr in tgrid.items():
        is_tr, oos_tr = split(tr, split_ts)
        tsweep.append({"max_yes": mx, "hours_before": hb, "min_legs": ml, "is": metrics(is_tr),
                       "oos": metrics(oos_tr)})
    tbest = max((s for s in tsweep if s["is"].get("n", 0) >= 30), key=lambda s: s["is"]["roi"], default=None)
    results["sweeps"]["tail_fade"] = {"grid": tsweep, "best_is": tbest and {
        "max_yes": tbest["max_yes"], "hours_before": tbest["hours_before"], "min_legs": tbest["min_legs"]}}
    for key in {(0.10, 24.0, 3), (0.10, 24.0, 6)} | ({(tbest["max_yes"], tbest["hours_before"], tbest["min_legs"])}
                                                   if tbest else set()):
        tr = tgrid[key]
        results["strategies"][f"tail_fade:yes<={key[0]}_{key[1]:g}h_{key[2]}legs"] = {
            "metrics": summarize(tr, split_ts),
            "by_category": {c: metrics([t for t in tr if t["category"] == c])
                            for c in sorted({t["category"] for t in tr})},
            "trades": [lean(t) for t in tr][:5000],
        }
    results["price_calibration"] = {f"{h:g}h": cm.price_calibration(me, h) for h in (6.0, 24.0, 72.0)}

    # ---- 3-way favourite: hypothesis from the calibration table, grid on the main sample,
    # then ONE rule fixed in advance (24h before, ask 50-80c) tested on fresh events
    FAV_GRID = [(h, band) for h in (6.0, 24.0, 72.0) for band in ((0.4, 0.7), (0.5, 0.65), (0.5, 0.8), (0.35, 0.9))]
    PRE_REG = (24.0, (0.5, 0.8))
    fsweep = []
    for h, band in FAV_GRID:
        tr = [t for e in me for t in cm.multiway_favourite(e, h, band)]
        is_tr, oos_tr = split(tr, split_ts)
        fsweep.append({"hours_before": h, "band": list(band), "is": metrics(is_tr), "oos": metrics(oos_tr)})
    results["sweeps"]["multiway_fav"] = {"grid": fsweep, "pre_registered": {"hours_before": PRE_REG[0],
                                                                            "band": list(PRE_REG[1])}}
    tr = [t for e in me for t in cm.multiway_favourite(e, *PRE_REG)]
    results["strategies"]["multiway_fav:24h_50-80c"] = {"metrics": summarize(tr, split_ts),
                                                        "trades": [lean(t) for t in tr]}
    if args.validation and os.path.exists(os.path.join(args.validation, "events.json")):
        vev = [e for e in cm.load_events(args.validation) if e.meta.get("mutually_exclusive")]
        main_ids = {e.meta["event_ticker"] for e in evs}
        vev = [e for e in vev if e.meta["event_ticker"] not in main_ids]
        vtr = [t for e in vev for t in cm.multiway_favourite(e, *PRE_REG)]
        val = {"events": len(vev), "metrics": metrics(vtr),
               "by_series": {sr: metrics([t for t in vtr if t["series"] == sr])
                             for sr in sorted({t["series"] for t in vtr})},
               "price_bucket": {}, "grid": [],
               "trades": [lean(t) for t in vtr]}
        for lo, hi in ((0.5, 0.6), (0.6, 0.7), (0.7, 0.8)):
            val["price_bucket"][f"{lo:.2f}-{hi:.2f}"] = metrics([t for t in vtr if lo <= t["entry_price"] < hi])
        for h, band in FAV_GRID:
            val["grid"].append({"hours_before": h, "band": list(band),
                                "m": metrics([t for e in vev for t in cm.multiway_favourite(e, h, band)])})
        results["validation_multiway_fav"] = val
    if args.market_sample:
        me3 = {e.meta["series_ticker"] for e in evs if e.meta.get("mutually_exclusive") and e.n == 3}
        cpath = os.path.join(args.market_sample, "candles.csv.gz")
        if not os.path.exists(cpath):
            cpath = os.path.join(args.market_sample, "candles.csv")
        hev = cm.frames_from_market_sample(os.path.join(args.market_sample, "markets.csv"), cpath, 3, me3)
        seen = {e.meta["event_ticker"] for e in evs}
        if args.validation and os.path.exists(os.path.join(args.validation, "events.json")):
            seen |= {e["event_ticker"] for e in json.load(open(os.path.join(args.validation, "events.json")))}
        hev = [e for e in hev if e.meta["event_ticker"] not in seen]
        htr = [t for e in hev for t in cm.multiway_favourite(e, *PRE_REG)]
        results["validation2_multiway_fav"] = {
            "events": len(hev), "first_close": min((max(m["close_ts"] for m in e.legs) for e in hev), default=None),
            "metrics": metrics(htr), "trades": [lean(t) for t in htr],
            "grid": [{"hours_before": h, "band": list(band),
                      "m": metrics([t for e in hev for t in cm.multiway_favourite(e, h, band)])}
                     for h, band in FAV_GRID]}

    # ---- is the normalised consensus a better forecast than each leg's own mid?
    cal = {}
    for lead in (1.0, 6.0, 24.0):
        rows = [r for e in me for r in cm.calibration_rows(e, lead)]
        if not rows:
            continue
        d, ci = boot_diff(rows)
        cal[f"{lead:g}h"] = {"legs": len(rows), "events": len({r['event'] for r in rows}),
                             "brier_mid": brier(rows, "mid"), "brier_fair": brier(rows, "fair"),
                             "logloss_mid": logloss(rows, "mid"), "logloss_fair": logloss(rows, "fair"),
                             "brier_improvement": d, "brier_improvement_ci": ci,
                             "median_overround": float(np.median([r["overround"] for r in rows]))}
    results["calibration"] = cal
    if len(over):
        results["overround"] = {
            "snapshots": int(len(over)),
            "median_mid_sum": float(np.nanmedian(over[:, 1])),
            "share_bid_sum_gt_1": float(np.nanmean(over[:, 2] > 1)),
            "share_ask_sum_lt_1": float(np.nanmean(over[:, 3] < 1)),
            "median_bid_sum": float(np.nanmedian(over[:, 2])),
            "median_ask_sum": float(np.nanmedian(over[:, 3])),
            "by_legs": {str(k): float(np.nanmedian(over[over[:, 0] == k][:, 1]))
                        for k in sorted(set(over[:, 0].astype(int))) if (over[:, 0] == k).sum() >= 50},
        }

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    json.dump(results, open(args.out, "w"))

    # ---- console summary
    def fmt(m):
        if not m or not m.get("n"):
            return "n=0"
        lo, hi = m["roi_ci"]
        ci = f"[{lo:+.1%}, {hi:+.1%}]" if lo is not None else "[n/a]"
        return f"n={m['n']:4d} ev={m['events']:4d} ROI {m['roi']:+.2%} CI {ci} P&L ${m['total_pnl']:,.0f}"
    for k, v in results["strategies"].items():
        mm = v["metrics"]
        extra = f" hit {v['hit_rate']:.1%}" if "hit_rate" in v else ""
        print(f"{k:45s} ALL {fmt(mm['all'])}{extra}\n{'':45s} IS  {fmt(mm['is'])}\n{'':45s} OOS {fmt(mm['oos'])}")
    for k, v in results["gap_filled_arbs"].items():
        print(f"gap-filled {k:30s} {fmt(v['metrics']['all'])} events {v['events_hit']} losers {v['losers']}")
    print("3-way favourite grid (main sample):")
    for s in fsweep:
        print(f"  {s['hours_before']:>4}h {s['band']}  IS {fmt(s['is'])}  |  OOS {fmt(s['oos'])}")
    if "validation_multiway_fav" in results:
        v = results["validation_multiway_fav"]
        print(f"VALIDATION ({v['events']} fresh events) pre-registered rule: {fmt(v['metrics'])}")
        for k, m in v["price_bucket"].items():
            print(f"   ask {k}: {fmt(m)}")
        for g in v["grid"]:
            print(f"   grid {g['hours_before']:>4}h {g['band']}: {fmt(g['m'])}")
    if "validation2_multiway_fav" in results:
        v = results["validation2_multiway_fav"]
        print(f"VALIDATION 2 ({v['events']} events from the per-market sample): {fmt(v['metrics'])}")
        for g in v["grid"]:
            print(f"   grid {g['hours_before']:>4}h {g['band']}: {fmt(g['m'])}")
    print("tail sweep best IS:", results["sweeps"]["tail_fade"]["best_is"])
    for s in tsweep:
        print(f"  yes<={s['max_yes']:.2f} {s['hours_before']:>4}h legs>={s['min_legs']}  IS {fmt(s['is'])}  |  OOS {fmt(s['oos'])}")
    for h, rows in results["price_calibration"].items():
        print("calibration", h)
        for r in rows:
            print(f"   {r['bucket']}  n={r['legs']:5d} ev={r['events']:4d} price {r['avg_price']:.3f}  freq {r['freq']:.3f} "
                  f"[{r['freq_ci'][0]:.3f}, {r['freq_ci'][1]:.3f}]")
    print("sweep best IS:", results["sweeps"]["consensus_rv"]["best_is"])
    for s in sweep:
        print(f"  theta {s['theta']:.2f} lead {s['lead_h']:>4}h  IS {fmt(s['is'])}  |  OOS {fmt(s['oos'])}")
    print(json.dumps(results.get("calibration"), indent=1))
    print(json.dumps(results.get("overround"), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
