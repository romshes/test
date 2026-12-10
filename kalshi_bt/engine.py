"""Backtest engine: sizing, fees, P&L and metrics."""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from .fees import trade_fee
from .strategies import Strategy, decision_time

DAY = 86400


def prepare_candles(candles: pd.DataFrame) -> dict[str, pd.DataFrame]:
    c = candles.copy()
    for col in ("bid", "ask", "last", "high", "low", "volume"):
        c[col] = pd.to_numeric(c[col], errors="coerce")
    c = c.dropna(subset=["bid", "ask"])
    c["mid"] = (c["bid"] + c["ask"]) / 2.0
    out = {}
    for t, g in c.groupby("ticker", sort=False):
        out[t] = g.sort_values("ts").drop_duplicates("ts").reset_index(drop=True)
    return out


def _fee_kwargs(market: dict) -> dict:
    """Per-series fee settings; markets without them use the general schedule."""
    try:
        mult = float(market.get("fee_multiplier", 1.0))
    except (TypeError, ValueError):
        mult = 1.0
    if mult != mult:  # NaN from a blank CSV cell
        mult = 1.0
    ftype = str(market.get("fee_type") or "quadratic_with_maker_fees")
    return {"multiplier": mult, "maker_fees": ftype != "quadratic"}


def finalize(spec: dict, market: dict, strat: Strategy, stake: float) -> dict | None:
    p = float(spec["entry_price"])
    if not 0 < p < 1:
        return None
    contracts = max(1, int(math.floor(stake / p)))
    fee_kw = _fee_kwargs(market)
    fee_in = trade_fee(p, contracts, spec.get("maker_entry", False), **fee_kw)
    if spec.get("exit") == "sell":
        x = float(spec["exit_price"])
        exit_ts = int(spec["exit_ts"])
        fee_out = trade_fee(x, contracts, spec.get("maker_exit", False), **fee_kw)
        reason = spec.get("exit_reason", "sold")
    else:
        x = 1.0 if spec["side"] == market["result"] else 0.0
        exit_ts = int(market["close_ts"])
        fee_out = 0.0
        reason = "settled " + ("win" if x == 1.0 else "loss")
    cost = contracts * p
    gross = contracts * (x - p)
    fees = fee_in + fee_out
    net = gross - fees
    return {
        "strategy": strat.key,
        "ticker": market["ticker"],
        "event": market["event_ticker"],
        "series": market["series_ticker"],
        "category": market.get("category", "Other"),
        "title": market.get("title", ""),
        "side": spec["side"],
        "signal": spec.get("signal", ""),
        "entry_ts": int(spec["entry_ts"]),
        "exit_ts": exit_ts,
        "entry_price": round(p, 4),
        "exit_price": round(x, 4),
        "contracts": contracts,
        "cost": round(cost, 2),
        "fees": round(fees, 2),
        "gross_pnl": round(gross, 2),
        "net_pnl": round(net, 2),
        "ret": round(net / cost, 5),
        "gross_ret": round(gross / cost, 5),
        "hold_h": round((exit_ts - int(spec["entry_ts"])) / 3600.0, 1),
        "exit_reason": reason,
        "result": market["result"],
        "maker": bool(spec.get("maker_entry", False)),
    }


def run_strategy(strat: Strategy, markets: list[dict], candles: dict[str, pd.DataFrame],
                 stake: float) -> list[dict]:
    trades = []
    for m in markets:
        df = candles.get(m["ticker"])
        if df is None or len(df) < 3:
            continue
        df = df[df["ts"] <= m["close_ts"]]
        for spec in strat.run(m, df):
            t = finalize(spec, m, strat, stake)
            if t:
                trades.append(t)
    return trades


# ------------------------------------------------------------------ metrics
def _cluster_bootstrap(trades: list[dict], key: str, n_boot: int = 1000, seed: int = 7):
    """95% CI of the capital-weighted return, resampling whole events
    (trades in the same event are correlated)."""
    if len(trades) < 5:
        return None, None
    by_event: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    pnl_key = "net_pnl" if key == "net" else "gross_pnl"
    for t in trades:
        by_event[t["event"]][0] += t[pnl_key]
        by_event[t["event"]][1] += t["cost"]
    arr = np.array(list(by_event.values()))
    if len(arr) < 5:
        return None, None
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(arr), size=(n_boot, len(arr)))
    pnl = arr[:, 0][idx].sum(axis=1)
    cost = arr[:, 1][idx].sum(axis=1)
    roi = pnl / np.maximum(cost, 1e-9)
    return float(np.percentile(roi, 2.5)), float(np.percentile(roi, 97.5))


def metrics(trades: list[dict], mode: str = "net", bankroll: float = 10_000.0) -> dict:
    pk = "net_pnl" if mode == "net" else "gross_pnl"
    rk = "ret" if mode == "net" else "gross_ret"
    n = len(trades)
    if n == 0:
        return {"n": 0}
    pnl = np.array([t[pk] for t in trades])
    ret = np.array([t[rk] for t in trades])
    cost = float(sum(t["cost"] for t in trades))
    wins = pnl > 0
    gains, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    # daily P&L series by exit date, zero-filled, for Sharpe and drawdown
    days = pd.to_datetime([t["exit_ts"] for t in trades], unit="s", utc=True).floor("D")
    daily = pd.Series(pnl, index=days).groupby(level=0).sum()
    daily = daily.reindex(pd.date_range(daily.index.min(), daily.index.max(), freq="D"), fill_value=0.0)
    cum = daily.cumsum()
    dd = cum - np.maximum(cum.cummax(), 0.0)  # dollars below the running peak (peak starts at 0)
    daily_ret = daily / bankroll
    sharpe = float(daily_ret.mean() / daily_ret.std() * math.sqrt(365)) if daily_ret.std() > 0 else 0.0
    lo, hi = _cluster_bootstrap(trades, mode)
    return {
        "n": n,
        "events": len({t["event"] for t in trades}),
        "win_rate": float(wins.mean()),
        "total_pnl": float(pnl.sum()),
        "capital_deployed": cost,
        "roi": float(pnl.sum() / cost) if cost else 0.0,
        "roi_ci": [lo, hi],
        "avg_ret": float(ret.mean()),
        "median_ret": float(np.median(ret)),
        "profit_factor": float(gains / losses) if losses > 0 else None,
        "fees": float(sum(t["fees"] for t in trades)) if mode == "net" else 0.0,
        "avg_hold_h": float(np.mean([t["hold_h"] for t in trades])),
        "sharpe": sharpe,
        "max_drawdown": float(dd.min()),
        "best": float(pnl.max()),
        "worst": float(pnl.min()),
        "avg_entry": float(np.mean([t["entry_price"] for t in trades])),
    }


def equity_curve(trades: list[dict], mode: str, dates: pd.DatetimeIndex) -> list[float]:
    pk = "net_pnl" if mode == "net" else "gross_pnl"
    if not trades:
        return [0.0] * len(dates)
    days = pd.to_datetime([t["exit_ts"] for t in trades], unit="s", utc=True).floor("D")
    daily = pd.Series([t[pk] for t in trades], index=days).groupby(level=0).sum()
    return [round(v, 2) for v in daily.reindex(dates, fill_value=0.0).cumsum().tolist()]


def breakdown(trades: list[dict], field: str) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        groups[t[field]].append(t)
    rows = []
    for k, ts in groups.items():
        cost = sum(t["cost"] for t in ts)
        rows.append({"key": k, "n": len(ts),
                     "net_pnl": round(sum(t["net_pnl"] for t in ts), 2),
                     "gross_pnl": round(sum(t["gross_pnl"] for t in ts), 2),
                     "roi": round(sum(t["net_pnl"] for t in ts) / cost, 5) if cost else 0,
                     "gross_roi": round(sum(t["gross_pnl"] for t in ts) / cost, 5) if cost else 0,
                     "win_rate": round(float(np.mean([t["net_pnl"] > 0 for t in ts])), 4)})
    return sorted(rows, key=lambda r: -r["n"])


def price_buckets(trades: list[dict]) -> list[dict]:
    edges = [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0001]
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        ts = [t for t in trades if lo <= t["entry_price"] < hi]
        if not ts:
            continue
        cost = sum(t["cost"] for t in ts)
        out.append({"bucket": f"{int(lo*100)}–{min(100, int(round(hi*100)))}¢", "n": len(ts),
                    "roi": round(sum(t["net_pnl"] for t in ts) / cost, 5),
                    "gross_roi": round(sum(t["gross_pnl"] for t in ts) / cost, 5)})
    return out


def histogram(trades: list[dict], key: str = "ret", bins: int = 30) -> dict:
    vals = np.clip(np.array([t[key] for t in trades]), -1.0, 3.0)
    if len(vals) == 0:
        return {"edges": [], "counts": []}
    counts, edges = np.histogram(vals, bins=bins, range=(-1.0, 3.0))
    return {"edges": [round(e, 3) for e in edges.tolist()], "counts": counts.tolist()}


def monthly(trades: list[dict]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = defaultdict(lambda: {"net": 0.0, "gross": 0.0, "n": 0})
    for t in trades:
        k = datetime.fromtimestamp(t["exit_ts"], tz=timezone.utc).strftime("%Y-%m")
        out[k]["net"] += t["net_pnl"]
        out[k]["gross"] += t["gross_pnl"]
        out[k]["n"] += 1
    return {k: {kk: round(vv, 2) for kk, vv in v.items()} for k, v in sorted(out.items())}


def calibration(markets: list[dict], candles: dict[str, pd.DataFrame], hours_before: float) -> list[dict]:
    """Implied YES probability (mid) vs. how often YES actually won."""
    buckets = [[0, 0] for _ in range(20)]
    for m in markets:
        df = candles.get(m["ticker"])
        if df is None:
            continue
        t = decision_time(m, hours_before)
        if t is None:
            continue
        idx = int(np.searchsorted(df["ts"].to_numpy(), t, side="right")) - 1
        if idx < 0 or t - int(df["ts"].iat[idx]) > 6 * 3600:
            continue
        bid, ask = float(df["bid"].iat[idx]), float(df["ask"].iat[idx])
        if not (0 <= bid < ask <= 1) or ask - bid > 0.10:
            continue
        mid = (bid + ask) / 2
        b = min(19, int(mid * 20))
        buckets[b][0] += 1
        buckets[b][1] += 1 if m["result"] == "yes" else 0
    out = []
    for i, (n, y) in enumerate(buckets):
        if n == 0:
            continue
        p = y / n
        z = 1.96
        denom = 1 + z * z / n
        centre = (p + z * z / (2 * n)) / denom
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
        out.append({"implied": round((i + 0.5) / 20, 3), "actual": round(p, 4), "n": n,
                    "lo": round(centre - half, 4), "hi": round(centre + half, 4)})
    return out
