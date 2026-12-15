import pytest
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
    assert value == 6300                # 25th percentile of 6000..10000 (7000) x 0.90 asking-to-sale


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


def test_sold_listings_blend_in_as_they_accumulate():
    asking = [row("tahoe", 2012, p) for p in (9000, 10000, 11000, 12000)]
    sold = [dict(row("tahoe", 2012, p), sold=True) for p in (7000, 7500, 8000, 8500, 9000)]
    only_asking, _ = estimate_fixed_value(asking, "tahoe", 2012, None, CFG)
    blended, n = estimate_fixed_value(asking + sold, "tahoe", 2012, None, CFG)
    assert n == 9 and blended < only_asking                    # what sold pulls the value toward reality
    w = 5 / CFG["market_value"]["sold_full_weight"]
    assert blended == round(w * 8000 * 0.97 + (1 - w) * only_asking)
    few, _ = estimate_fixed_value(asking + sold[:2], "tahoe", 2012, None, CFG)
    assert few == only_asking                                  # too few sold comps: ignored


def test_trim_cab_and_drive_adjust_the_value():
    from trans_scout.pricing.market_value import trim_factor
    assert trim_factor("2013 Silverado 1500 LTZ crew cab", "silverado 1500", None, None, CFG)[0] == CFG["valuation"]["trim"]["top"]
    f, why = trim_factor("2013 Chevrolet silverado 1500 LS Pickup 2D 8 ft", "silverado 1500", None, None, CFG)
    assert f == pytest.approx(0.90 * 0.85) and why == ["base trim", "regular cab"]
    f, _ = trim_factor("2012 Tahoe LT", "tahoe", "regular", "2WD", CFG)     # SUVs have no regular cab
    assert f == pytest.approx(0.93)


def test_reference_is_a_ceiling_comps_can_only_pull_down():
    from trans_scout.pricing.market_value import blend_with_reference
    from tests.test_pipeline import CFG
    assert blend_with_reference(8700, 23, 7500, CFG) == 7500                 # Facebook asks above it: capped
    low = blend_with_reference(4000, 30, 5000, CFG)
    assert 4000 < low < 5000                                                 # cheaper comps pull it down
    assert blend_with_reference(None, 0, 5000, CFG) == 5000


def test_high_mileage_lowers_the_reference():
    from trans_scout.pricing.market_value import mileage_factor
    from tests.test_pipeline import CFG
    assert mileage_factor(150000, CFG) == 1.0
    assert mileage_factor(None, CFG) == 1.0
    assert mileage_factor(250000, CFG) < mileage_factor(220000, CFG) < 1.0
    assert mileage_factor(600000, CFG) == CFG["valuation"]["mileage_floor"]
