# Kalshi Strategy Lab

Backtests of well-known prediction-market trading strategies on real, settled
[Kalshi](https://kalshi.com) markets, with Kalshi's fee schedule modelled, plus an
interactive dashboard for exploring the results.

> Research tool only. It reads public market data and has no code path that places,
> amends or cancels orders. Nothing here is investment advice.

## Quick start

```bash
pip install -r requirements.txt
python -m kalshi_bt.fetch           # settled markets + hourly candles -> data/
python -m kalshi_bt.run_backtest    # all strategies -> dashboard/data/results.json
python -m http.server -d dashboard 8000   # open http://localhost:8000
python dashboard/standalone/build.py      # offline single-file explorer -> dashboard/kalshi-results.html
```

No API key is needed: only Kalshi's public `trade-api/v2` market-data endpoints are
used (`/markets`, `/historical/markets`, `/series/{s}`, and the live and historical
candlestick endpoints). The client rate-limits itself and retries on 429/5xx.

Kalshi settles thousands of short-dated markets a day, so the fetcher samples by
series: it takes the most-traded series (`--series`, default 250, skipping 15-minute
and hourly ones) and pulls their recent settled markets. It then samples **whole
events at random** within each series (events must have traded `--min-volume`, default
10,000 contracts in total) and up to `--per-event` (6) markets at random within each
event, about `--per-series` (12) markets per series and `--max-markets` (2000) overall.

Markets are deliberately *not* picked by their own volume: lifetime volume depends on
the outcome (people pile into the golfer who is surging, the underdog who is winning),
so a "most-traded markets" sample is full of winners and upsets and makes buying
longshots look wildly profitable. An earlier run made exactly that mistake.

The fetcher paces itself to Kalshi's rate-limit headers and caches the scan and raw
candles under `data/` so an interrupted run resumes (`--rescan` to redo).

You can also run the **Backtest pipeline** workflow from the Actions tab. It fetches
data, runs the tests and backtests, and publishes the dashboard to GitHub Pages
(enable Pages with source "GitHub Actions" first).

## Cross-market strategies

A second family of strategies trades whole events instead of single markets:
arbitrage across mutually exclusive legs and threshold ladders, pricing each leg off
the event's consensus, fading the tail of events with many outcomes, and backing
3-way favourites. Data comes from `python -m kalshi_bt.fetch_events` and the backtest
from `python -m kalshi_bt.run_cross_market`. Results and method are in
[docs/CROSS_MARKET.md](docs/CROSS_MARKET.md). In short, there is no reliable edge.

## Strategies

| Strategy | Idea | Rule (defaults) |
|---|---|---|
| Favourite-longshot: back favourites | Longshots are overpriced, so favourites are cheap | 72h before close, buy the side priced 80–97¢, hold to settlement |
| Near-expiry convergence | Near-certain outcomes still trade below fair value | 3h before close, buy the side priced 85–97¢, hold |
| Longshot lottery (control) | The losing side of the FLB trade | 72h before close, buy YES at 1–15¢ |
| Momentum (24h breakout) | Traders under-react to news | Mid moves ≥10¢ in 24h → follow it, exit after 24h |
| Mean reversion (z-score fade) | Traders over-react | Mid ≥2σ and ≥8¢ from its 48h mean → fade, exit on reversion or 24h |
| Spread capture (passive MM) | Makers earn the spread | Spread ≥3¢ → bid 1¢ above best bid, offer 3¢ above fill, maker fees |
| Baseline: always buy YES | Control | 72h before close, buy YES in every market |

Background reading: the favourite-longshot bias literature, and Bürgi, Deng & Whelan,
*Makers and Takers: The Economics of the Kalshi Prediction Market* (CESifo WP 12122),
which finds takers lose on average and low-priced contracts are overpriced.

## Method

- **Data:** hourly candles (best bid/ask and trade OHLC) for a random sample of
  settled binary markets from the most-traded series (see above), combining the live
  and historical (pre-cutoff) archives.
- **No look-ahead:** each decision uses only candles up to the one being acted on.
- **Fills:** taker orders fill at that candle's closing best bid/ask. Buying NO costs
  `1 − yes_bid`; selling NO receives `1 − yes_ask`. Markets with spreads over 10¢ at
  decision time are skipped.
- **Fees:** Kalshi schedule, `ceil(0.07 × C × P × (1−P))` for takers and `0.0175`
  for makers, to the cent, times each series' `fee_multiplier`; series whose
  `fee_type` is plain `quadratic` charge no maker fee. Settlement is free.
- **Timing:** "N hours before close" means before the *scheduled* end
  (`expected_expiration_time`). Settled markets report their actual close, which for
  early-closing markets reveals the outcome; markets already closed at the decision
  time are skipped.
- **Sizing:** about $100 per trade, no compounding. P&L is summed on a $10,000
  reference bankroll for drawdown and Sharpe.
- **Statistics:** ROI = P&L ÷ capital deployed. 95% confidence intervals come from a
  bootstrap that resamples whole events, because markets inside one event are correlated.
- **Out-of-sample:** the newest 30% of markets by close time are held out. Parameter
  sweeps choose the best in-sample cell and report how it does out-of-sample.

## Limitations

- Hourly candles hide intra-hour moves; real fills can be worse, and order size is
  not limited by displayed depth.
- The market-making fill model ignores queue position and partial fills, so treat it
  as an upper bound.
- Only settled yes/no markets from busy series are sampled; voided and scalar markets
  are excluded. Illiquid markets are filtered at decision time by the spread rule,
  using only information available then.
- The sample follows Kalshi's volume, so it is mostly sports. 15-minute and hourly
  series (crypto, FX) are skipped because hourly candles are too coarse for them.

## Dashboard

`dashboard/kalshi-results.html` is a single self-contained file (no CDN, data embedded)
that opens offline: equity curves you can brush to a date window, a leaderboard with
event-bootstrapped 95% intervals, a fee multiplier, period/category/side filters, fee
and in-sample vs held-out comparisons, per-strategy drill-downs with parameter sweeps,
a searchable trade and market log, and price calibration. Every figure recomputes in
the browser from the trade log. Rebuild it with `python dashboard/standalone/build.py`
after a new backtest run.

`dashboard/` is a static site (ECharts from a CDN, no build step):

- **Overview:** KPIs, sortable strategy table with confidence intervals and verdicts,
  cumulative P&L, ROI with CIs, drawdowns, fees vs gross P&L.
- **Strategy deep dive:** equity (with and without fees), monthly P&L, return
  histogram, ROI by entry price and by category, exits and sides.
- **Market calibration:** implied probability vs. realised frequency at 1h / 1d / 1w
  before close, with Wilson intervals: the favourite-longshot bias, measured directly.
- **Robustness:** parameter-sweep heatmaps (in-sample vs out-of-sample) and IS vs OOS ROI.
- **Trade log:** filter by strategy, category, side, outcome, date and text, sort,
  page and export to CSV.
- **Methodology:** assumptions, fee model and research notes.

Global toggles switch between full / in-sample / out-of-sample and before / after fees,
and there is a dark mode.

## Layout

```
kalshi_bt/   client.py  fetch.py  fees.py  strategies.py  engine.py  run_backtest.py
dashboard/   index.html  app.js  styles.css  data/results.json
tests/       unit tests (synthetic data is used only in tests)
```
