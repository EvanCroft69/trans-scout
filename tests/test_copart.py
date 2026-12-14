import json
from pathlib import Path

import pytest

from trans_scout.collectors.copart import is_forbidden, parse_lot, search_body, YARDS
from trans_scout.config import settings
from trans_scout.pricing.copart import copart_fees, evaluate_lot, max_bid_for, mechanical_signal

CFG = settings()
LOTS = json.loads((Path(__file__).parent / "fixtures" / "copart_search.json").read_text())
C = "https://www.copart.com"


# ---------- the bot can never bid ----------
@pytest.mark.parametrize("method, url", [
    ("POST", f"{C}/data/lots/placeBid"), ("POST", f"{C}/public/data/bid/12345"), ("POST", f"{C}/lot/1/bid"),
    ("POST", f"{C}/buyItNow/1"), ("POST", f"{C}/data/lots/buynow"), ("POST", f"{C}/payments/pay"),
    ("PUT", f"{C}/data/lots/prelimBid"), ("POST", f"{C}/data/counterOffer"), ("POST", f"{C}/anything/else"),
    ("POST", f"{C}/data/lots/watchList/bid"), ("GET", f"{C}/placeBid?lot=1"), ("GET", f"{C}/payment"),
    ("POST", "https://mmember.copart.com/lots/bid"), ("DELETE", f"{C}/data/lots/purchase"),
    ("POST", f"{C}/data/lots/watchList"), ("POST", f"{C}/processLogin"), ("GET", f"{C}/login"),
])
def test_money_requests_blocked(method, url):
    assert is_forbidden(url, method)


@pytest.mark.parametrize("method, url", [
    ("POST", f"{C}/public/lots/search-results"),
    ("GET", f"{C}/lot/43562485"), ("GET", f"{C}/lotSearchResults?free=true"),
    ("GET", "https://cs.copart.com/v1/AUTH_svc.pdoc00001/lpp/x_thb.jpg"), ("POST", "https://example.com/x"),
])
def test_public_search_and_reads_allowed(method, url):
    assert not is_forbidden(url, method)


def test_collector_code_has_no_bid_calls():
    src = (Path(__file__).parents[1] / "trans_scout" / "collectors" / "copart.py").read_text()
    calls = [l for l in src.splitlines() if ("fetch(" in l or "_post_json(" in l) and "def " not in l]
    assert all("SEARCH_API" in l or "WATCH" in l or "fetch(path" in l for l in calls), calls


# ---------- parsing + search ----------
def test_parse_real_lots():
    lots = [parse_lot(x) for x in LOTS]
    assert len(lots) == len(LOTS) and all(lots)
    assert {l.yard for l in lots} <= set(YARDS)
    assert {l.sale_status for l in lots} <= {"PURE_SALE", "MINIMUM_BID", "ON_APPROVAL"}
    assert any(l.engine and "5.3" in l.engine for l in lots)


def test_search_body_filters():
    b = search_body(2)
    assert b["start"] == 200 and 'yard_name:"UT - SALT LAKE CITY"' in b["filter"]["LOC"]
    assert b["filter"]["YEAR"] == ["lot_year:[1999 TO 2020]"]


# ---------- pricing ----------
def test_fees_and_max_bid():
    assert copart_fees(450, CFG) < copart_fees(2500, CFG)
    mb = max_bid_for(3000, CFG)
    assert mb + copart_fees(mb, CFG) <= 3000 < mb + 25 + copart_fees(mb + 25, CFG)
    assert max_bid_for(100, CFG) == 0


def lot(**kw):
    base = parse_lot(LOTS[0])
    return base.__class__(**{**base.__dict__, "damage": "MECHANICAL", "damage2": None, "condition": "RUNS AND DRIVES",
                             "sale_status": "PURE_SALE", "reserve_met": True, "current_bid": 300, "sold": False,
                             "title_group": "SALVAGE TITLE", **kw})


def ev(l, value=9000, miles=35, in_scope=True):
    return evaluate_lot(l, in_scope=in_scope, repair=1500, fixed_value=value, road_miles=miles, cfg=CFG)


def test_pure_sale_mechanical_is_watched():
    d = ev(lot())
    assert d.watch and "pure sale" in d.reason and d.max_bid > d.repair * 0 and d.max_bid > 300


def test_engine_start_program_counts_as_signal():
    assert mechanical_signal(lot(damage="NORMAL WEAR", condition="ENGINE START PROGRAM"))
    assert mechanical_signal(lot(damage="FRONT END", condition="ENGINE START PROGRAM")) is None


@pytest.mark.parametrize("kw, reason", [
    (dict(sale_status="ON_APPROVAL"), "on approval"),
    (dict(sale_status="MINIMUM_BID", reserve_met=False), "reserve not met"),
    (dict(damage="FRONT END"), "no mechanical-failure signal"),
    (dict(damage="MECHANICAL", damage2="FRAME DAMAGE"), "frame damage"),
    (dict(title_group="NON-REPAIRABLE"), "non-repairable"),
    (dict(sold=True), "sold"),
    (dict(current_bid=50000), "current bid"),
])
def test_not_watched(kw, reason):
    d = ev(lot(**kw))
    assert not d.watch and reason in d.reason


def test_min_bid_with_reserve_met_is_ok():
    assert ev(lot(sale_status="MINIMUM_BID", reserve_met=True)).watch


def test_out_of_scope_and_distance():
    assert not ev(lot(), in_scope=False).watch
    assert "cap" in ev(lot(), miles=450).reason


def test_salvage_lowers_value():
    clean, salvage = ev(lot(title_group="CLEAN TITLE")), ev(lot(title_group="SALVAGE TITLE"))
    assert salvage.fast_sale < clean.fast_sale and salvage.max_bid < clean.max_bid


def test_copart_checks_spread_over_its_hours():
    from datetime import datetime
    from trans_scout.scheduler import copart_next
    cfg = {"copart": {"hours": [7, 21], "scans_per_day": 4}}
    assert copart_next(datetime(2026, 12, 14, 8, 0), cfg) == datetime(2026, 12, 14, 11, 30)
    assert copart_next(datetime(2026, 12, 14, 19, 0), cfg) == datetime(2026, 12, 15, 7, 15)
    assert copart_next(datetime(2026, 12, 14, 2, 0), cfg) == datetime(2026, 12, 14, 7, 15)
