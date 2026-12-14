from trans_scout import collect, geo
from trans_scout.config import settings
from trans_scout.models import Listing, Source
from trans_scout.storage import db

CFG = settings()


def card(sid, title, price, year, loc="Provo, UT"):
    return Listing(Source.FACEBOOK, sid, f"https://fb/{sid}", title, price, year=year, location=loc)


def test_plan_reads_picks_cheapest_real_deals(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "p.db")
    coords = {"Provo, UT": (40.23, -111.66), "Reno, NV": (39.53, -119.81)}
    monkeypatch.setattr(geo, "coords", lambda conn, place: coords.get(place))
    market = [card(f"m{i}", "2011 Chevrolet Silverado 1500", p, 2011) for i, p in enumerate((7000, 8000, 8500, 9000, 9500))]
    deals = [
        card("cheap", "2010 Chevrolet Silverado 1500", 1800, 2010),
        card("cheaper", "2012 GMC Sierra 1500", 1500, 2012),
        card("far", "2011 Chevrolet Silverado 1500", 1500, 2011, loc="Reno, NV"),       # ~415 straight -> ~520 road, over the cap
        card("placeholder", "2011 Chevrolet Silverado 1500", 1, 2011),
        card("wanted", "WANTED 2011 Chevrolet Silverado 1500", 2000, 2011),
    ]
    picked, stats = collect.plan_reads("facebook", market + deals, CFG)
    assert [c.source_id for c in picked] == ["cheaper", "cheap"]
    assert stats["queued_deals"] == 2
    assert stats["cards"]["priced like a runner"] == 5
