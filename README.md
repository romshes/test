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
```

No API key is needed: only Kalshi's public `trade-api/v2` market-data endpoints are
used (`/markets`, `/historical/markets`, `/series/{s}`, and the live and historical
candlestick endpoints). The client rate-limits itself and retries on 429/5xx.

Useful fetch options: `--max-markets` (default 1500), `--min-volume` (2000 contracts),
`--max-days` (last 60 days of each market), `--per-series` (cap per series so one
recurring series can't dominate).

You can also run the **Backtest pipeline** workflow from the Actions tab. It fetches
data, runs the tests and backtests, and publishes the dashboard to GitHub Pages
(enable Pages with source "GitHub Actions" first).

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

- **Data:** hourly candles (best bid/ask and trade OHLC) for the most-traded settled
  binary markets, combining the live and historical (pre-cutoff) archives.
- **No look-ahead:** each decision uses only candles up to the one being acted on.
- **Fills:** taker orders fill at that candle's closing best bid/ask. Buying NO costs
  `1 − yes_bid`; selling NO receives `1 − yes_ask`. Markets with spreads over 10¢ at
  decision time are skipped.
- **Fees:** Kalshi general schedule, `ceil(0.07 × C × P × (1−P))` for takers and
  `0.0175` for makers, to the cent. Settlement is free.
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
- Selecting liquid, settled markets introduces selection bias; voided and scalar
  markets are excluded.
- Some series have non-default fee multipliers; the general rate is applied to all.

## Dashboard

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
