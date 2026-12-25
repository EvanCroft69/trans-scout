"""One full scan of one site: search, record, pick the real deals, read them, analyze, snapshot.

Everything the scan does is recorded (scan_runs, search_log, search_hits, card_log, read_log) so the search
plan, the deal filter and the resale model can be tuned from real outcomes. See trans_scout/report.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
from datetime import datetime, timezone
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping

from trans_scout import geo, hauler, market, photos, pipeline, sprinter
from trans_scout.analysis import fitment as fit
from trans_scout.collectors.base import BotCheck, browser, first_page
from trans_scout.collectors.facebook import is_candidate
from trans_scout.families import match as match_family
from trans_scout.models import Listing
from trans_scout.pricing.market_value import comp_group
from trans_scout.pricing.deal_filter import PROBLEM_WORDS, priority, score_card
from trans_scout.storage import db

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]


def is_preferred(title: str, year: int | None, f: Mapping[str, Any]) -> bool:
    """The vehicles the user picks to make offers on (deal_filter.preferred_*)."""
    lo, hi = f["preferred_years"]
    return bool(year and lo <= year <= hi and comp_group(fit.normalize_model(title)) in f["preferred_groups"])


def _collector(name: str, cfg: Mapping[str, Any]) -> Any:
    if name == "facebook":
        from trans_scout.collectors.facebook import FacebookCollector
        s = cfg["facebook_safety"]
        return FacebookCollector(tuple(s["search_pause"]), tuple(s["read_pause"]), s["empty_streak"],
                                 s.get("max_scrolls_per_scan", 400))
    if name == "ksl":
        raise ValueError("KSL is parked (it blocks automated browsers); see PLAN.md")
    raise ValueError(f"unknown collector {name!r}")


def _code_rev() -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _settings_snapshot(cfg: Mapping[str, Any]) -> str:
    keys = ("deal_filter", "market_value", "valuation", "repair", "profit", "transport", "home")
    return json.dumps({k: cfg[k] for k in keys if k in cfg}, default=dict)


def _store(conn, listing: Listing) -> int:
    """Upsert + geocode one listing; short transactions so the phone app never waits."""
    lid, _ = db.upsert_listing(conn, listing)
    conn.commit()
    if listing.location and db.get_listing(conn, lid)["lat"] is None:
        ll = geo.coords(conn, listing.location)
        if ll:
            db.set_coords(conn, lid, *ll)
        conn.commit()
    return lid


def plan_reads(name: str, run_id: int, cards: list[Listing], cfg: Mapping[str, Any],
               max_reads: int | None = None, reads: int | None = None) -> tuple[list[Listing], dict]:
    """Store every card, score each one with the deal filter, record the decision, pick the best to open."""
    conn = db.connect()
    try:
        values = pipeline.MarketValues(conn, cfg)
        key = lambda c: (re.sub(r"\W+", " ", c.title.lower()).strip(), c.price)  # noqa: E731
        reposts = Counter(key(c) for c in cards)
        scored: list[tuple[tuple, int, Listing]] = []           # (priority, card_log id, card)
        f = cfg["deal_filter"]
        problem_ids = db.problem_search_ids(conn, run_id)       # cards a problem-keyword search surfaced
        reasons: dict[str, int] = {}
        haulers: list[tuple[tuple, int, Listing]] = []         # capped below so failure leads keep their reads
        for card in cards:
            already_read = db.known_price(conn, name, card.source_id) == card.price
            lid = _store(conn, card)
            row = db.get_listing(conn, lid)
            miles = pipeline.miles_for(row, cfg)
            if sprinter.is_sprinter(card.title, card.year):         # Vans tab: its own rule, no repair math
                ok, why = sprinter.decide(card.price, miles, cfg)
                decision, reason = ("skip", "already read at this price") if already_read else \
                    (("open" if ok else "skip"), why)
                reasons[reason.split(" (")[0]] = reasons.get(reason.split(" (")[0], 0) + 1
                cid = db.log_card(conn, run_id, lid, price=card.price, year=card.year, model="sprinter",
                                  fixed_value=None, comps=0, ratio=None, profit_at_ask=None, road_miles=miles,
                                  decision=decision, reason=reason)
                if decision == "open":
                    scored.append((sprinter.priority(card.price), cid, card))
                continue
            if hauler.is_hauler(card.title):                    # Haulers tab: its own rule, no repair math
                ok, why = hauler.decide(card.title, card.price, miles, cfg)
                decision, reason = ("skip", "already read at this price") if already_read else \
                    (("open" if ok else "skip"), why)
                reasons[reason.split(" (")[0]] = reasons.get(reason.split(" (")[0], 0) + 1
                cid = db.log_card(conn, run_id, lid, price=card.price, year=card.year, model="hauler",
                                  fixed_value=None, comps=0, ratio=None, profit_at_ask=None, road_miles=miles,
                                  decision=decision, reason=reason)
                if decision == "open":
                    haulers.append((hauler.priority(card.title, card.price, cfg), cid, card))
                continue
            fam = match_family(card.title, card.year)
            if fam is not None:                                 # "Other deals": its own values and parts costs
                value, comps = values.family_value(fam, card.title, card.year, card.mileage)
                scope, cheapest = (True, ""), fam.cheapest_parts
            else:
                value, comps = values.fixed_value(card.title, card.year, card.mileage)
                scope = fit.card_in_scope(card.title, card.year)
                cheapest = fit.cheapest_repair(card.title, card.year, cfg["repair"])
            sc = score_card(title=card.title, price=card.price, road_miles=miles, fixed_value=value, cfg=cfg,
                            year=card.year, reposts=reposts[key(card)], scope=scope, cheapest_repair=cheapest,
                            problem_title=bool(PROBLEM_WORDS.search(card.title)))
            if already_read:
                decision, reason = "skip", "already read at this price"
            else:
                decision, reason = ("open" if sc.ok else "skip"), sc.reason
            bucket = reason.split(" (")[0]
            reasons[bucket] = reasons.get(bucket, 0) + 1
            cid = db.log_card(conn, run_id, lid, price=card.price, year=card.year,
                              model=fam.key if fam else fit.normalize_model(card.title), fixed_value=value,
                              comps=comps,
                              ratio=sc.ratio, profit_at_ask=sc.profit_at_ask, road_miles=miles,
                              decision=decision, reason=reason)
            if decision == "open":
                pri = priority(problem_title=bool(PROBLEM_WORDS.search(card.title)),
                               problem_search=card.source_id in problem_ids, ratio=sc.ratio,
                               profit=sc.profit_at_ask, cheap_ratio=f["cheap_ratio"],
                               preferred=is_preferred(card.title, card.year, f), max_pay=sc.max_pay)
                if pri[0] == 0 and (sc.ratio or 1) > f["max_ratio_no_signal"]:
                    continue                                    # priced near a runner, nothing says it's broken
                scored.append((pri, cid, card))
        haulers.sort(key=lambda x: x[0], reverse=True)
        scored += haulers[:cfg["hauler"]["max_reads_per_scan"]]
        scored.sort(key=lambda x: x[0], reverse=True)
        budget = reads or cfg["deal_filter"]["max_reads_per_scan"]
        if max_reads is not None and max_reads < budget:
            log.warning("%s: daily page budget leaves %d reads", name, max_reads)
            budget = max_reads
        picked = []
        for rank, (profit, cid, card) in enumerate(scored[:budget], 1):
            db.mark_picked(conn, cid, rank)
            picked.append(card)
            log.info("open #%d: %s $%s (%s)", rank, card.title, card.price,
                     {9: "sprinter", 8: "hauler"}.get(profit[0]) or f"tier {profit[0]}, max pay ${profit[1]}")
        conn.commit()
        return picked, {"cards": len(cards), "decisions": reasons, "worth_opening": len(scored),
                        "opened": len(picked)}
    finally:
        conn.close()


def store_and_analyze(name: str, run_id: int, listings: list[Listing], cfg: Mapping[str, Any]) -> dict:
    conn = db.connect()
    try:
        ids = [_store(conn, listing) for listing in listings]
        db.expire_stale(conn, name)
        conn.commit()
        stats = pipeline.run(conn, cfg, limit=200)
        for lid, listing in zip(ids, listings):
            db.log_read(conn, run_id, lid)
            photos.cache(lid, listing.photos)       # Facebook photo links expire; keep copies while fresh
        conn.commit()
        return stats
    finally:
        conn.close()


def plan_searches_done(conn, run_id: int) -> list:
    return conn.execute("SELECT id FROM search_log WHERE run_id=?", (run_id,)).fetchall()


def _first_scan_today(name: str, run_id: int) -> bool:
    """True when no earlier scan today ran the family market sample (it runs once a day)."""
    from trans_scout.collectors.facebook import FAMILY_MARKET_SEARCHES
    slugs = sorted({s.target for s in FAMILY_MARKET_SEARCHES})
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    since = midnight.astimezone(timezone.utc).isoformat(timespec="seconds")
    with db.session() as conn:
        n = conn.execute("SELECT count(*) FROM scan_runs r WHERE site=? AND id != ? AND started_at >= ? AND EXISTS "
                         "(SELECT 1 FROM search_log s WHERE s.run_id=r.id AND s.kind='market' "
                         f"AND s.target IN ({','.join('?' * len(slugs))}))",
                         (name, run_id, since, *slugs)).fetchone()[0]
    return n == 0


def _carried_bands(name: str) -> list:
    """Cheapest-first bands the latest finished scan today had to cut off (page cap or budget), to finish next."""
    from trans_scout.collectors.facebook import Search
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    since = midnight.astimezone(timezone.utc).isoformat(timespec="seconds")
    with db.session() as conn:
        row = conn.execute("SELECT stats FROM scan_runs WHERE site=? AND started_at >= ? AND stats IS NOT NULL "
                           "AND json_extract(stats, '$.cut_off') IS NOT NULL ORDER BY id DESC LIMIT 1",
                           (name, since)).fetchone()
    if not row:
        return []
    fields = set(Search.__dataclass_fields__)
    return [Search(**{k: v for k, v in d.items() if k in fields}) for d in json.loads(row[0])["cut_off"]]


def _notify(cfg: Mapping[str, Any]) -> int:
    from trans_scout.scheduler import notify_new_haulers, notify_new_leads, notify_new_vans
    return notify_new_leads(cfg) + notify_new_vans(cfg) + notify_new_haulers(cfg)


def _finish(run_id: int, name: str, status: str, stats: dict) -> None:
    with db.session() as conn:
        db.finish_run(conn, run_id, status, stats)
        if status == "ok":
            db.save_scan(conn, name, stats, market.snapshot(conn, name))


async def run_collector(name: str, cfg: Mapping[str, Any], *, read: bool = True,
                        page_budget: int | None = None) -> dict[str, Any]:
    """One scan. page_budget caps page loads (searches + listing views) for account safety."""
    collector = _collector(name, cfg)
    with db.session() as conn:
        run_id = db.start_run(conn, name, _code_rev(), _settings_snapshot(cfg))
    stats: dict[str, Any] = {"site": name, "run_id": run_id, "blocked": False}
    log_conn = db.connect()

    def on_search(search, found, seconds, error):
        hits = [(c.source_id, c.price, is_candidate(c)) for c in found]
        db.log_search(log_conn, run_id, {**asdict(search), "url": search.url()}, hits, seconds, error)
        log_conn.commit()

    try:
        async with browser(name) as ctx:
            page = await first_page(ctx)
            sweep = await asyncio.to_thread(_first_scan_today, name, run_id)
            log.info("%s: %s", name, "daily full sweep" if sweep else "newest-first scan")
            if sweep and hasattr(collector, "scrolls_left"):
                collector.scrolls_left = cfg["facebook_safety"].get("max_scrolls_per_sweep", collector.scrolls_left)
            f = cfg["deal_filter"]
            reads = f.get("max_reads_per_sweep", f["max_reads_per_scan"]) if sweep else f["max_reads_per_scan"]
            resume = [] if sweep else await asyncio.to_thread(_carried_bands, name)
            if resume:
                log.info("%s: finishing %d band(s) cut off earlier today", name, len(resume))
            cards = await collector.search(page, on_search, budget=page_budget, sweep=sweep,
                                           reserve=reads, resume=resume)
            stats["cut_off"] = [asdict(s) for s in getattr(collector, "cut_offs", [])]
            max_reads = None
            if page_budget is not None:
                max_reads = max(0, page_budget - len(plan_searches_done(log_conn, run_id)))
            picked, plan = await asyncio.to_thread(plan_reads, name, run_id, cards, cfg, max_reads, reads)
            stats.update(plan)
            details = await collector.read(page, picked) if read else []
        stats.update(await asyncio.to_thread(store_and_analyze, name, run_id, details, cfg))
        stats["pushed"] = await asyncio.to_thread(_notify, cfg)
        await asyncio.to_thread(_finish, run_id, name, "ok", stats)
    except BotCheck as exc:
        log.warning("%s: %s", name, exc)
        stats["blocked"] = True
        stats["block_reason"] = str(exc)
        await asyncio.to_thread(_finish, run_id, name, "blocked", stats)
    except Exception as exc:
        stats["error"] = f"{type(exc).__name__}: {exc}"[:300]
        await asyncio.to_thread(_finish, run_id, name, "error", stats)
        raise
    finally:
        log_conn.close()
    return stats
