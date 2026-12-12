import numpy as np

from kalshi_bt import cross_market as cm


def frame(bids, asks, results, me=True, strikes=None, stype="", closes=None):
    T, L = len(bids), len(bids[0])
    legs = []
    for j in range(L):
        legs.append({"ticker": f"E-{j}", "result": results[j], "open_ts": 0,
                     "close_ts": (closes or [10_000_000] * L)[j], "sched_close_ts": 10_000_000,
                     "strike_type": stype, "floor_strike": strikes[j] if strikes else None,
                     "cap_strike": None})
    meta = {"event_ticker": "E", "series_ticker": "S", "mutually_exclusive": me, "fee_multiplier": 1.0}
    ts = np.arange(1, T + 1) * 3600
    return cm.EventFrame(meta, legs, ts, np.array(bids, float), np.array(asks, float), np.zeros((T, L)))


def test_no_basket_locks_profit_when_bids_sum_over_one():
    ev = frame([[0.40, 0.40, 0.40]], [[0.42, 0.42, 0.42]], ["yes", "no", "no"])
    tr = [t for t in cm.basket_arbs(ev) if t["strategy"] == "arb_no_basket"]
    assert len(tr) == 1
    t = tr[0]
    assert abs(t["cost"] - 180.0) < 1e-6            # 3 x 100 x 0.60
    assert abs(t["gross_pnl"] - 20.0) < 1e-6        # pays 2 x 100
    assert t["net_pnl"] > 0 and abs(t["net_pnl"] - t["locked"]) < 1e-6


def test_no_arb_when_fees_eat_edge():
    ev = frame([[0.34, 0.34, 0.33]], [[0.36, 0.36, 0.35]], ["yes", "no", "no"])
    assert cm.basket_arbs(ev) == []


def test_persist_needs_consecutive_hours():
    ev = frame([[0.40] * 3, [0.30] * 3, [0.40] * 3], [[0.5] * 3] * 3, ["yes", "no", "no"])
    assert [t for t in cm.basket_arbs(ev, persist=2) if t["strategy"] == "arb_no_basket"] == []
    ev2 = frame([[0.40] * 3, [0.40] * 3], [[0.5] * 3] * 2, ["yes", "no", "no"])
    tr = [t for t in cm.basket_arbs(ev2, persist=2) if t["strategy"] == "arb_no_basket"]
    assert len(tr) == 1 and tr[0]["entry_ts"] == 7200


def test_ladder_arb_on_monotonicity_violation():
    # above 10 ask 0.50 < above 20 bid 0.60 -> impossible ordering
    ev = frame([[0.45, 0.60]], [[0.50, 0.65]], ["yes", "yes"], me=False, strikes=[10, 20], stype="greater")
    tr = cm.ladder_arbs(ev)
    assert len(tr) == 1 and tr[0]["net_pnl"] > 0


def test_snapshots_after_first_close_are_ignored():
    ev = frame([[0.40] * 3, [0.40] * 3], [[0.5] * 3] * 2, ["yes", "no", "no"], closes=[3600, 99999, 99999])
    assert cm.basket_arbs(ev) == []


def test_consensus_rv_buys_cheap_leg():
    # mids 0.2, 0.3, 0.7 -> sum 1.2 ... leg 0 fair 0.167; leg 2 bid 0.69 vs fair 0.583 -> buy NO
    ev = frame([[0.19, 0.29, 0.69]], [[0.21, 0.31, 0.71]], ["no", "no", "yes"])
    tr = cm.consensus_rv(ev, theta=0.05, min_lead_h=0)
    assert any(t["side"] == "no" and t["ticker"] == "E-2" for t in tr)
