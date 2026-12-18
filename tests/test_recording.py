import json
"""The tuning data recorded for each scan is complete and consistent, and the report's checks catch gaps."""
import pytest

from trans_scout import collect, geo, pipeline, report
from trans_scout.config import settings
from trans_scout.models import Analysis, Listing, Source, Verdict
from trans_scout.storage import db

CFG = settings()


def card(sid, title, price, year):
    return Listing(Source.FACEBOOK, sid, f"https://fb/{sid}", title, price, year=year, location="Provo, UT")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "r.db")
    monkeypatch.setattr(geo, "coords", lambda conn, place: (40.23, -111.66))
    monkeypatch.setattr(pipeline.reader, "analyze",
                        lambda listing, cfg: (Analysis(trans_failure=Verdict.YES, summary="bad trans"), False))


def search(kind="deal", target="chevrolet-silverado"):
    return {"kind": kind, "target": target, "min_year": 2007, "max_year": 2014, "min_price": 400,
            "max_price": 6000, "sort": "price_ascend", "url": "u"}


def test_full_run_recorded_and_checks_pass(env):
    market = [card(f"m{i}", "2011 Chevrolet Silverado 1500", p, 2011) for i, p in enumerate((7000, 8000, 8500, 9000))]
    deal = card("d1", "2010 Chevrolet Silverado 1500", 1500, 2010)
    junk = card("x1", "2010 Chevrolet silverado OEM stereo", 500, 2010)      # out of scope
    with db.session() as conn:
        run = db.start_run(conn, "facebook", "abc", "{}")
        db.log_search(conn, run, search(), [(c.source_id, c.price, c is not junk) for c in market + [deal, junk]],
                      12.3, None)
    picked, stats = collect.plan_reads("facebook", run, market + [deal], CFG)
    detail = card("d1", "2010 Chevrolet Silverado 1500", 1500, 2010)
    detail = Listing(**{**detail.__dict__, "description": "needs transmission, slips"})
    stats.update(collect.store_and_analyze("facebook", run, [detail], CFG))
    collect._finish(run, "facebook", "ok", stats)
    with db.session() as conn:
        assert report.checks(conn, run) == []
        r = report.report(conn, 5)
        assert r["reads"]["n"] == 1 and r["reads"]["failed"] == 1 and r["pick_precision"] == 1.0
        assert r["searches"][0]["picked"] == 1 and r["searches"][0]["avg_in_scope"] == 5
        rr = conn.execute("SELECT * FROM read_log WHERE run_id=?", (run,)).fetchone()
        assert rr["trans_failure"] == "yes" and rr["desc_chars"] > 0 and rr["summary"] == "bad trans"
        run_row = conn.execute("SELECT * FROM scan_runs WHERE id=?", (run,)).fetchone()
        assert run_row["status"] == "ok" and run_row["code_rev"] == "abc" and run_row["finished_at"]


def test_checks_flag_missing_data(env):
    with db.session() as conn:
        run = db.start_run(conn, "facebook", None, "{}")
        db.log_search(conn, run, search(), [("a", 1000, True)], 1.0, None)
        db.log_search(conn, run, search(target="gmc-yukon"), [], 1.0, "TimeoutError")
        db.finish_run(conn, run, "ok", {"opened": 1})
        problems = report.checks(conn, run)
    assert any("errored" in p for p in problems)
    assert any("card decisions" in p for p in problems)


def test_comps_ignore_deal_search_listings(env):
    with db.session() as conn:
        run = db.start_run(conn, "facebook", None, "{}")
        for sid, price, kind in (("m1", 12000, "market"), ("m2", 13000, "market"), ("d1", 1500, "deal")):
            db.upsert_listing(conn, card(sid, "2012 GMC Yukon SLT", price, 2012))
            db.log_search(conn, run, search(kind=kind), [(sid, price, True)], 1.0, None)
        prices = sorted(r["price"] for r in db.market_comp_rows(conn))
    assert prices == [12000, 13000]


VAL = ('{"fast_sale": 9000, "repair": 1500, "transport": 34, "selling": 150, "min_profit": 2700,'
       ' "walk_away": 4616, "target": 2000, "opening": 1400}')


def _lead(conn, sid, verified, val=VAL):
    lid, _ = db.upsert_listing(conn, card(sid, "2012 GMC Yukon SLT", 2800, 2012))
    a = {"trans_failure": "yes", "failures": []}
    if verified is not None:
        a["verified"] = verified
    conn.execute("UPDATE listings SET is_target=1, valuation=?, analysis=? WHERE id=?", (val, json.dumps(a), lid))
    return lid


def test_every_confirmed_lead_is_pushed_once(env, monkeypatch):
    from trans_scout import scheduler
    sent = []
    monkeypatch.setattr(scheduler, "push", lambda title, body, cfg, **kw: sent.append((title, body, kw)) or True)
    with db.session() as conn:
        _lead(conn, "t1", True)
    assert scheduler.notify_new_leads(CFG) == 1 and "Lead" in sent[0][0]
    assert "transmission" in sent[0][1]
    assert scheduler.notify_new_leads(CFG) == 0          # only once


def test_unconfirmed_leads_stay_in_the_app(env, monkeypatch):
    """Leads that failed the strict second read, or haven't had it yet, never buzz the phone."""
    from trans_scout import scheduler
    sent = []
    monkeypatch.setattr(scheduler, "push", lambda title, body, cfg, **kw: sent.append(title) or True)
    with db.session() as conn:
        failed = _lead(conn, "t2", False)
        pending = _lead(conn, "t3", None)
    assert scheduler.notify_new_leads(CFG) == 0 and sent == []
    with db.session() as conn:                            # the second read later confirms one: it pushes then
        conn.execute("UPDATE listings SET analysis=json_set(analysis,'$.verified',json('true')) WHERE id=?", (pending,))
    assert scheduler.notify_new_leads(CFG) == 1
    with db.session() as conn:
        assert conn.execute("SELECT notified_at FROM listings WHERE id=?", (failed,)).fetchone()[0] is None


def test_cut_off_bands_carry_to_the_next_scan_today(env):
    from dataclasses import asdict
    from trans_scout.collectors.facebook import DEAL_SEARCHES, Search
    left = Search(**{**asdict(DEAL_SEARCHES[0]), "min_price": 4901})
    with db.session() as conn:
        old = db.start_run(conn, "facebook", "x", "{}")
        db.finish_run(conn, old, "ok", {"cut_off": [asdict(left)]})
        conn.execute("UPDATE scan_runs SET started_at='2000-01-01T00:00:00+00:00' WHERE id=?", (old,))
        conn.commit()
        assert collect._carried_bands("facebook") == []                 # yesterday's leftovers don't count
        run = db.start_run(conn, "facebook", "x", "{}")
        db.finish_run(conn, run, "ok", {"cut_off": [asdict(left)]})
        conn.commit()
        assert collect._carried_bands("facebook") == [left]
        later = db.start_run(conn, "facebook", "x", "{}")
        db.finish_run(conn, later, "ok", {"cut_off": []})               # the next scan finished them
        conn.commit()
        assert collect._carried_bands("facebook") == []
        db.start_run(conn, "facebook", "x", "{}")                       # still running: no stats yet
        conn.commit()
        assert collect._carried_bands("facebook") == []


def test_confirmed_leads_with_no_room_to_buy_stay_quiet(env, monkeypatch):
    """The 2011 Tahoe: confirmed, but a $100 target leaves nothing to offer. Only real money buzzes the phone."""
    from trans_scout import scheduler
    sent = []
    monkeypatch.setattr(scheduler, "push", lambda title, body, cfg, **kw: sent.append(title) or True)
    thin = ('{"fast_sale": 3781, "repair": 1000, "transport": 290, "selling": 150, "min_profit": 2000,'
            ' "walk_away": 330, "target": 100, "opening": 100}')
    with db.session() as conn:
        quiet = _lead(conn, "t5", True, thin)
        _lead(conn, "t6", True)
    assert scheduler.notify_new_leads(CFG) == 1 and len(sent) == 1
    with db.session() as conn:
        assert conn.execute("SELECT notified_at FROM listings WHERE id=?", (quiet,)).fetchone()[0]   # not rechecked


def test_sweep_reads_more_than_a_quick_scan(env):
    cards = [card(f"s{i}", "2016 Chevrolet Silverado 1500 needs transmission", 4000, 2016) for i in range(60)]
    cards = [c.__class__(**{**c.__dict__, "title": f"{c.title} #{i}"}) for i, c in enumerate(cards)]
    with db.session() as conn:
        run = db.start_run(conn, "facebook", "x", "{}")
    picked, _ = collect.plan_reads("facebook", run, cards, CFG, None, 50)
    assert len(picked) == 50
    with db.session() as conn:
        run2 = db.start_run(conn, "facebook", "x", "{}")
    fresh = [c.__class__(**{**c.__dict__, "source_id": "n" + c.source_id}) for c in cards]
    picked, _ = collect.plan_reads("facebook", run2, fresh, CFG)
    assert len(picked) == CFG["deal_filter"]["max_reads_per_scan"]
