"""Synthetic markets for tests and local UI development only. Never real data."""
import numpy as np
import pandas as pd


def make(n_markets=300, seed=1):
    rng = np.random.default_rng(seed)
    markets, rows = [], []
    t0 = 1_700_000_000
    cats = ["Politics", "Economics", "Sports", "Climate and Weather", "Financials"]
    for i in range(n_markets):
        open_ts = t0 + i * 6 * 3600
        close_ts = open_ts + int(rng.integers(5, 20)) * 86400
        p_true = rng.beta(0.6, 0.6)
        result = "yes" if rng.random() < p_true else "no"
        logit = np.log(p_true / (1 - p_true))
        hours = (close_ts - open_ts) // 3600
        for h in range(hours):
            logit += rng.normal(0, 0.05)
            frac = h / hours
            target = 6.0 if result == "yes" else -6.0
            lg = logit * (1 - frac ** 3) + target * frac ** 3
            p = 1 / (1 + np.exp(-lg))
            p = 0.5 + (p - 0.5) * 0.92  # longshot bias: compress toward 0.5
            spread = max(0.01, round(rng.choice([0.01, 0.02, 0.03, 0.04]), 2))
            bid = float(np.clip(round(p - spread / 2, 2), 0.0, 0.98))
            ask = float(np.clip(round(bid + spread, 2), bid + 0.01, 1.0))
            last = round((bid + ask) / 2, 2)
            rows.append({"ticker": f"SYN-{i}", "ts": open_ts + (h + 1) * 3600, "bid": bid, "ask": ask,
                         "last": last, "high": min(1, last + 0.02), "low": max(0, last - 0.02),
                         "volume": float(rng.integers(0, 50)), "open_interest": 100.0})
        markets.append({"ticker": f"SYN-{i}", "event_ticker": f"SYNE-{i // 3}", "series_ticker": f"SYN{i % 7}",
                        "series_title": f"Synthetic {i % 7}", "category": cats[i % 5], "title": f"Synthetic market {i}",
                        "subtitle": "", "open_ts": open_ts, "close_ts": close_ts, "result": result,
                        "volume": 10000, "source": "synthetic", "n_candles": hours})
    return markets, pd.DataFrame(rows)
