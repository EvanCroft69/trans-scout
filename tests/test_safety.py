from datetime import datetime, timedelta, timezone

import pytest

from trans_scout import safety
from trans_scout.config import settings
from trans_scout.storage import db

CFG = settings()
NOON = datetime(2026, 12, 20, 12, 0)


def U(scans=0, pages=0, blocks=0, first_days_ago=30):
    first = (NOON - timedelta(days=first_days_ago)).astimezone() if first_days_ago is not None else None
    return safety.Usage(scans, pages, blocks, first)


def test_warmup_week_has_fewer_scans():
    assert safety.scans_allowed(U(first_days_ago=2), CFG, NOON) == CFG["facebook_safety"]["warmup_scans_per_day"]
    assert safety.scans_allowed(U(first_days_ago=None), CFG, NOON) == CFG["facebook_safety"]["warmup_scans_per_day"]
    assert safety.scans_allowed(U(first_days_ago=30), CFG, NOON) == CFG["facebook_safety"]["max_scans_per_day"]


def test_daily_caps():
    cap = CFG["facebook_safety"]["max_page_loads_per_day"]
    assert safety.may_scan(U(), CFG, NOON)[0]
    assert not safety.may_scan(U(scans=CFG["facebook_safety"]["max_scans_per_day"]), CFG, NOON)[0]
    assert not safety.may_scan(U(pages=cap - 5), CFG, NOON)[0]
    assert safety.page_budget(U(pages=100), CFG) == cap - 100


def test_backoff_escalates():
    hours = CFG["facebook_safety"]["backoff_hours"]
    assert [safety.backoff(U(blocks=n), CFG) for n in (1, 2, 3, 9)] == [timedelta(hours=h) for h in
                                                                       (hours[0], hours[1], hours[2], hours[2])]


def test_schedule_stays_in_hours_and_gaps():
    lo, hi = CFG["facebook_safety"]["gap_minutes"]
    nxt = safety.next_scan_at(NOON, CFG)
    assert timedelta(minutes=lo) <= nxt - NOON <= timedelta(minutes=hi)
    late = datetime(2026, 12, 20, 21, 30)
    nxt = safety.next_scan_at(late, CFG)
    assert nxt.date() == late.date() + timedelta(days=1) and nxt.hour == CFG["cadence"]["facebook_hours"][0]
    early = datetime(2026, 12, 20, 3, 0)
    assert safety.next_morning(early, CFG).date() == early.date()


def test_usage_counts_from_recorded_scans(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "s.db")
    with db.session() as conn:
        run = db.start_run(conn, "facebook", None, "{}")
        db.log_search(conn, run, {"kind": "deal", "target": "t", "min_year": 1, "max_year": 2, "min_price": 1,
                                  "max_price": 2, "sort": "s", "url": "u"}, [], 1.0, None)
        db.finish_run(conn, run, "blocked", {})
        crashed = db.start_run(conn, "facebook", None, "{}")          # died before its first search
        db.finish_run(conn, crashed, "error", {})
        u = safety.usage(conn, "facebook", datetime.now())
    assert u.scans_today == 1 and u.page_loads_today == 1 and u.blocks_last_7d == 1 and u.first_scan


@pytest.mark.parametrize("text", ["You're going too fast", "Please confirm it's you", "You’re Temporarily Blocked"])
def test_warning_pages_stop_the_scan(text):
    from trans_scout.collectors.base import BotCheck
    from trans_scout.collectors.facebook import check_blocked
    with pytest.raises(BotCheck):
        check_blocked(text, "https://www.facebook.com/marketplace/x")


def test_empty_streak_stops_scan(monkeypatch):
    import asyncio
    from trans_scout.collectors import facebook as fb
    from trans_scout.collectors.base import BotCheck

    async def no_pause(*a):
        return None

    async def empty(self, page, search):
        return []
    monkeypatch.setattr(fb, "pause", no_pause)
    monkeypatch.setattr(fb.FacebookCollector, "_search", empty)
    seen = []
    with pytest.raises(BotCheck):
        asyncio.run(fb.FacebookCollector(empty_streak=3).search(None, lambda *a: seen.append(a)))
    assert len(seen) == 3


def test_day_starts_at_local_midnight_even_when_given_utc(tmp_path, monkeypatch):
    import os, time
    from datetime import datetime, timezone
    from trans_scout.storage import db
    from trans_scout import safety
    monkeypatch.setenv("TZ", "America/Denver"); time.tzset()
    try:
        conn = db.connect(tmp_path / "s.db")
        # A scan at 4pm Mountain (23:00 UTC) still counts at 6pm Mountain (01:00 UTC the next day).
        conn.execute("INSERT INTO scan_runs (site, started_at, status, settings) VALUES ('facebook', '2026-12-14T23:00:00+00:00', 'ok', '{}')")
        rid = conn.execute("SELECT max(id) FROM scan_runs").fetchone()[0]
        conn.execute("INSERT INTO search_log (run_id, kind, target, url, cards, in_scope) VALUES (?, 'deal', 'gmc', 'u', 1, 1)", (rid,))
        u = safety.usage(conn, "facebook", datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc))
        assert u.scans_today == 1
    finally:
        monkeypatch.delenv("TZ"); time.tzset()
