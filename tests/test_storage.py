import json

import pytest

from trans_scout.models import Analysis, Listing, Source, Verdict
from trans_scout.storage import db


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    yield c
    c.close()


def _listing(sid="1", price=3000, **kw):
    base = dict(source=Source.KSL, source_id=sid, url=f"https://x/{sid}", title="2011 Chevrolet Silverado 1500",
                price=price, year=2011, model="silverado 1500", mileage=150000, description="runs good")
    base.update(kw)
    return Listing(**base)


def test_upsert_new_then_existing_tracks_price_drop(conn):
    lid, new = db.upsert_listing(conn, _listing(price=3000))
    assert new
    lid2, new2 = db.upsert_listing(conn, _listing(price=2500))
    assert lid2 == lid and not new2
    row = db.get_listing(conn, lid)
    assert row["price"] == 2500
    assert [p for _, p in json.loads(row["price_history"])] == [3000, 2500]


def test_upsert_keeps_description_when_card_has_none(conn):
    lid, _ = db.upsert_listing(conn, _listing(description="bad trans, slips"))
    db.upsert_listing(conn, _listing(description=""))
    assert db.known_price(conn, "ksl", "1") == 3000
    assert db.get_listing(conn, lid)["description"] == "bad trans, slips"


def test_mark_removed(conn):
    db.upsert_listing(conn, _listing("1"))
    db.upsert_listing(conn, _listing("2"))
    assert db.mark_removed(conn, "ksl", {"1"}, scope_ids={"1", "2"}) == 1
    assert db.get_listing(conn, 2)["active"] == 0


def test_analysis_and_comps(conn):
    lid, _ = db.upsert_listing(conn, _listing("1", price=7000, seller_type="private"))
    db.save_analysis(conn, lid, Analysis(), "v1", None)
    lid2, _ = db.upsert_listing(conn, _listing("2", price=2000))
    db.save_analysis(conn, lid2, Analysis(trans_failure=Verdict.YES), "v1", None)
    comps = db.running_comps(conn, "silverado 1500")
    assert [c["price"] for c in comps] == [7000]
    assert len(db.needs_analysis(conn, "v2")) == 2
    assert db.needs_analysis(conn, "v1") == []


def test_target_creates_lead_and_stages(conn):
    lid, _ = db.upsert_listing(conn, _listing())
    db.save_valuation(conn, lid, None, 30.0, is_target=True)
    assert [r["id"] for r in db.leads(conn)] == [lid]
    db.set_stage(conn, lid, "bought", buy_price=1200)
    row = db.get_listing(conn, lid)
    assert row["stage"] == "bought" and row["buy_price"] == 1200
    assert [s for s, _ in json.loads(row["stage_history"])] == ["lead", "bought"]


def test_set_stage_rejects_bad_input(conn):
    lid, _ = db.upsert_listing(conn, _listing())
    with pytest.raises(ValueError):
        db.set_stage(conn, lid, "teleported")
    with pytest.raises(ValueError):
        db.set_stage(conn, lid, "bought", price="; DROP TABLE")


def test_known_price_is_none_until_detail_read(conn):
    db.upsert_listing(conn, _listing("5", description=""))
    assert db.known_price(conn, "ksl", "5") is None
    assert db.needs_analysis(conn, "v1") == []          # nothing to read yet


def test_price_change_rearms_alert(conn):
    lid, _ = db.upsert_listing(conn, _listing("6", price=3000))
    db.mark_notified(conn, lid)
    db.upsert_listing(conn, _listing("6", price=2500))
    assert db.get_listing(conn, lid)["notified_at"] is None


def test_migrations_idempotent(tmp_path):
    p = tmp_path / "m.db"
    db.connect(p).close()
    db.connect(p).close()
