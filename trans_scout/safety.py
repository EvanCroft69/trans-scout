"""Facebook account protection: daily scan and page-view budgets, warm-up, escalating backoff. Pure decisions
over counts read from the recorded scan data (scan_runs, search_log, read_log)."""
from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping


@dataclass(frozen=True)
class Usage:
    scans_today: int
    page_loads_today: int          # scan pages: searches + listings opened
    blocks_last_7d: int
    first_scan: datetime | None
    msg_pages_today: int = 0       # messaging pages: inbox checks, listing pages for offers, chat sends


def usage(conn: sqlite3.Connection, site: str, now: datetime) -> Usage:
    utc = lambda t: t.astimezone(timezone.utc).isoformat(timespec="seconds")  # noqa: E731  (db stores UTC)
    day = utc(now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0))   # local midnight
    week = utc(now - timedelta(days=7))
    one = lambda q, *a: conn.execute(q, a).fetchone()[0]  # noqa: E731
    first = one("SELECT min(started_at) FROM scan_runs WHERE site=?", site)
    return Usage(
        # Only scans that actually loaded pages count (a scan that crashed before its first search didn't).
        scans_today=one("SELECT count(*) FROM scan_runs r WHERE site=? AND started_at >= ? "
                        "AND EXISTS (SELECT 1 FROM search_log s WHERE s.run_id = r.id)", site, day),
        page_loads_today=one("SELECT count(*) FROM search_log s JOIN scan_runs r ON r.id=s.run_id "
                             "WHERE r.site=? AND r.started_at >= ?", site, day)
        + one("SELECT count(*) FROM read_log l JOIN scan_runs r ON r.id=l.run_id "
              "WHERE r.site=? AND l.read_at >= ?", site, day),
        blocks_last_7d=one("SELECT count(*) FROM scan_runs WHERE site=? AND status='blocked' AND started_at >= ?",
                           site, week)
        + one("SELECT count(*) FROM msg_page_log WHERE site=? AND kind='blocked' AND at >= ?", site, week),
        first_scan=datetime.fromisoformat(first) if first else None,
        msg_pages_today=one("SELECT count(*) FROM msg_page_log WHERE site=? AND kind != 'blocked' AND at >= ?",
                            site, day),
    )


def scans_allowed(u: Usage, cfg: Mapping[str, Any], now: datetime) -> int:
    s = cfg["facebook_safety"]
    warm = u.first_scan is None or now.astimezone() - u.first_scan < timedelta(days=s["warmup_days"])
    return s["warmup_scans_per_day"] if warm else s["max_scans_per_day"]


def page_budget(u: Usage, cfg: Mapping[str, Any]) -> int:
    """Scan pages left today."""
    return max(0, cfg["facebook_safety"]["max_page_loads_per_day"] - u.page_loads_today)


def msg_budget(u: Usage, cfg: Mapping[str, Any]) -> int:
    """Messaging pages left today. Kept separate so scans can never starve replies to sellers (and the other
    way round); inbox checks are the most ordinary thing a real account does."""
    return max(0, cfg["facebook_safety"]["max_message_pages_per_day"] - u.msg_pages_today)


def may_scan(u: Usage, cfg: Mapping[str, Any], now: datetime) -> tuple[bool, str]:
    if u.scans_today >= scans_allowed(u, cfg, now):
        return False, f"{u.scans_today} scans today (limit {scans_allowed(u, cfg, now)})"
    if page_budget(u, cfg) < 20:
        return False, f"{u.page_loads_today} page loads today (limit {cfg['facebook_safety']['max_page_loads_per_day']})"
    return True, "ok"


def backoff(u: Usage, cfg: Mapping[str, Any]) -> timedelta:
    steps = cfg["facebook_safety"]["backoff_hours"]
    return timedelta(hours=steps[min(max(u.blocks_last_7d, 1), len(steps)) - 1])


def in_hours(t: datetime, cfg: Mapping[str, Any]) -> bool:
    start, end = cfg["cadence"]["facebook_hours"]
    return start <= t.hour < end


def next_morning(now: datetime, cfg: Mapping[str, Any]) -> datetime:
    start, _ = cfg["cadence"]["facebook_hours"]
    day = now if now.hour < start else now + timedelta(days=1)
    return day.replace(hour=start, minute=random.randint(0, 45), second=0, microsecond=0)


def next_scan_at(now: datetime, cfg: Mapping[str, Any]) -> datetime:
    lo, hi = cfg["facebook_safety"]["gap_minutes"]
    nxt = now + timedelta(minutes=random.uniform(lo, hi))
    return nxt if in_hours(nxt, cfg) else next_morning(now, cfg)
