from kalshi_bt.fees import trade_fee


def test_taker_fee_matches_schedule():
    assert trade_fee(0.50, 100) == 1.75
    assert trade_fee(0.50, 1) == 0.02      # 0.0175 rounds up to 2 cents
    assert trade_fee(0.10, 100) == 0.63


def test_maker_fee_and_edges():
    assert trade_fee(0.50, 100, maker=True) == 0.44
    assert trade_fee(1.0, 100) == 0.0
    assert trade_fee(0.5, 0) == 0.0


def test_series_fee_settings():
    assert trade_fee(0.50, 100, multiplier=0.5) == 0.88          # 0.875 rounds up
    assert trade_fee(0.50, 100, maker=True, maker_fees=False) == 0.0
    assert trade_fee(0.50, 100, multiplier=0.0) == 0.0
