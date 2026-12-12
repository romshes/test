import pandas as pd

from kalshi_bt.mm import Book, MMParams, simulate_side

H = 3600


def _book(trades, side="yes"):
    c = pd.DataFrame({"ts": [0, H, 2 * H, 3 * H], "bid": [0.40] * 4, "ask": [0.45] * 4, "volume": [0.0] * 4})
    t = pd.DataFrame(trades, columns=["ts", "price", "count", "taker_side"])
    return Book.build(side, c, t)


MKT = {"ticker": "T", "event_ticker": "E", "series_ticker": "S", "open_ts": 0, "close_ts": 200 * H,
       "sched_close_ts": 200 * H, "result": "no", "fee_type": "quadratic", "fee_multiplier": 1.0}
COV = [[0, 200 * H]]


def test_bid_fills_only_from_prints_at_or_through_our_price():
    # Bid is 0.41. A print at 0.42 must not fill us; one at 0.40 (through) fills 100.
    b = _book([(600, 0.42, 500, "no"), (1200, 0.40, 100, "no"), (5000, 0.44, 400, "yes")])
    t = simulate_side(MKT, b, MMParams(latency_s=0, sides="yes", quote_hours=1, edge=0.03), COV)[0]
    assert t["entry_price"] == 0.41 and t["contracts"] == 100
    assert t["sold"] == 100 and t["exit_reason"] == "offer filled"   # 0.44 print fills our 0.44 offer


def test_at_price_share_and_strict_mode():
    trades = [(600, 0.41, 100, "no"), (700, 0.41, 100, "yes")]
    half = simulate_side(MKT, _book(trades), MMParams(latency_s=0, sides="yes", quote_hours=1,
                                                      at_price_share=0.5), COV)
    assert half[0]["contracts"] == 100           # 50 + 50
    strict = simulate_side(MKT, _book(trades), MMParams(latency_s=0, sides="yes", quote_hours=1,
                                                        at_price_share=0.0, both_sides=False), COV)
    assert strict == []                          # nothing traded through 0.41


def test_latency_and_unsold_inventory_settles():
    # The print at t=30s is inside the 60s latency; the later one fills us. Nothing buys
    # back at 0.44, so the position settles and loses (result is NO).
    b = _book([(30, 0.30, 500, "no"), (900, 0.39, 50, "no")])
    t = simulate_side(MKT, b, MMParams(latency_s=60, sides="yes", quote_hours=1), COV)[0]
    assert t["contracts"] == 50 and t["sold"] == 0
    assert "settled loss" in t["exit_reason"] and t["net_pnl"] < 0


def test_no_side_is_the_mirror_and_needs_tape_coverage():
    # NO bid = 1 - 0.45 + 0.01 = 0.56; a YES print at 0.43 is a NO print at 0.57 ... not ours;
    # a YES print at 0.45 (NO 0.55) goes through our 0.56 NO bid.
    b = _book([(600, 0.43, 80, "yes"), (900, 0.45, 80, "yes")], side="no")
    t = simulate_side(MKT, b, MMParams(latency_s=0, sides="no", quote_hours=1), COV)[0]
    assert t["entry_price"] == 0.56 and t["contracts"] == 80
    assert simulate_side(MKT, b, MMParams(latency_s=0, sides="no", quote_hours=1), [[0, 10]]) == []
