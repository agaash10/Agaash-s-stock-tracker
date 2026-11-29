"""
Tests for the transform functions. Run with:  pytest

I use tiny made up tables where I can work out the right answer by hand,
so if a test fails I know exactly what broke.
"""

import pandas as pd
import pytest

from pipeline import add_metrics, clean_prices, flag_big_moves


def test_clean_prices_fixes_dates_and_drops_bad_rows():
    raw = pd.DataFrame({
        "Date":   ["2026-01-05 00:00:00-05:00", "2026-01-05 00:00:00-05:00",  # duplicate day
                   "2026-01-06 00:00:00-05:00", "2026-01-07 00:00:00-05:00"],
        "Open":   [10, 10, 11, 12],
        "High":   [10, 10, 11, 12],
        "Low":    [10, 10, 11, 12],
        "Close":  ["10.0", "10.0", None, "12.0"],   # text numbers + one missing price
        "Volume": [100, 100, 200, None],
    })
    df = clean_prices(raw, "TEST")

    # duplicate removed, missing price dropped -> 2 rows left
    assert df["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-01-05", "2026-01-07"]
    assert df["close"].dtype == float
    assert df["volume"].tolist() == [100, 0]       # missing volume became 0
    assert (df["ticker"] == "TEST").all()


def test_add_metrics_daily_return_and_moving_average():
    df = pd.DataFrame({"close": [100.0, 110.0, 99.0] + [100.0] * 5})
    df = add_metrics(df)

    assert pd.isna(df.loc[0, "daily_return_pct"])           # nothing to compare day 1 to
    assert df.loc[1, "daily_return_pct"] == pytest.approx(10.0)    # 100 -> 110
    assert df.loc[2, "daily_return_pct"] == pytest.approx(-10.0)   # 110 -> 99
    # 7 day average only appears once there are 7 days of data
    assert df["ma_7"].iloc[:6].isna().all()
    assert df.loc[6, "ma_7"] == pytest.approx((100 + 110 + 99 + 100 * 4) / 7)


def test_flag_big_moves_catches_up_and_down_days():
    df = pd.DataFrame({"daily_return_pct": [None, 2.9, 3.5, -4.0, -3.0]})
    flagged = flag_big_moves(df, threshold=3.0)

    # 3.5 and -4.0 are bigger than 3%; exactly 3.0 is not "more than" 3
    assert flagged["big_move"].tolist() == [0, 0, 1, 1, 0]
