"""One scan of one site: whole-market search, pick the real deals, read them, analyze, snapshot."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping

from trans_scout import geo, market, pipeline
from trans_scout.collectors.base import BotCheck, browser, first_page
from trans_scout.models import Listing
from trans_scout.pricing.deal_filter import CardScore, score_card
from trans_scout.storage import db

log = logging.getLogger(__name__)


def _collector(name: str) -> Any:
    if name == "facebook":
        from trans_scout.collectors.facebook import FacebookCollector
        return FacebookCollector()
    if name == "ksl":
        raise ValueError("KSL is parked (it blocks automated browsers); see PLAN.md")
    raise ValueError(f"unknown collector {name!r}")


def _store(conn, listings: list[Listing]) -> dict[str, int]:
    """Upsert + geocode, one short transaction per listing so the phone app never waits."""
    stats = {"seen": 0, "new": 0}
    for listing in listings:
        lid, is_new = db.upsert_listing(conn, listing)
        conn.commit()
        stats["seen"] += 1
        stats["new"] += is_new
        if listing.location and db.get_listing(conn, lid)["lat"] is None:
            ll = geo.coords(conn, listing.location)
            if ll:
                db.set_coords(conn, lid, *ll)
            conn.commit()
    return stats


def plan_reads(name: str, cards: list[Listing], cfg: Mapping[str, Any]) -> tuple[list[Listing], dict[str, Any]]:
    """Store every card (market snapshot), then choose which ones are worth opening."""
    conn = db.connect()
    try:
        stats: dict[str, Any] = _store(conn, cards)
        values = pipeline.MarketValues(conn, cfg)
        scored: list[tuple[CardScore, Listing]] = []
        reasons: dict[str, int] = {}
        for card in cards:
            if db.known_price(conn, name, card.source_id) is not None:   # already read at this price
                reasons["already read"] = reasons.get("already read", 0) + 1
                continue
            row = db.get_listing(conn, db.upsert_listing(conn, card)[0])
            miles = pipeline.miles_for(row, cfg)
            value, _ = values.fixed_value(card.title, card.year, card.mileage)
            sc = score_card(title=card.title, price=card.price, road_miles=miles, fixed_value=value, cfg=cfg)
            key = sc.reason.split(" (")[0] if not sc.ok else "worth opening"
            reasons[key] = reasons.get(key, 0) + 1
            if sc.ok:
                scored.append((sc, card))
        conn.commit()
        scored.sort(key=lambda x: -(x[0].profit_at_ask or 0))
        budget = cfg["deal_filter"].get("max_reads_per_scan", 10)
        picked = [c for _, c in scored[:budget]]
        for sc, c in scored[:budget]:
            log.info("open: %s $%s (%.0f%% of ~$%s, ~$%s profit at ask)", c.title, c.price,
                     100 * (sc.ratio or 0), sc.fixed_value, sc.profit_at_ask)
        stats["cards"] = reasons
        stats["queued_deals"] = len(scored)
        return picked, stats
    finally:
        conn.close()


def store_and_analyze(name: str, listings: list[Listing], cfg: Mapping[str, Any]) -> dict[str, Any]:
    conn = db.connect()
    try:
        stats: dict[str, Any] = {"read": len(listings)}
        _store(conn, listings)
        db.expire_stale(conn, name)
        conn.commit()
        stats.update(pipeline.run(conn, cfg, limit=200))
        return stats
    finally:
        conn.close()


def save_snapshot(name: str, stats: dict[str, Any]) -> None:
    with db.session() as conn:
        db.save_scan(conn, name, stats, market.snapshot(conn, name))


async def run_collector(name: str, cfg: Mapping[str, Any], *, read: bool = True) -> dict[str, Any]:
    collector = _collector(name)
    stats: dict[str, Any] = {"site": name, "blocked": False}
    async with browser(name) as ctx:
        page = await first_page(ctx)
        try:
            cards = await collector.search(page)
            picked, plan = await asyncio.to_thread(plan_reads, name, cards, cfg)
            stats.update(plan)
            details = await collector.read(page, picked) if read else []
        except BotCheck as exc:
            log.warning("%s: %s", name, exc)
            stats["blocked"] = True
            return stats
    stats.update(await asyncio.to_thread(store_and_analyze, name, details, cfg))
    await asyncio.to_thread(save_snapshot, name, stats)
    return stats
