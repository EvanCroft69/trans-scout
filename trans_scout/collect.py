"""One collection run for one site: browse, store, geocode, analyze."""
from __future__ import annotations

import logging
from typing import Any, Mapping

from trans_scout import geo, pipeline
from trans_scout.collectors.base import BotCheck, Collector, browser, first_page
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


async def run_collector(name: str, cfg: Mapping[str, Any]) -> dict[str, Any]:
    collector = _collector(name)
    stats: dict[str, Any] = {"site": name, "seen": 0, "new": 0, "blocked": False}
    conn = db.connect()
    try:
        async with browser(name) as ctx:
            page = await first_page(ctx)
            try:
                listings = await collector.collect(page, lambda sid: db.known_price(conn, name, sid))
            except BotCheck as exc:
                log.warning("%s: %s", name, exc)
                stats["blocked"] = True
                return stats
        for listing in listings:
            lid, is_new = db.upsert_listing(conn, listing)
            stats["seen"] += 1
            stats["new"] += is_new
            row = db.get_listing(conn, lid)
            if row["lat"] is None and listing.location:
                ll = geo.coords(conn, listing.location)
                if ll:
                    db.set_coords(conn, lid, *ll)
        db.expire_stale(conn, name)
        conn.commit()
        stats.update(pipeline.run(conn, cfg, limit=200))
        conn.commit()
        return stats
    finally:
        conn.close()
