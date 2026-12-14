from datetime import datetime

from trans_scout.config import settings
from trans_scout.scheduler import is_hot

CFG = settings()


def test_is_hot():
    row = {"price": 2000, "valuation": '{"fast_sale": 7000, "repair": 1500, "transport": 50, "selling": 150, "min_profit": 2000}'}
    assert is_hot(row)
    assert not is_hot({**row, "price": 4000})
