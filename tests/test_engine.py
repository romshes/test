from kalshi_bt import engine
from kalshi_bt.run_backtest import run
from kalshi_bt.strategies import FavoriteAtHorizon, default_strategies

from .synthetic import make


def test_settlement_pnl_and_fees():
    m = {"ticker": "A", "event_ticker": "E", "series_ticker": "S", "result": "no", "close_ts": 100}
    s = FavoriteAtHorizon("k", "n", "f", "d", {})
    t = engine.finalize({"side": "no", "entry_ts": 0, "entry_price": 0.8, "exit": "settle"}, m, s, 100)
    assert t["contracts"] == 125
    assert t["gross_pnl"] == 25.0
    assert t["fees"] == 1.4          # 0.07*125*0.8*0.2 = 1.40
    assert t["net_pnl"] == 23.6


def test_no_lookahead_in_entries():
    markets, candles = make(40)
    c = engine.prepare_candles(candles)
    for s in default_strategies():
        for t in engine.run_strategy(s, markets, c, 100):
            assert t["entry_ts"] <= t["exit_ts"]
            m = next(mm for mm in markets if mm["ticker"] == t["ticker"])
            assert t["entry_ts"] <= m["close_ts"]


def test_full_run_produces_dashboard_payload():
    markets, candles = make(80)
    res = run(markets, engine.prepare_candles(candles), 100, 0.3)
    assert {s["key"] for s in res["strategies"]} >= {"flb_fav", "momentum", "mm_spread"}
    assert len(res["dates"]) == len(res["strategies"][0]["equity"]["net"])
    assert res["calibration"]["24h"]


def test_entries_use_scheduled_close_not_actual_close():
    from kalshi_bt.strategies import decision_time
    # Scheduled to end at hour 100 but closed early at hour 50 (the event happened).
    m = {"open_ts": 0, "close_ts": 50 * 3600, "sched_close_ts": 100 * 3600}
    assert decision_time(m, 72) == 28 * 3600   # still open then: trade
    assert decision_time(m, 24) is None        # already closed: no trade
    assert decision_time({"open_ts": 0, "close_ts": 50 * 3600}, 24) == 26 * 3600
