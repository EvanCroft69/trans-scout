from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from trans_scout import market
from trans_scout.models import Analysis, Listing, Source, Verdict
from trans_scout.storage import db


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "m.db")
    c = db.connect()
    yield c
    c.close()


def _add(conn, sid, title, price, year, desc=""):
    lid, _ = db.upsert_listing(conn, Listing(Source.FACEBOOK, sid, f"u{sid}", title, price, year=year, description=desc))
    return lid


def test_snapshot_groups_every_in_scope_listing(conn):
    _add(conn, "1", "2012 Chevrolet Silverado 1500", 9000, 2012)
    _add(conn, "2", "2011 Chevrolet Silverado 1500", 7000, 2011, desc="runs great")
    lid = _add(conn, "3", "2010 Chevrolet Silverado 1500", 2000, 2010, desc="bad trans")
    db.save_analysis(conn, lid, Analysis(trans_failure=Verdict.YES), "v", None)
    _add(conn, "4", "2008 Chevrolet Tahoe", 5000, 2008)
    _add(conn, "5", "2012 Honda Civic", 6000, 2012)          # out of scope
    m = market.snapshot(conn, "facebook")
    assert m["totals"]["active"] == 4 and m["totals"]["failed"] == 1 and m["totals"]["read"] == 2
    silverado = next(r for r in m["rows"] if r["model"] == "silverado 1500")
    assert silverado["active"] == 3 and silverado["median"] == 7000


def test_market_page(conn):
    _add(conn, "1", "2012 Chevrolet Silverado 1500", 9000, 2012)
    db.save_scan(conn, "facebook", {"analyzed": 1}, market.snapshot(conn, "facebook"))
    conn.commit()
    from trans_scout.web.app import app
    r = TestClient(app).get("/market")
    assert r.status_code == 200 and "Silverado 1500" in r.text and "Every scan" in r.text
