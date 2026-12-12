# Cross-market strategies: do Kalshi markets inside one event disagree?

**Bottom line: no reliable edge.** Prices across the markets of an event are
consistent to within fees, so the riskless trades almost never appear. The two
statistical ideas either lose or make about 1%. One promising lead, backing the
favourite in 3-way soccer markets, fell apart on two fresh samples.

## The idea

Every earlier strategy in this repo looked at one market's own price history. Those
are the trades every bot already runs. This one looks across markets. Many Kalshi
events are bundles of markets that are tied together by logic:

- **Mutually exclusive events.** "Who wins: Home / Draw / Away" or "High temperature
  in NYC: 60-61°, 62-63°, ...". At most one leg can be YES, so the prices should add
  up to about $1.
- **Threshold ladders.** "Over 210.5 points", "Over 215.5", ... The chance of "over 210.5"
  can never be lower than the chance of "over 215.5".

If those rules are broken, you can buy a bundle that pays more than it costs no matter
what happens. Even short of that, the event as a whole might price a thin, neglected
leg better than that leg's own order book does. Six strategies came out of this:

| # | Strategy | Rule | Risk |
|---|---|---|---|
| 1 | NO-basket arbitrage | YES bids of a mutually exclusive event sum to more than $1 plus fees: buy NO on every leg (pays at least n−1) | riskless |
| 2 | YES-basket arbitrage | YES asks sum to less than $1 minus fees: buy YES on every leg | riskless only if the legs cover every outcome |
| 3 | Ladder arbitrage | A lower strike's YES ask is below a higher strike's YES bid: buy YES low and NO high (pays at least $1) | riskless |
| 4 | Event-consensus value | Rescale an event's mids to sum to 1 and call that fair. Buy a leg's YES or NO when its price is at least θ away from fair | statistical |
| 5 | Tail fade | Events with many outcomes price every outsider at a few cents. Buy NO on all legs with YES ask of 5¢ or less, 24h before the end | statistical |
| 6 | 3-way favourite | Came out of the calibration table below. In 3-leg events, buy the favourite 24h before the end if its ask is 50–80¢ | statistical |

## Data

- `python -m kalshi_bt.fetch_events` pulls whole settled events through Kalshi's
  event-candlestick endpoint, which returns hourly candles for **every leg in one
  call, on shared timestamps**. That makes the snapshots synchronous, which
  cross-market checks need.
- That endpoint only serves events settled after the historical cutoff, so the main
  sample covers **13 Oct – 12 Dec 2026**: 1,422 events with 13,807 legs from 205
  series (88% sports, the rest weather, elections, economics, mentions and
  financials). It has 901 mutually exclusive events and 428 events with threshold
  ladders. Events were picked at random within each series, at most 8 per series,
  and never chosen by volume.
- **Out-of-sample:** events ending after 28 Nov 2026 (the newest 30%).
- **Fresh validation for strategy 6:** 261 more 3-way events that were not in the main
  sample (a random subset of 1,500 queued, cut short by the shared rate limit). Also
  279 complete 3-way events from the other thread's random sample of 4,852 markets,
  covering Oct 2025 – Dec 2026.

Fills are taker fills at the hourly candle's closing best bid and ask. A snapshot is
used only if every leg has a candle that hour, every leg is still open (you'd know
that in real time) and it's before the scheduled end. Fees use each series' own
multiplier and are rounded up to the cent for each order. The arbitrage tests use 100
contracts per leg; the others use about $100 per trade. Confidence intervals are 95%,
from a bootstrap that resamples whole events.

> A bug worth knowing about: the first version carried each leg's last quote forward
> through hours with no candle. It also treated an empty book (bid 0 / ask $1) as "no
> data" and filled it with an older quote. That "found" arbitrage on 26% of events and
> +96% returns from buying a team at 6¢, an hour after it had already scored the
> winner. The loader now never fills across an empty book. Strict mode (the default)
> doesn't fill gaps at all.

## Results

### Arbitrage (strategies 1–3): it isn't there

| | Events checked | Events with a chance after fees | Average return |
|---|---|---|---|
| NO basket | 901 | 1 (0.1%) | +0.24% |
| YES basket | 901 | 6 (0.7%) | +0.5% |
| Ladder | 428 | 0 | – |

- If the chance has to last two hourly snapshots in a row, it drops to 0 NO baskets
  and 1 YES basket.
- Filling quiet hours forward (the `fill_gaps` robustness run) gives the same
  answer.
- Across 67,182 event snapshots the median sum of YES mids is exactly 1.00. The bids
  sum to more than $1 in 1.4% of snapshots and the asks to less than $1 in 0.5%,
  but never by more than the fees.
- Events with many outcomes do carry a real overround: about +3–10% at 8–22 legs and
  +58% at 30 legs. Almost all of it sits in 1–2¢ outsiders whose bid is 0, so it
  can't be collected.

Kalshi's market makers keep related books in line, and fees are bigger than the
leftover gaps.

### Event-consensus value (strategy 4): loses

| θ / timing | In-sample | Out-of-sample |
|---|---|---|
| 2¢, ≥1h before end (best in-sample) | −14.3% [−26.8%, −0.3%], n=212 | +17.1% [−29.2%, +78.2%], n=38 |
| 3¢, ≥1h | −27.3% [−45.8%, −10.1%], n=115 | +67.3% [−8.2%, +171%], n=20 |
| 5¢, ≥6h | −37.1% [−67.3%, −8.1%], n=49 | −39.7% [−105%, +90%], n=7 |

Every in-sample setting loses, and the wider the gap, the bigger the loss. When one
leg breaks from the rest of its event, it is usually the leg that has just reacted to
news, not a stale one. Rescaling to the consensus also doesn't forecast better: its
Brier score beats the raw mid by only 0.0007–0.0008, and the CI includes zero at
every horizon.

### Tail fade (strategy 5): about +1%, picking up pennies

The best in-sample cell (YES ≤5¢, 24h before, ≥6 legs) made +1.0% in-sample
[−0.2%, +1.9%] (n=130) and +1.5% out-of-sample [+1.3%, +1.9%] (n=27, 12 events). The
narrow out-of-sample CI only reflects that no outsider happened to win; one 5¢ upset
wipes out about 20 winning trades. Looser cells (≤10¢, ≤15¢) are flat to negative.
In the calibration table, the 2–5¢ bucket wins 1.9–3.7% of the time against a 3.2–3.3¢
price, which is within noise. At these prices the outsiders are not clearly
overpriced, and the 0–2¢ legs that never win can't be sold because their bid is 0.

### 3-way favourite (strategy 6): a lead that failed validation

Implied probability vs. how often legs actually won (mutually exclusive events with 3
or more legs, 24h before the end):

| Price bucket | Legs | Avg price | Won | 95% CI |
|---|---|---|---|---|
| 2–5¢ | 159 | 3.3% | 1.9% | 0–4.2% |
| 5–10¢ | 195 | 7.2% | 7.2% | 4.2–10.9% |
| 10–20¢ | 247 | 14.8% | 15.4% | 11.4–19.7% |
| 20–35¢ | 534 | 26.5% | 23.2% | 20.1–26.3% |
| 35–50¢ | 213 | 42.4% | 43.7% | 37.6–50.0% |
| 50–65¢ | 132 | 56.7% | 61.4% | 53.0–70.5% |
| 65–80¢ | 66 | 71.1% | 78.8% | 68.2–89.4% |

Favourites at 50–80¢ won about 5–8 points more often than their price, and the 20–35¢
legs won about 3 points less. Strategy 6 was fixed to one rule
from this (24h before the end, ask 50–80¢) **before** looking at fresh data:

| Sample | Trades | Return | 95% CI |
|---|---|---|---|
| Main, in-sample | 140 | +10.9% | −3.1% to +24.1% |
| Main, out-of-sample | 32 | −0.9% | −30.2% to +25.1% |
| Fresh 3-way events (Oct–Dec 2026) | 125 | **−6.1%** | −19.2% to +7.6% |
| Other thread's sample (Oct 2025 – Dec 2026) | 135 | **−11.5%** | −25.7% to +2.5% |

All 12 timing and price cells lose on the fresh events. On the older sample, 9 of 12
lose. The pattern was noise from a 2-month sample.

## Conclusion

Kalshi is internally consistent. Logically linked markets don't drift apart by more
than the fees, the event-wide consensus adds nothing to each market's own price, and
the one pattern that looked promising was noise. Together with the earlier
single-market tests, none of 13 strategy families has an edge that holds up after
fees with a CI above zero both in-sample and out-of-sample.

What's left would need data this project doesn't have:

- **Sub-hourly or tick quotes.** Any real cross-market mispricings would last seconds
  during live games. Hourly closes can't see them, and catching them takes
  low-latency execution.
- **Order-book depth.** Even the 7 tiny arbitrage cases assume 100 contracts were
  available at the top of the book.
- **Information from outside Kalshi.** Weather-model forecasts against temperature
  ranges, or sportsbook odds against Kalshi game lines. The sandbox network only
  reaches Kalshi.

## Reproduce

```bash
python -m kalshi_bt.fetch_events                       # ~1,470 events, 1 call each
python -m kalshi_bt.fetch_events --legs 3 --me-only --per-series 40 --events 1500 \
    --out-name threeway --exclude data/events/events.json --seed 23   # fresh 3-way events
python -m kalshi_bt.run_cross_market [--market-sample /path/to/markets_and_candles]
```

Results go to `dashboard/data/cross_market.json`. The code is in
`kalshi_bt/cross_market.py`, with tests in `tests/test_cross_market.py`.
