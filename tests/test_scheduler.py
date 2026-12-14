from datetime import datetime

from trans_scout.config import settings
from trans_scout.scheduler import is_hot, next_delay

CFG = settings()


def test_ksl_cadence_around_20_min():
    d = next_delay("ksl", CFG, datetime(2026, 12, 14, 12, 0))
    assert 15 <= d.total_seconds() / 60 <= 27


def test_facebook_waits_until_morning_at_night():
    now = datetime(2026, 12, 14, 22, 50)
    d = next_delay("facebook", CFG, now)
    nxt = now + d
    assert nxt.hour == 6 and nxt.day == 15


def test_is_hot():
    row = {"price": 2000, "valuation": '{"fast_sale": 7000, "repair": 1500, "transport": 50, "selling": 150, "min_profit": 2000}'}
    assert is_hot(row)
    assert not is_hot({**row, "price": 4000})
