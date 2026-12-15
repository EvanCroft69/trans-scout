import pytest

from trans_scout import pipeline
from trans_scout.config import settings
from trans_scout.models import Analysis, Listing, Source, Verdict
from trans_scout.storage import db

CFG = settings()


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def add(conn, sid, title, price, year, engine="5.3L 8-Cyl", lat=40.6, lon=-111.9, **kw):
    lid, _ = db.upsert_listing(conn, Listing(Source.KSL, sid, f"u{sid}", title, price, year=year,
                                             engine=engine, lat=lat, lon=lon, mileage=180000,
                                             description=kw.pop("description", "see photos"), **kw))
    return db.get_listing(conn, lid)


def fake(analysis, parts=False):
    return lambda listing, cfg: (analysis, parts)


def test_failed_gmt900_becomes_target_with_baseline_value(conn):
    row = add(conn, "1", "2012 Chevrolet Silverado 1500 LT", 2500, 2012)
    a = Analysis(trans_failure=Verdict.YES, grade="B", title_status="clean")
    assert pipeline.evaluate(conn, row, CFG, analyze=fake(a))
    lead = db.leads(conn)[0]
    assert lead["is_target"] == 1 and lead["stage"] == "lead"


def test_running_truck_is_a_comp_not_a_target(conn):
    row = add(conn, "1", "2012 Chevrolet Silverado 1500 LT", 8000, 2012, seller_type="private")
    assert not pipeline.evaluate(conn, row, CFG, analyze=fake(Analysis()))
    assert len(db.running_comps(conn, "silverado 1500")) == 1


def test_unrelated_vehicle_is_skipped_without_ai(conn):
    row = add(conn, "1", "2010 Honda Accord", 2000, 2010, engine="2.4L")

    def boom(*a, **k):
        raise AssertionError("AI should not run")
    assert not pipeline.evaluate(conn, row, CFG, analyze=boom)
    assert db.needs_analysis(conn, "x") == []


def test_8l90_truck_with_trans_failure_not_target_but_afm_is(conn):
    row = add(conn, "1", "2016 Chevrolet Silverado 1500 LTZ", 3000, 2016, engine="6.2L V8")
    assert not pipeline.evaluate(conn, row, CFG, analyze=fake(Analysis(trans_failure=Verdict.YES)))
    row2 = add(conn, "2", "2016 Chevrolet Silverado 1500 LTZ", 3000, 2016, engine="6.2L V8")
    assert pipeline.evaluate(conn, row2, CFG, analyze=fake(Analysis(afm_failure=Verdict.YES)))


def test_parts_listing_not_target(conn):
    row = add(conn, "1", "2013 Chevrolet Silverado 1500 transmission", 1500, 2013)
    assert not pipeline.evaluate(conn, row, CFG, analyze=fake(Analysis(trans_failure=Verdict.YES), parts=True))


def test_comps_drive_fast_sale(conn):
    for i, p in enumerate([9000, 9500, 10000, 11000]):
        r = add(conn, f"c{i}", "2012 Chevrolet Silverado 1500 LT", p, 2012, seller_type="private")
        pipeline.evaluate(conn, r, CFG, analyze=fake(Analysis()))
    row = add(conn, "t", "2012 Chevrolet Silverado 1500 LT", 2500, 2012)
    pipeline.evaluate(conn, row, CFG, analyze=fake(Analysis(trans_failure=Verdict.YES, grade="B", title_status="clean")))
    import json
    v = json.loads(db.get_listing(conn, row["id"])["valuation"])
    # Comps (p25 of 9000..11000 x 0.90 = ~$8,400) sit above the researched quick-sale reference, which is a
    # ceiling, so the value is the reference.
    from trans_scout.pricing.market_value import reference_value
    assert v["comps_used"] == 4 and v["fast_sale"] == reference_value("half-ton truck", 2012, CFG)


def test_fast_sale_grade_relative_to_b():
    assert pipeline.fast_sale_value(6000, 0, Analysis(grade="B", title_status="clean"), CFG) == (6000, 0)
    assert pipeline.fast_sale_value(6000, 0, Analysis(grade="D", title_status="salvage"), CFG)[0] == round(6000 * 0.70 / 0.92 * 0.70)


def test_unknown_location_assumes_far_edge(conn):
    row = add(conn, "1", "2012 Chevrolet Silverado 1500 LT", 1000, 2012, lat=None, lon=None)
    pipeline.evaluate(conn, row, CFG, analyze=fake(Analysis(trans_failure=Verdict.YES, grade="B", title_status="clean")))
    import json
    v = json.loads(db.get_listing(conn, row["id"])["valuation"])
    assert v["transport"] == 350   # the 400 road-mile cap x 2 / 8 mpg x $3.50


def test_llm_outage_stops_batch(conn):
    from trans_scout.analysis.llm import LLMError
    for i in range(5):
        add(conn, str(i), "2012 Chevrolet Silverado 1500 LT", 2000, 2012)
    calls = []

    def down(listing, cfg):
        calls.append(1)
        raise LLMError("down")
    from unittest.mock import patch
    with patch.object(pipeline.reader, "analyze", down):
        stats = pipeline.run(conn, CFG)
    assert stats["errors"] == 3 and len(calls) == 3


def test_only_fully_covered_listings_count_as_sold():
    assert pipeline.covered(2010, 5500) and pipeline.covered(2003, 3000)
    assert not pipeline.covered(2010, 9000)          # above the 2007-2014 deal band: may just be out of view
    assert not pipeline.covered(None, 3000)


def test_reference_blend_limits_thin_or_polluted_comps():
    from trans_scout.pricing.market_value import blend_with_reference
    assert blend_with_reference(None, 0, 5000, CFG) == 5000                  # no comps: the researched value
    assert blend_with_reference(13000, 4, 8000, CFG) < 9000                  # 4 comps barely move it
    many = blend_with_reference(3500, 60, 5000, CFG)
    assert many == round(0.6 * 3500 + 0.4 * 5000)                            # comps capped at 60% weight
    assert blend_with_reference(7000, 10, None, CFG) == 7000                  # no reference: comps alone


def test_family_vehicle_is_priced_on_its_parts_cost_and_reference(conn):
    import json
    from trans_scout import families as fm
    row = add(conn, "f1", "2012 Ford F-150 XLT SuperCrew", 1500, 2012, engine=None)
    a = Analysis(family="f150", failures=("trans",), grade="B", title_status="clean", confidence=0.9)
    assert pipeline.evaluate(conn, row, CFG, analyze=fake(a))
    stored = db.get_listing(conn, row["id"])
    v, an = json.loads(stored["valuation"]), json.loads(stored["analysis"])
    assert v["repair"] == fm.load().get("f150").failure("trans").parts        # parts only, no labor
    assert v["fast_sale"] == fm.reference_value(fm.load().get("f150"), row["title"], 2012)   # 180k mi: no deduction
    assert an["family"] == "f150" and stored["analysis_version"].startswith("family_v1")
    assert v["walk_away"] == v["fast_sale"] - v["repair"] - v["transport"] - v["selling"] - v["min_profit"]


def test_running_family_vehicle_is_not_a_lead(conn):
    row = add(conn, "f2", "2012 Ford F-150 XLT", 9000, 2012, engine=None)
    assert not pipeline.evaluate(conn, row, CFG, analyze=fake(Analysis(family="f150")))


def test_second_read_is_strict_and_stored(conn):
    import json
    from trans_scout.analysis.reader import parse_verify
    ok = {"whole_vehicle": True, "contradicts_vehicle": False, "describes_failure": True, "already_repaired": False,
          "no_title": False, "flood_fire_or_frame": False, "missing_major_parts": False,
          "second_major_failure": False, "reason": "says the 6L80 slips"}
    assert parse_verify(ok) == (True, ("says the 6L80 slips",))
    assert parse_verify({**ok, "describes_failure": False})[0] is False
    assert parse_verify({**ok, "no_title": True}) == (False, ("says the 6L80 slips", "no title"))
    assert parse_verify({})[0] is False                                  # missing checks never pass

    row = add(conn, "v1", "2012 Chevrolet Silverado 1500 LT", 2500, 2012)
    pipeline.evaluate(conn, row, CFG, analyze=fake(Analysis(trans_failure=Verdict.YES, grade="B")))
    conn.commit()
    seen = {}
    def verify(listing, vehicle, failures, cfg):
        seen.update(vehicle=vehicle, failures=failures)
        return False, ("no title",)
    assert pipeline.verify_targets(conn, CFG, verify=verify) == {"verified": 0, "failed": 1, "errors": 0}
    a = json.loads(db.get_listing(conn, row["id"])["analysis"])
    assert a["verified"] is False and a["verify_notes"] == ["no title"]
    assert "transmission" in seen["failures"] and "2012" in seen["vehicle"]
    assert pipeline.verify_targets(conn, CFG, verify=verify)["failed"] == 0    # each lead is read once


def test_invented_no_title_is_dropped_unless_the_ad_says_it():
    from trans_scout.analysis.reader import guard_verify
    clean = Listing(Source.FACEBOOK, "1", "u", "2013 Yukon XL", 3500, description="Clean title in hand. Ticking.")
    none = Listing(Source.FACEBOOK, "2", "u", "2013 Yukon XL", 3500, description="Lost title, bill of sale only")
    assert guard_verify((False, ("reason", "no title")), clean) == (True, ("reason",))
    assert guard_verify((False, ("reason", "no title")), none)[0] is False
    assert guard_verify((False, ("reason", "no title", "already repaired")), clean)[0] is False
