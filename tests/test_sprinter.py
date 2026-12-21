from trans_scout import sprinter
from trans_scout.config import settings

CFG = settings()


def test_recognizes_every_badge_and_skips_parts():
    assert sprinter.is_sprinter("2006 Dodge Sprinter 2500 High Roof", 2006)
    assert sprinter.is_sprinter("2008 Freightliner sprinter 2500 cargo", 2008)
    assert sprinter.is_sprinter("2014 Mercedes-Benz sprinter 2500", 2014)
    assert not sprinter.is_sprinter("Sprinter van seats", None)
    assert not sprinter.is_sprinter("2015 Sprinter wheels and tires", 2015)
    assert not sprinter.is_sprinter("2012 Ford Transit 250", 2012)


def test_reads_condition_words():
    keys = [k for k, _ in sprinter.conditions("Van has no engine, motor was pulled. Clean title.")]
    assert keys == ["no_engine"]
    keys = [k for k, _ in sprinter.conditions("Engine is blown, rod knock. Bill of sale only")]
    assert keys == ["engine_bad", "no_title"]
    assert sprinter.conditions("Runs and drives great") == [("runs", "Runs")]


def test_opens_only_cheap_vans_in_range():
    assert sprinter.decide(900, 120, CFG) == (True, "sprinter")
    assert sprinter.decide(2400, 120, CFG)[0]
    assert not sprinter.decide(9000, 120, CFG)[0]
    assert not sprinter.decide(100, 120, CFG)[0]
    assert not sprinter.decide(900, 650, CFG)[0]


def test_vans_are_read_before_failure_leads_cheapest_first():
    from trans_scout.pricing.deal_filter import priority
    lead = priority(problem_title=True, problem_search=True, ratio=0.1, profit=9000, cheap_ratio=0.35, max_pay=9000)
    assert sprinter.priority(2000) > lead
    assert sprinter.priority(800) > sprinter.priority(2000)



def test_junk_ads_dropped():
    from trans_scout.sprinter import is_junk
    assert is_junk("Brand New Has all Hardware Retails for 1,800")
    assert is_junk("Busco chofer CDL binacional")
    assert not is_junk("2008 Sprinter that needs some work. Needs a new turbo.")
    assert not is_junk(None)
