"""Runs collectors on the cadence in settings.toml, backs off on bot checks, pushes hot leads."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Mapping

from trans_scout import safety
from trans_scout.collect import run_collector
from trans_scout.negotiation import runner as messaging
from trans_scout.notify.ntfy import push
from trans_scout.storage import db

log = logging.getLogger(__name__)
def is_hot(row: Any) -> bool:
    """Hot = profitable even at the seller's asking price."""
    v = json.loads(row["valuation"] or "{}")
    if not v or row["price"] is None:
        return False
    return v["fast_sale"] - v["repair"] - v["transport"] - v["selling"] - row["price"] >= v["min_profit"]


def worth_alert(v: Mapping[str, Any], cfg: Mapping[str, Any]) -> bool:
    """A confirmed lead buzzes the phone only with real room: a target we'd actually offer, and Top-deal profit
    bought at that target."""
    if not v or v.get("target", 0) < cfg["alerts"]["min_target"]:
        return False
    profit = v["fast_sale"] - v["repair"] - v["transport"] - v["selling"] - v["target"]
    return profit >= cfg["app"]["featured_min_profit"]


def failure_label(a: Mapping[str, Any]) -> str:
    """Plain words for what failed, for the alert text."""
    parts = []
    if a.get("trans_failure") == "yes":
        parts.append("transmission")
    if a.get("afm_failure") == "yes":
        parts.append("AFM/lifters")
    parts += [str(f).replace("_", " ") for f in (a.get("failures") or []) if str(f) not in ("trans", "afm")]
    if "trans" in (a.get("failures") or []) and "transmission" not in parts:
        parts.insert(0, "transmission")
    return ", ".join(parts) or "mechanical failure"


def notify_copart(cfg: Mapping[str, Any]) -> int:
    """One push per newly qualifying Copart lot, with its lot number."""
    from trans_scout.copart_scan import lot_row
    sent = 0
    with db.session() as conn:
        for row in db.copart_unnotified(conn):
            r = lot_row(row)
            name = f"{r['year']} {r['make'].title()} {r['model'].title()} {r['trim']}".strip()
            if push(f"Copart lot {r['lot']}", f"{name}, {r['yard'].title()}. {r['signal']}. "
                    f"Bid up to ${r['max_bid']:,}", cfg, path="/copart"):
                db.mark_copart_notified(conn, r["lot"])
                sent += 1
    return sent


def copart_next(now: datetime, cfg: Mapping[str, Any]) -> datetime:
    """Copart checks spread evenly over its hours (scans_per_day between hours[0] and hours[1])."""
    c = cfg["copart"]
    lo, hi = c["hours"]
    step = timedelta(hours=(hi - lo) / max(1, c["scans_per_day"]))
    nxt = now + step
    if nxt.hour >= hi or nxt.date() != now.date():
        nxt = (now + timedelta(days=1)).replace(hour=lo, minute=15, second=0, microsecond=0)
    elif nxt.hour < lo:
        nxt = nxt.replace(hour=lo, minute=15, second=0, microsecond=0)
    return nxt


def notify_new_leads(cfg: Mapping[str, Any]) -> int:
    """Push every new lead (a price change makes it new again). Hot = profitable even at the asking price."""
    sent = 0
    with db.session() as conn:
        for row in db.unnotified_targets(conn):
            v = json.loads(row["valuation"] or "{}")
            hot = is_hot(row)
            if not hot and not worth_alert(v, cfg):
                db.mark_notified(conn, row["id"])     # stays in the app; a price drop makes it new again
                continue
            failure = failure_label(json.loads(row["analysis"] or "{}"))
            ok = push(f"{'HOT ' if hot else ''}Lead: {row['title']}",
                      f"Asking ${row['price']:,} · offer ${v.get('opening', 0):,} → target ${v.get('target', 0):,} "
                      f"· walk away ${v.get('walk_away', 0):,} · {row['location'] or ''} ({failure})",
                      cfg, path=f"/listing/{row['id']}", priority="high" if hot else "default")
            if not ok:
                continue      # push failed: retry next scan
            db.mark_notified(conn, row["id"])
            sent += 1
    return sent


def notify_new_vans(cfg: Mapping[str, Any]) -> int:
    """Push each new Sprinter van asking sprinter.push_max or less (once per listing). Pricier ones only show
    on the Vans tab."""
    from trans_scout import sprinter
    s, sent = cfg["sprinter"], 0
    with db.session() as conn:
        for row in db.sprinter_rows(conn, s["max_ask"]):
            if row["notified_at"] or not sprinter.is_sprinter(row["title"], row["year"]) or sprinter.is_junk(row["description"]):
                continue
            if row["road_miles"] is not None and row["road_miles"] > cfg["deal_filter"]["max_road_miles"]:
                continue
            if row["price"] > s["push_max"]:
                db.mark_notified(conn, row["id"])
                continue
            notes = ", ".join(label for _, label in sprinter.conditions(f"{row['title']}\n{row['description'] or ''}"))
            if not push(f"Sprinter: {row['title']}", f"Asking ${row['price']:,} · {row['location'] or ''}"
                        + (f" · {notes}" if notes else ""), cfg, path="/vans"):
                continue
            db.mark_notified(conn, row["id"])
            sent += 1
    return sent


def notify_new_haulers(cfg: Mapping[str, Any]) -> int:
    """Push each new car hauler that fits a Suburban and asks hauler.push_max or less (once per listing). The rest
    only show on the Haulers tab."""
    from trans_scout import hauler
    h, sent = cfg["hauler"], 0
    with db.session() as conn:
        for row in db.hauler_rows(conn, h["max_ask"]):
            if row["notified_at"] or not row["description"] or not hauler.is_hauler(row["title"]) \
                    or hauler.is_junk(row["description"]):
                continue                                # wait until the ad is read
            if row["road_miles"] is not None and row["road_miles"] > h["max_road_miles"]:
                continue
            text = f"{row['title']}\n{row['description']}"
            verdict, why = hauler.fit(text, cfg)
            if verdict != "fits" or row["price"] > h["push_max"]:
                db.mark_notified(conn, row["id"])
                continue
            notes = ", ".join(label for _, label, _ in hauler.features(text))
            if not push(f"Car hauler: {row['title']}", f"Asking ${row['price']:,} · {why} · {row['location'] or ''}"
                        + (f" · {notes}" if notes else ""), cfg, path="/haulers"):
                continue
            db.mark_notified(conn, row["id"])
            sent += 1
    return sent


async def run_forever(cfg: Mapping[str, Any]) -> None:
    """Facebook only (KSL parked). Every scan is gated by trans_scout.safety: hours, daily scan and page-view
    caps, warm-up week, and escalating backoff after any block or quiet throttling."""
    if "facebook" not in cfg["sources"]["enabled"]:
        raise SystemExit("facebook is not enabled in settings.toml [sources]")
    now = datetime.now()
    due = now + timedelta(minutes=5) if safety.in_hours(now, cfg) else safety.next_morning(now, cfg)
    msg_due = now + timedelta(minutes=2)
    scan_delayed = 0.0                                   # minutes this scan has waited for a live conversation
    copart_due = now + timedelta(minutes=1)
    while True:
        now = datetime.now()
        if copart_due <= now:
            lo, hi = cfg["copart"]["hours"]
            if lo <= now.hour < hi:
                try:
                    from trans_scout.copart_scan import run_copart
                    log.info("run copart: %s", await run_copart(cfg))
                    notify_copart(cfg)
                except Exception:  # keep the loop alive
                    log.exception("copart scan failed")
            copart_due = copart_next(datetime.now(), cfg)
            continue
        hot = messaging.is_hot(cfg, now)
        if hot and msg_due > messaging.next_check(now, cfg, hot=True):
            msg_due = messaging.next_check(now, cfg, hot=True)   # a seller just replied: answer within minutes
        if due <= now and hot and scan_delayed < cfg["messaging"]["hot_max_scan_delay"]:
            due = now + timedelta(minutes=10)            # don't disappear into a 35-minute scan mid-conversation
            scan_delayed += 10
            log.info("scan held 10 min for a live conversation")
        if due > now and msg_due <= now:
            msg_due = messaging.next_check(now, cfg, hot=hot)
            try:
                mstats = await messaging.tick(cfg)
                if mstats.get("sent") or mstats.get("drafted"):
                    log.info("messaging: %s", mstats)
                if mstats.get("blocked"):
                    with db.session() as conn:
                        wait = safety.backoff(safety.usage(conn, "facebook", datetime.now()), cfg)
                    due = max(due, datetime.now() + wait)
                    msg_due = datetime.now() + wait
            except Exception:  # keep the loop alive
                log.exception("messaging pass failed")
            continue
        if due > now:
            await asyncio.sleep(min(60, (due - now).total_seconds(), max(1, (msg_due - now).total_seconds())))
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
        scan_delayed = 0.0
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
                msg_due = due
                continue
        except Exception:  # keep the loop alive; the next scan retries
            log.exception("facebook scan failed")
        due = safety.next_scan_at(datetime.now(), cfg)
