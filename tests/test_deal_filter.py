import pytest

from trans_scout.config import settings
from trans_scout.pricing.deal_filter import score_card

CFG = settings()


def s(title="2010 Chevrolet Silverado 1500", price=2000, miles=50, value=7000):
    return score_card(title=title, price=price, road_miles=miles, fixed_value=value, cfg=CFG)


def test_cheap_truck_is_opened_with_profit():
    r = s()
    assert r.ok and r.ratio == pytest.approx(2000 / 7000)
    assert r.profit_at_ask == 7000 - 1500 - 44 - 150 - 2000


@pytest.mark.parametrize("kw, reason", [
    (dict(price=1), "placeholder"), (dict(price=123), "placeholder"), (dict(price=1234), "placeholder"),
    (dict(price=1111), "placeholder"), (dict(title="2019 Silverado $2.500 de Down payment"), "not a vehicle"),
    (dict(title="WANTED 2010 silverado"), "not a vehicle"), (dict(title="2008 tahoe parting out"), "not a vehicle"),
    (dict(miles=450), "cap"), (dict(value=None), "no market value"), (dict(price=5000), "runner"),
])
def test_rejects(kw, reason):
    r = s(**kw)
    assert not r.ok and reason in r.reason


def test_unknown_distance_priced_at_cap():
    near, unknown = s(miles=0), s(miles=None)
    assert unknown.profit_at_ask < near.profit_at_ask


def test_scams_skipped():
    r = score_card(title="2018 Chevrolet Suburban LTZ", price=1000, road_miles=50, fixed_value=15000, cfg=CFG, year=2018)
    assert not r.ok and "scam" in r.reason
    old = score_card(title="2001 Chevrolet Tahoe", price=500, road_miles=50, fixed_value=4000, cfg=CFG, year=2001)
    assert old.ok                                   # cheap old trucks are real
    dup = score_card(title="2015 Chevrolet tahoe LT", price=2520, road_miles=50, fixed_value=13000, cfg=CFG,
                     year=2015, reposts=3)
    assert not dup.ok and "posted 3x" in dup.reason


def test_problem_words():
    from trans_scout.pricing.deal_filter import PROBLEM_WORDS
    assert PROBLEM_WORDS.search("2008 Tahoe needs transmission")
    assert PROBLEM_WORDS.search("Silverado mechanics special as-is")
    assert not PROBLEM_WORDS.search("2012 Silverado LTZ crew cab")
