"""One Copart scan: search nearby yards, evaluate every lot, record, then add qualifying lots to the user's
watchlist. VIEW + WATCHLIST ONLY: the no-bid guard is installed before any page loads."""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict
from typing import Any, Mapping

from trans_scout import pipeline
from trans_scout.analysis import fitment as fit
from trans_scout.collect import _code_rev, _settings_snapshot
from trans_scout.collectors.base import BotCheck, browser, first_page
from trans_scout.collectors.copart import YARDS, CopartCollector, install_no_bid_guard
from trans_scout.pricing.copart import CopartLot, evaluate_lot
from trans_scout.storage import db

log = logging.getLogger(__name__)


def repair_for(f: Any, cfg: Mapping[str, Any]) -> int:
    r = cfg["repair"]
    if f.trans in r:
        return r[f.trans]
    if f.trans == "none":
        return r["afm"]
    return r["unknown_trans"]


def evaluate_all(run_id: int, lots: list[CopartLot], cfg: Mapping[str, Any]) -> dict[str, Any]:
    conn = db.connect()
    try:
        values = pipeline.MarketValues(conn, cfg)
        reasons: dict[str, int] = {}
        for lot in lots:
            model = fit.normalize_model(f"{lot.make} {lot.model} {lot.trim}")
            f = fit.table().lookup(model, lot.year, fit.extract_liters(lot.engine)) if model else None
            in_scope = bool(f and not (f.trans == "none" and f.afm == "false"))
            value, _ = values.fixed_value(lot.title, lot.year, lot.odometer)
            miles = YARDS.get(lot.yard)
            d = evaluate_lot(lot, in_scope=in_scope, repair=repair_for(f, cfg) if f else 0, fixed_value=value,
                             road_miles=miles, cfg=cfg)
            db.upsert_copart(conn, run_id, lot, miles, in_scope, asdict(f) if f else None, d)
            key = "WATCH" if d.watch else d.reason.split(" (")[0].split(" $")[0]
            reasons[key] = reasons.get(key, 0) + 1
        db.expire_copart(conn, [lot.lot for lot in lots])
        conn.commit()
        return {"lots": len(lots), "decisions": reasons, "watch": reasons.get("WATCH", 0)}
    finally:
        conn.close()


async def run_copart(cfg: Mapping[str, Any], *, watchlist: bool = True) -> dict[str, Any]:
    with db.session() as conn:
        run_id = db.start_run(conn, "copart", _code_rev(), _settings_snapshot(cfg))
    stats: dict[str, Any] = {"site": "copart", "run_id": run_id, "blocked": False}
    status = "ok"
    try:
        async with browser("copart") as ctx:
            await install_no_bid_guard(ctx)                    # before anything loads
            page = await first_page(ctx)
            collector = CopartCollector()
            await collector.open(page)
            lots = await collector.search(page)
            stats.update(await asyncio.to_thread(evaluate_all, run_id, lots, cfg))
            if watchlist:
                stats["watchlisted"] = await collector.add_new_to_watchlist(page)
    except BotCheck as exc:
        log.warning("copart: %s", exc)
        stats.update(blocked=True, block_reason=str(exc))
        status = "blocked"
    except Exception as exc:
        stats["error"] = f"{type(exc).__name__}: {exc}"[:300]
        status = "error"
        raise
    finally:
        with db.session() as conn:
            db.finish_run(conn, run_id, status, stats)
    return stats


def lot_row(row: Any) -> dict[str, Any]:
    d = json.loads(row["data"])
    return {**d, **{k: row[k] for k in row.keys() if k != "data"}}
