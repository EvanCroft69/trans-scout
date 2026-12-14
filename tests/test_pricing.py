"""Pricing is pure: same inputs, same numbers. These pin the function agreed in PLAN.md."""
import pytest

from trans_scout.config import settings
from trans_scout.models import Analysis, Fitment, Verdict
from trans_scout.pricing.comps import percentile
from trans_scout.pricing.rounding import marketplace_round
from trans_scout.pricing.valuation import (
    haversine_mi,
    repair_cost,
    transport_cost,
    valuate,
)

CFG = settings()


# ---------- rounding ----------
@pytest.mark.parametrize(
    "raw, expected",
    [(822, 800), (1175, 1100), (1999, 1900), (2607, 2500), (3725, 3500), (4999, 4750),
     (5400, 5000), (7450, 7000), (0, 0), (-300, 0), (99, 0)],
)
def test_marketplace_round_floors_to_natural_numbers(raw, expected):
    assert marketplace_round(raw) == expected


# ---------- comps ----------
def test_percentile_interpolates():
    assert percentile([5000, 6000, 7000, 8000, 9000], 10) == pytest.approx(5400)
    assert percentile([6000], 10) == 6000


def test_percentile_empty_raises():
    with pytest.raises(ValueError):
        percentile([], 10)


# ---------- distance / transport ----------
def test_haversine_eagle_mountain_to_boise_is_about_315_straight_miles():
    assert haversine_mi(40.314, -112.010, 43.615, -116.202) == pytest.approx(318, abs=15)


def test_transport_is_round_trip_fuel_at_8_mpg():
    # 340 road miles each way -> 680 / 8 = 85 gal x $3.50 = $297.50
    assert transport_cost(340, CFG) == 298
    assert transport_cost(0, CFG) == 0


# ---------- repair ----------
def _a(**kw):
    return Analysis(**kw)


def test_repair_6l80_only():
    f = Fitment("GMT900", "6L80E", "true")
    assert repair_cost(f, _a(trans_failure=Verdict.YES), CFG) == 1500


def test_repair_4l60_plus_afm():
    f = Fitment("GMT900", "4L60E", "true")
    a = _a(trans_failure=Verdict.YES, afm_failure=Verdict.YES)
    assert repair_cost(f, a, CFG) == 600 + 1000


def test_repair_either_trans_uses_listing_hint_or_expensive_default():
    f = Fitment("GMT900", "either", "true", verify=True)
    assert repair_cost(f, _a(trans_failure=Verdict.YES, trans_speeds=4), CFG) == 600
    assert repair_cost(f, _a(trans_failure=Verdict.YES, trans_speeds=6), CFG) == 1500
    assert repair_cost(f, _a(trans_failure=Verdict.YES), CFG) == 1500


def test_repair_adds_extra_damage():
    f = Fitment("GMT900", "6L80E", "true")
    a = _a(trans_failure=Verdict.YES, other_damage=True)
    assert repair_cost(f, a, CFG) == 2500


def test_maybe_failure_is_priced_as_a_failure():
    f = Fitment("K2XX", "6L80E", "true")
    assert repair_cost(f, _a(trans_failure=Verdict.MAYBE), CFG) == 1500


# ---------- valuate: the examples agreed with the user ----------
def test_typical_gmt900_truck():
    f = Fitment("GMT900", "6L80E", "true")
    v = valuate(6000, f, _a(trans_failure=Verdict.YES), road_miles=0, comps_used=5, cfg=CFG)
    assert v.repair == 1500 and v.selling == 150
    assert v.min_profit == 2000
    assert v.walk_away == 2350
    assert v.target == 1100          # max(350, 50% of 2350 = 1175) -> rounded
    assert v.opening == 800          # 70% of 1175 = 822 -> rounded
    assert v.viable


def test_k2xx_lt():
    f = Fitment("K2XX", "6L80E", "true")
    v = valuate(13000, f, _a(trans_failure=Verdict.YES), road_miles=0, comps_used=8, cfg=CFG)
    assert v.min_profit == 3900
    assert v.walk_away == 7450
    assert v.target == 3500
    assert v.opening == 2500


def test_transport_reduces_offers():
    f = Fitment("GMT900", "6L80E", "true")
    near = valuate(8000, f, _a(trans_failure=Verdict.YES), road_miles=10, comps_used=5, cfg=CFG)
    far = valuate(8000, f, _a(trans_failure=Verdict.YES), road_miles=400, comps_used=5, cfg=CFG)
    assert far.transport == 350
    assert far.walk_away < near.walk_away


def test_opening_never_above_target_and_floor_applies():
    f = Fitment("GMT800", "4L60E", "false")
    v = valuate(4200, f, _a(trans_failure=Verdict.YES), road_miles=0, comps_used=5, cfg=CFG)
    # costs 750, min 2000 -> walk 1450; target max(-550, 725) -> 700; opening floor 500
    assert v.walk_away == 1450
    assert v.target == 700
    assert v.opening == 500
    assert v.opening <= v.target


def test_not_viable_when_no_profit_possible():
    f = Fitment("GMT800", "4L60E", "false")
    v = valuate(2500, f, _a(trans_failure=Verdict.YES), road_miles=0, comps_used=5, cfg=CFG)
    assert not v.viable
    assert v.target == 0 and v.opening == 0


def test_few_comps_is_flagged():
    f = Fitment("GMT900", "6L80E", "true")
    v = valuate(6000, f, _a(trans_failure=Verdict.YES), road_miles=0, comps_used=1, cfg=CFG)
    assert any("few comps" in n for n in v.notes)


def test_thin_margin_is_not_viable():
    f = Fitment("GMT800", "4L60E", "false")
    v = valuate(2900, f, _a(trans_failure=Verdict.YES), road_miles=0, comps_used=5, cfg=CFG)
    assert v.walk_away > 0 and v.target == 0 and not v.viable
