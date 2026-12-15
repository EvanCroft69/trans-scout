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
    rows = [row("silverado 1500", 2011, p) for p in (1200, 1500, 6000, 7000, 8000, 9000, 10000, 11000, 12000, 13000)]
    value, n = estimate_fixed_value(rows, "sierra 1500", 2012, None, CFG)
    assert n == 8                       # 1200 and 1500 dropped (< 40% of the median)
    from trans_scout.pricing.comps import percentile
    assert value == round(percentile(list(range(6000, 14000, 1000)), 20) * 0.85)   # 20th pct x 0.85


def test_tight_window_first_then_widened():
    near = [row("tahoe", 2008, p) for p in range(5000, 9000, 500)]          # 8 comps, 1 year away
    far = [row("tahoe", 2010, p) for p in range(15000, 19000, 500)]         # 8 comps, 3 years away
    value, n = estimate_fixed_value(near + far, "yukon", 2007, None, CFG)
    assert n == 8 and value < 6000                                          # only the +/-1 year comps
    value, n = estimate_fixed_value(near[:4] + [row("tahoe", 2009, p) for p in range(5000, 7000, 500)],
                                    "yukon", 2007, None, CFG)
    assert n == 8                                                           # widened to +/-2 years


def test_mileage_window_used_when_known():
    rows = ([row("silverado 1500", 2012, p, 120000) for p in range(10000, 14000, 500)]
            + [row("silverado 1500", 2012, p, 280000) for p in range(4000, 8000, 500)])
    hi, _ = estimate_fixed_value(rows, "silverado 1500", 2012, 290000, CFG)
    lo, _ = estimate_fixed_value(rows, "silverado 1500", 2012, 110000, CFG)
    assert hi < 5000 < lo


def test_not_enough_comps():
    assert estimate_fixed_value([row("tahoe", 2008, 5000)], "tahoe", 2008, None, CFG) == (None, 0)


def test_sold_listings_blend_in_as_they_accumulate():
    asking = [row("tahoe", 2012, p) for p in range(9000, 13000, 500)]
    sold = [dict(row("tahoe", 2012, p), sold=True) for p in (7000, 7500, 8000, 8500, 9000)]
    only_asking, _ = estimate_fixed_value(asking, "tahoe", 2012, None, CFG)
    blended, n = estimate_fixed_value(asking + sold, "tahoe", 2012, None, CFG)
    assert n == 13
    w = 5 / CFG["market_value"]["sold_full_weight"]
    assert blended == round(w * 8000 * CFG["market_value"]["sold_to_sale"] + (1 - w) * only_asking)
    few, _ = estimate_fixed_value(asking + sold[:2], "tahoe", 2012, None, CFG)
    assert few == only_asking                                  # too few sold comps: ignored


def test_trim_cab_and_drive_adjust_the_value():
    from trans_scout.pricing.market_value import trim_factor
    assert trim_factor("2013 Silverado 1500 LTZ crew cab", "silverado 1500", None, None, CFG)[0] == CFG["valuation"]["trim"]["top"]
    f, why = trim_factor("2013 Chevrolet silverado 1500 LS Pickup 2D 8 ft", "silverado 1500", None, None, CFG)
    assert f == pytest.approx(0.90 * 0.85) and why == ["base trim", "regular cab"]
    f, _ = trim_factor("2012 Tahoe LT", "tahoe", "regular", "2WD", CFG)     # SUVs have no regular cab
    assert f == pytest.approx(0.93)


def test_market_sets_the_value_capped_by_reference_and_thin_data_is_haircut():
    from trans_scout.pricing.market_value import blend_with_reference, is_thin
    need = CFG["market_value"]["min_comps"]
    assert blend_with_reference(8700, need, 7500, CFG) == 7500              # market above the reference: capped
    assert blend_with_reference(4000, need, 5000, CFG) == 4000              # real market lower: market wins
    thin = round(5000 * CFG["market_value"]["thin_haircut"])
    assert blend_with_reference(None, 0, 5000, CFG) == thin                 # no market data: reference minus haircut
    assert blend_with_reference(3000, need - 1, 5000, CFG) == 3000          # thin but lower still pulls down
    assert is_thin(need - 1, CFG) and not is_thin(need, CFG)


def test_high_mileage_lowers_the_reference():
    from trans_scout.pricing.market_value import mileage_factor
    from tests.test_pipeline import CFG
    assert mileage_factor(150000, CFG) == 1.0
    assert mileage_factor(None, CFG) == 1.0
    assert mileage_factor(250000, CFG) < mileage_factor(220000, CFG) < 1.0
    assert mileage_factor(600000, CFG) == CFG["valuation"]["mileage_floor"]
