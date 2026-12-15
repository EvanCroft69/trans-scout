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
