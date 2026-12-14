from trans_scout.config import settings
from trans_scout.pricing.market_value import comp_group, estimate_fixed_value

CFG = settings()


def row(model, year, price, mileage=None):
    return {"group": comp_group(model), "year": year, "price": price, "mileage": mileage}


def test_groups_pool_twins():
    assert comp_group("sierra 1500") == comp_group("silverado 1500")
    assert comp_group("yukon") == comp_group("tahoe")
    assert comp_group("accord") is None


def test_estimate_drops_broken_outliers_and_undercuts_market():
    rows = [row("silverado 1500", 2011, p) for p in (1200, 1500, 6000, 7000, 8000, 9000, 10000)]
    value, n = estimate_fixed_value(rows, "sierra 1500", 2012, None, CFG)
    assert n == 5                       # 1200 and 1500 dropped (< 40% of median 7000)
    assert value == 7000                # 25th percentile of 6000..10000


def test_year_band_respected_then_widened():
    rows = [row("tahoe", 2008, p) for p in (5000, 5500, 6000, 6500)] + [row("tahoe", 2016, 20000)]
    value, n = estimate_fixed_value(rows, "yukon", 2007, None, CFG)
    assert n == 4 and value < 7000


def test_mileage_band_used_when_known():
    rows = ([row("silverado 1500", 2012, p, 120000) for p in (10000, 11000, 12000, 13000)]
            + [row("silverado 1500", 2012, p, 280000) for p in (4000, 4500, 5000, 5500)])
    hi, _ = estimate_fixed_value(rows, "silverado 1500", 2012, 290000, CFG)
    lo, _ = estimate_fixed_value(rows, "silverado 1500", 2012, 110000, CFG)
    assert hi < 6000 < lo


def test_not_enough_comps():
    assert estimate_fixed_value([row("tahoe", 2008, 5000)], "tahoe", 2008, None, CFG) == (None, 0)
