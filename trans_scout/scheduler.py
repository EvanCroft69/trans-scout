"""Runs collectors on the cadence in settings.toml, backs off on bot checks, pushes hot leads."""
from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import datetime, timedelta
from typing import Any, Mapping

from trans_scout.collect import run_collector
from trans_scout.notify.ntfy import push
from trans_scout.storage import db

log = logging.getLogger(__name__)
BACKOFF = {"ksl": timedelta(hours=2), "facebook": timedelta(hours=6)}


def next_delay(site: str, cfg: Mapping[str, Any], now: datetime) -> timedelta:
    c = cfg["cadence"]
    if site == "ksl":
        return timedelta(minutes=c["ksl"] * random.uniform(0.8, 1.3))
    minutes = random.uniform(c["facebook_min"], c["facebook_max"])
    start, end = c["facebook_hours"]
    nxt = now + timedelta(minutes=minutes)
    if not (start <= nxt.hour < end):
        day = nxt if nxt.hour >= start else nxt - timedelta(days=1)
        morning = (day + timedelta(days=1)).replace(hour=start, minute=random.randint(0, 40), second=0)
        return morning - now
    return nxt - now


def is_hot(row: Any) -> bool:
    """Hot = profitable even at the seller's asking price."""
    v = json.loads(row["valuation"] or "{}")
    if not v or row["price"] is None:
        return False
    return v["fast_sale"] - v["repair"] - v["transport"] - v["selling"] - row["price"] >= v["min_profit"]


def notify_new_leads(cfg: Mapping[str, Any]) -> int:
    sent = 0
    with db.session() as conn:
        for row in db.unnotified_targets(conn):
            v = json.loads(row["valuation"] or "{}")
            hot = is_hot(row)
            if hot:
                ok = push(f"Hot lead: {row['title']}",
                          f"Asking ${row['price']:,} · open ${v.get('opening', 0):,} · {row['location'] or ''}",
                          cfg, path=f"/listing/{row['id']}", priority="high")
                if not ok:
                    continue      # retry next run
                sent += 1
            # Not hot: marked so it is not re-checked; a price change clears the mark (db.upsert_listing).
            db.mark_notified(conn, row["id"])
    return sent


async def run_forever(cfg: Mapping[str, Any]) -> None:
    start = datetime.now()
    start_hour, end_hour = cfg["cadence"]["facebook_hours"]
    fb_first = start + timedelta(minutes=5)
    if not (start_hour <= fb_first.hour < end_hour):
        fb_first = start + next_delay("facebook", cfg, start)
    due = {k: v for k, v in {"ksl": start, "facebook": fb_first}.items() if k in cfg["sources"]["enabled"]}
    if not due:
        raise SystemExit("no sources enabled in settings.toml [sources]")
    while True:
        now = datetime.now()
        site = min(due, key=due.get)
        if due[site] > now:
            await asyncio.sleep(min(60, (due[site] - now).total_seconds()))
            continue
        try:
            stats = await run_collector(site, cfg)
            log.info("run %s: %s", site, stats)
            if stats.get("blocked"):
                await asyncio.to_thread(
                    push, f"{site.upper()} needs you",
                    f"{site} showed a bot check. Run: python -m trans_scout login {site}", cfg, priority="high")
                due[site] = datetime.now() + BACKOFF[site]
                continue
            await asyncio.to_thread(notify_new_leads, cfg)
        except Exception:  # keep the loop alive; the next run retries
            log.exception("run %s failed", site)
        due[site] = datetime.now() + next_delay(site, cfg, datetime.now())
