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
    (dict(miles=450), "cap"), (dict(value=None), "no market value"), (dict(price=7500), "runner"),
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
    old = score_card(title="2001 Chevrolet Tahoe", price=500, road_miles=50, fixed_value=4000, cfg=CFG, year=2001,
                     cheapest_repair=600)
    assert old.ok                                   # cheap old trucks are real
    vette = score_card(title="2002 Chevrolet corvette Hard Top 2D", price=450, road_miles=50, fixed_value=9000,
                       cfg=CFG, year=2002, cheapest_repair=600)
    assert not vette.ok and "too cheap" in vette.reason     # a valuable car at 5% of value is parts or a scam
    dup = score_card(title="2015 Chevrolet tahoe LT", price=2520, road_miles=50, fixed_value=13000, cfg=CFG,
                     year=2015, reposts=3)
    assert not dup.ok and "posted 3x" in dup.reason


def test_problem_words():
    from trans_scout.pricing.deal_filter import PROBLEM_WORDS
    assert PROBLEM_WORDS.search("2008 Tahoe needs transmission")
    assert PROBLEM_WORDS.search("Silverado mechanics special as-is")
    assert not PROBLEM_WORDS.search("2012 Silverado LTZ crew cab")


def test_no_profit_even_at_lowball_is_skipped():
    # 2001 Tahoe worth $3,000 fixed: 3000 - 600 - 44 - 150 - 2000 = $206 max pay, under the $500 floor
    r = score_card(title="2001 Chevrolet Tahoe", price=1200, road_miles=50, fixed_value=3000, cfg=CFG, year=2001,
                   cheapest_repair=600)
    assert not r.ok and "min profit" in r.reason
    ok = score_card(title="2001 Chevrolet Tahoe", price=800, road_miles=50, fixed_value=4000, cfg=CFG, year=2001,
                    cheapest_repair=600)
    assert ok.ok


def test_out_of_scope_card_skipped():
    r = score_card(title="2003 Silverado 3500 duramax", price=3000, road_miles=50, fixed_value=15000, cfg=CFG,
                   year=2003, scope=(False, "diesel (Allison, not ours)"))
    assert not r.ok and r.reason.startswith("out of scope")


def test_priority_tiers():
    from trans_scout.pricing.deal_filter import priority
    title = priority(problem_title=True, problem_search=False, ratio=0.5, profit=1000, cheap_ratio=0.35, max_pay=600)
    search = priority(problem_title=False, problem_search=True, ratio=0.2, profit=9000, cheap_ratio=0.35, max_pay=4000)
    cheap = priority(problem_title=False, problem_search=False, ratio=0.2, profit=9000, cheap_ratio=0.35, max_pay=900)
    plain = priority(problem_title=False, problem_search=False, ratio=0.5, profit=9000, cheap_ratio=0.35, max_pay=6000)
    assert title > search > cheap > plain


def test_bigger_upside_read_first_within_a_tier():
    """Every $3,000+ lead so far was a vehicle worth $6,500+ fixed; a $4,000 Tahoe can't leave room to buy."""
    from trans_scout.pricing.deal_filter import priority
    k2xx = priority(problem_title=False, problem_search=True, ratio=0.6, profit=0, cheap_ratio=0.35, max_pay=3500)
    gmt900 = priority(problem_title=False, problem_search=True, ratio=0.3, profit=0, cheap_ratio=0.35, max_pay=700)
    assert k2xx > gmt900


def test_score_card_reports_the_most_we_could_pay():
    r = score_card(title="2016 Chevrolet Silverado 1500", price=6000, road_miles=50, fixed_value=11000, cfg=CFG,
                   year=2016, cheapest_repair=1000)
    assert r.ok and r.max_pay is not None and 6000 < r.max_pay < 7000      # 11,000 - 1,000 repair - fuel - selling - 3,300 profit


def test_problem_title_opened_at_any_ask():
    r = score_card(title="2012 GMC Yukon XL SLT 4WD Mechanic's Special", price=7500, road_miles=50,
                   fixed_value=12000, cfg=CFG, problem_title=True)
    assert r.ok                                     # 62% of value, still worth a lowball


def test_preferred_suvs_only_break_ties():
    from trans_scout.collect import is_preferred
    from trans_scout.pricing.deal_filter import priority
    f = CFG["deal_filter"]
    assert is_preferred("2009 Chevrolet tahoe LTZ Sport Utility 4D", 2009, f)
    assert not is_preferred("2009 Chevrolet silverado 1500", 2009, f)
    pref = priority(problem_title=False, problem_search=False, ratio=0.5, profit=0, cheap_ratio=0.35, max_pay=800,
                    preferred=True)
    same = priority(problem_title=False, problem_search=False, ratio=0.5, profit=0, cheap_ratio=0.35, max_pay=800)
    richer = priority(problem_title=False, problem_search=False, ratio=0.5, profit=0, cheap_ratio=0.35, max_pay=3000)
    named = priority(problem_title=True, problem_search=False, ratio=0.9, profit=0, cheap_ratio=0.35, max_pay=500)
    assert named > richer > pref > same