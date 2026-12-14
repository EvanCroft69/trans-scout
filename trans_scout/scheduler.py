"""Runs collectors on the cadence in settings.toml, backs off on bot checks, pushes hot leads."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Mapping

from trans_scout import safety
from trans_scout.collect import run_collector
from trans_scout.notify.ntfy import push
from trans_scout.storage import db

log = logging.getLogger(__name__)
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
    """Facebook only (KSL parked). Every scan is gated by trans_scout.safety: hours, daily scan and page-view
    caps, warm-up week, and escalating backoff after any block or quiet throttling."""
    if "facebook" not in cfg["sources"]["enabled"]:
        raise SystemExit("facebook is not enabled in settings.toml [sources]")
    now = datetime.now()
    due = now + timedelta(minutes=5) if safety.in_hours(now, cfg) else safety.next_morning(now, cfg)
    while True:
        now = datetime.now()
        if due > now:
            await asyncio.sleep(min(60, (due - now).total_seconds()))
            continue
        if not safety.in_hours(now, cfg):
            due = safety.next_morning(now, cfg)
            continue
        with db.session() as conn:
            use = safety.usage(conn, "facebook", now)
        ok, why = safety.may_scan(use, cfg, now)
        if not ok:
            log.info("facebook: daily limit reached (%s); next scan tomorrow", why)
            due = safety.next_morning(now + timedelta(hours=1), cfg)
            continue
        try:
            stats = await run_collector("facebook", cfg, page_budget=safety.page_budget(use, cfg))
            log.info("run facebook: %s", stats)
            if stats.get("blocked"):
                with db.session() as conn:
                    wait = safety.backoff(safety.usage(conn, "facebook", datetime.now()), cfg)
                await asyncio.to_thread(
                    push, "Facebook pushed back",
                    f"{stats.get('block_reason', 'bot check')}. Scanning paused {int(wait.total_seconds() // 3600)} h. "
                    "If it asks you to log in or confirm it's you: python -m trans_scout login facebook",
                    cfg, priority="high")
                due = datetime.now() + wait
                continue
            await asyncio.to_thread(notify_new_leads, cfg)
        except Exception:  # keep the loop alive; the next scan retries
            log.exception("facebook scan failed")
        due = safety.next_scan_at(datetime.now(), cfg)
