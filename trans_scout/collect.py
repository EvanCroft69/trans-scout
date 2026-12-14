"""One collection run for one site: browse, store, geocode, analyze."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping

from trans_scout import geo, market, pipeline
from trans_scout.collectors.base import BotCheck, Collector, browser, first_page
from trans_scout.models import Listing
from trans_scout.storage import db

log = logging.getLogger(__name__)


def _collector(name: str) -> Collector:
    if name == "ksl":
        from trans_scout.collectors.ksl import KSLCollector
        return KSLCollector()
    if name == "facebook":
        from trans_scout.collectors.facebook import FacebookCollector
        return FacebookCollector()
    raise ValueError(f"unknown collector {name!r}")


def _known(name: str):
    def known(source_id: str) -> int | None:
        with db.session() as conn:
            return db.known_price(conn, name, source_id)
    return known


def store_and_analyze(name: str, listings: list[Listing], cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Blocking work (SQLite, geocoding, local model). Runs in a worker thread with its own connection."""
    stats: dict[str, Any] = {"seen": 0, "new": 0}
    conn = db.connect()
    try:
        for listing in listings:
            lid, is_new = db.upsert_listing(conn, listing)
            conn.commit()            # short write transactions so the phone app never waits
            stats["seen"] += 1
            stats["new"] += is_new
            if listing.location and db.get_listing(conn, lid)["lat"] is None:
                ll = geo.coords(conn, listing.location)
                if ll:
                    db.set_coords(conn, lid, *ll)
                conn.commit()
        db.expire_stale(conn, name)
        conn.commit()
        stats.update(pipeline.run(conn, cfg, limit=200))
        db.save_scan(conn, name, stats, market.snapshot(conn, name))
        conn.commit()
        return stats
    finally:
        conn.close()


async def run_collector(name: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
    collector = _collector(name)
    stats: dict[str, Any] = {"site": name, "blocked": False}
    async with browser(name) as ctx:
        page = await first_page(ctx)
        try:
            listings = await collector.collect(page, _known(name))
        except BotCheck as exc:
            log.warning("%s: %s", name, exc)
            stats["blocked"] = True
            return stats
    stats.update(await asyncio.to_thread(store_and_analyze, name, listings, cfg))
    return stats
