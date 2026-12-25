import json

import pytest
from fastapi.testclient import TestClient

from trans_scout.models import Analysis, Fitment, Listing, Source, Valuation, Verdict
from trans_scout.storage import db


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "w.db")
    from trans_scout.web.app import app
    with db.session() as conn:
        lid, _ = db.upsert_listing(conn, Listing(Source.FACEBOOK, "9", "https://fb/9", "2008 GMC Yukon <b>x</b>", 1500,
                                                 year=2008, mileage=200000, location="Tooele, UT",
                                                 photos=("https://img/1.jpg",)))
        db.save_analysis(conn, lid, Analysis(trans_failure=Verdict.YES, summary="Slips into 3rd"), "v", 
                         {"platform": "GMT900", "trans": "4L65E", "afm": "true", "verify": False})
        db.save_valuation(conn, lid, Valuation(5500, 600, 50, 150, 2000, 2700, 1300, 900, 4), 22.0, is_target=True)
    return TestClient(app)


def test_feed_shows_lead_with_offer_and_escapes_html(client):
    r = client.get("/?job=unconfirmed")                  # not through the second read yet
    assert r.status_code == 200 and "second read pending" in r.text
    assert "Slips into 3rd" in r.text and "$900" in r.text and "$1,300" in r.text
    assert "<b>x</b>" not in r.text          # listing text is escaped


def test_detail_and_stage_update(client):
    assert client.get("/listing/1").status_code == 200
    r = client.post("/listing/1/stage", data={"stage": "bought", "buy_price": "$1,200", "notes": "picked up"},
                    follow_redirects=False)
    assert r.status_code == 303
    with db.session() as conn:
        row = db.get_listing(conn, 1)
    assert row["stage"] == "bought" and row["buy_price"] == 1200
    assert "2008 GMC Yukon" in client.get("/deals").text


def test_bad_input_rejected(client):
    assert client.post("/listing/1/stage", data={"stage": "nope"}).status_code == 400
    assert client.post("/listing/1/stage", data={"stage": "bought", "buy_price": "abc"}).status_code == 400
    assert client.get("/?job=evil").status_code == 400
    assert client.get("/listing/999").status_code == 404


def test_goals_profit(client):
    client.post("/listing/1/stage", data={"stage": "bought", "buy_price": "1200"})
    client.post("/listing/1/stage", data={"stage": "sold", "sale_price": "6000", "repair_actual": "700"})
    r = client.get("/goals")
    assert r.status_code == 200 and "$4,100" in r.text


def test_pwa_files(client):
    assert client.get("/manifest.webmanifest").json()["short_name"] == "Scout"
    assert client.get("/sw.js").status_code == 200


def test_cross_site_post_blocked(client):
    r = client.post("/listing/1/stage", data={"stage": "bought"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_unknown_host_blocked(client):
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400


def test_lead_sections_render():
    from fastapi.testclient import TestClient
    from trans_scout.web.app import app
    client = TestClient(app)
    for path, text in (("/", "Top deals"), ("/?job=trans", "Transmission"), ("/?job=engine", "Engine"),
                       ("/?job=unconfirmed", "Unconfirmed"), ("/?group=Ford%20F-150", "All vehicles")):
        r = client.get(path)
        assert r.status_code == 200 and text in r.text, path
    assert client.get("/?job=bogus").status_code == 400
    assert client.get("/transmissions", follow_redirects=False).headers["location"] == "/?job=trans"


def test_trans_type_names_the_transmission():
    from trans_scout.web.views import trans_type
    from trans_scout import families as fm
    assert trans_type({"trans": "6L80E"}, {"trans_failure": "yes"}, []) == "6L80E"
    assert trans_type({"trans": "either"}, {"trans_failure": "maybe", "trans_speeds": 4}, []) == "4L60E"
    assert trans_type({"trans": "6L80E"}, {"afm_failure": "yes"}, []) is None
    f150 = fm.load().get("f150")
    assert trans_type({}, {}, [f150.failure("trans")]) == "6R80/4R75"


def _lot(lot, status, watch, signal="", reason="", reserve=False, profit=0, max_bid=0, cond="RUNS AND DRIVES"):
    return {"lot": lot, "url": f"https://www.copart.com/lot/{lot}", "year": 2013, "make": "CHEVROLET",
            "model": "SUBURBAN", "trim": "LT", "sale_status": status, "reserve_met": reserve, "watch": watch,
            "signal": signal, "reason": reason, "profit_at_current": profit, "max_bid": max_bid, "current_bid": 0,
            "condition": cond, "damage": "MECHANICAL", "auction_ms": None, "image": "https://cs/x_thb.jpg"}


def test_copart_sections_put_pure_sale_first():
    from trans_scout.web import views
    rows = [_lot(1, "PURE_SALE", 1, "primary damage MECHANICAL", "pure sale", max_bid=1150),
            _lot(2, "MINIMUM_BID", 1, "primary damage MECHANICAL", "minimum bid, reserve met", reserve=True),
            _lot(3, "PURE_SALE", 0, "primary damage MECHANICAL", "bid past max"),
            _lot(4, "ON_APPROVAL", 0, "primary damage MECHANICAL", "on approval"),
            _lot(5, "PURE_SALE", 0, "", "no mechanical-failure signal (damage front end)"),
            _lot(6, "ON_APPROVAL", 0, "", "no mechanical-failure signal (damage rear end)")]
    pure = views.copart_sections(rows, pure_only=True)
    assert [r["lot"] for r in pure["picks"]] == [1] and pure["hidden_picks"] == 1
    assert [r["lot"] for r in pure["mechanical"]] == [3]
    assert [r["lot"] for r in pure["rest"]] == [5]
    every = views.copart_sections(rows, pure_only=False)
    assert [r["lot"] for r in every["picks"]] == [1, 2]                  # pure sale still first
    assert [r["lot"] for r in every["mechanical"]] == [3, 4]
    assert every["hidden_picks"] == 0


def test_copart_page_defaults_to_pure_sale(client):
    with db.session() as conn:
        conn.execute("INSERT INTO copart_lots (lot, data, first_seen, last_seen, active, in_scope, watch, reason, signal, "
                     "fast_sale, repair, transport, max_bid, profit_at_current) VALUES (?,?,?,?,1,1,1,?,?,?,?,?,?,?)",
                     (75485246, json.dumps(_lot(75485246, "PURE_SALE", 1)), "t", "t", "pure sale",
                      "primary damage MECHANICAL", 6562, 2500, 70, 1150, 3482))
        conn.execute("INSERT INTO copart_lots (lot, data, first_seen, last_seen, active, in_scope, watch, reason, signal, "
                     "fast_sale, repair, transport, max_bid, profit_at_current) VALUES (?,?,?,?,1,1,1,?,?,?,?,?,?,?)",
                     (111, json.dumps(_lot(111, "MINIMUM_BID", 1, reserve=True)), "t", "t", "minimum bid, reserve met",
                      "primary damage MECHANICAL", 6000, 2500, 70, 900, 2000))
    r = client.get("/copart")
    assert r.status_code == 200 and "75485246" in r.text and "Pure sale" in r.text and "$1,150" in r.text
    assert ">111<" not in r.text and "1 more with reserve met" in r.text
    assert "111" in client.get("/copart?show=all").text


def test_vans_tab_shows_cheap_sprinters_with_condition(client):
    with db.session() as conn:
        for i, (title, year, price, desc) in enumerate([
                ("2006 Dodge Sprinter 2500 high roof", 2006, 900, "No engine, motor was pulled. Clean title"),
                ("2012 Mercedes-Benz Sprinter 2500", 2012, 2200, "Engine is blown"),
                ("2015 Mercedes-Benz Sprinter 2500", 2015, 15000, "Runs great"),
                ("Sprinter seats", None, 300, "")]):
            conn.execute("INSERT INTO listings (source, source_id, url, title, price, year, description, active, "
                         "first_seen, last_seen) VALUES ('facebook', ?, 'https://www.facebook.com/x', ?, ?, ?, ?, 1, "
                         "'2026-12-18T00:00:00+00:00', '2026-12-18T00:00:00+00:00')", (f"v{i}", title, price, year, desc))
    r = client.get("/vans")
    assert r.status_code == 200
    assert "Dodge Sprinter" in r.text and "No engine" in r.text and "Bad engine" in r.text
    assert "At or under $1,000" in r.text and "Over $1,000" in r.text
    assert "$15,000" not in r.text and "Sprinter seats" not in r.text


def test_haulers_tab_sorts_by_fit_for_a_suburban(client):
    with db.session() as conn:
        for i, (title, price, desc) in enumerate([
                ("2019 Big Tex 20ft car hauler", 3800, "10k rated, electric brakes, slide in ramps"),
                ("Car trailer 18ft", 2500, "7k, brakes on both axles"),
                ("PJ tilt deck trailer", 4500, "Great shape"),
                ("Car hauler for rent", 1000, "$75 per day"),
                ("Tow dolly", 600, "")]):
            conn.execute("INSERT INTO listings (source, source_id, url, title, price, description, active, "
                         "first_seen, last_seen) VALUES ('facebook', ?, 'https://www.facebook.com/x', ?, ?, ?, 1, "
                         "'2026-12-24T00:00:00+00:00', '2026-12-24T00:00:00+00:00')", (f"h{i}", title, price, desc))
    r = client.get("/haulers")
    assert r.status_code == 200
    assert "Fits a Suburban" in r.text and "Big Tex" in r.text and "10,000 lb" in r.text
    assert "Too small for a Suburban" in r.text and "Check the size and rating" in r.text
    assert "for rent" not in r.text and "Tow dolly" not in r.text
