"""Listing -> fitment -> AI analysis -> comps -> valuation -> lead. Glue only; logic lives in the modules."""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import asdict
from typing import Any, Callable, Mapping

from trans_scout.analysis import fitment as fit
from trans_scout.analysis import reader
from trans_scout.analysis.llm import LLMError
from trans_scout.models import Analysis, Fitment, Listing, Source, Valuation, Verdict
from trans_scout.pricing.comps import matching_prices, percentile
from trans_scout.pricing.valuation import road_miles, valuate
from trans_scout.storage import db

log = logging.getLogger(__name__)
FAILED = {Verdict.YES, Verdict.MAYBE}


def row_to_listing(row: sqlite3.Row) -> Listing:
    return Listing(
        source=Source(row["source"]), source_id=row["source_id"], url=row["url"], title=row["title"],
        price=row["price"], year=row["year"], make=row["make"], model=row["model"], trim=row["trim"],
        mileage=row["mileage"], location=row["location"], lat=row["lat"], lon=row["lon"],
        description=row["description"] or "", photos=tuple(json.loads(row["photos"] or "[]")),
        seller_type=row["seller_type"], title_status=row["title_status"], engine=row["engine"],
        posted_at=row["posted_at"],
    )


def fast_sale_value(prices: list[int], fitment: Fitment, analysis: Analysis, cfg: Mapping[str, Any]) -> tuple[int, int]:
    """(fast_sale, comps_used). Falls back to the platform baseline when comps are thin."""
    v = cfg["valuation"]
    if len(prices) >= v["min_comps"]:
        base = percentile(prices, v["comp_percentile"])
    else:
        base = v["baseline_fast_sale"].get(fitment.platform, 5000)
    title = v["title_pct"].get(analysis.title_status, v["title_pct"]["unknown"])
    # Comps and baselines describe a typical (grade B) vehicle, so grade is applied relative to B.
    grade = v["grade_pct"].get(analysis.grade, v["grade_pct"]["C"]) / v["grade_pct"]["B"]
    return round(base * grade * title), len(prices)


def is_target(listing: Listing, fitment: Fitment | None, analysis: Analysis, valuation: Valuation | None,
              miles: float | None, cfg: Mapping[str, Any]) -> bool:
    if fitment is None or valuation is None or not valuation.viable or analysis.already_fixed:
        return False
    trans_hit = analysis.trans_failure in FAILED and fitment.trans != "none"
    afm_hit = analysis.afm_failure in FAILED and fitment.afm != "false"
    if not (trans_hit or afm_hit):
        return False
    return miles is None or miles <= cfg["home"]["radius_mi"] * cfg["home"]["road_factor"]


def evaluate(conn: sqlite3.Connection, row: sqlite3.Row, cfg: Mapping[str, Any],
             analyze: Callable[..., tuple[Analysis, bool]] | None = None) -> bool:
    """Analyze and value one stored listing. Returns True if it became a target lead."""
    listing = row_to_listing(row)
    model = listing.model or fit.normalize_model(listing.title)
    liters = fit.extract_liters(listing.engine) or fit.extract_liters(listing.description)
    fitment = fit.table().lookup(model, listing.year, liters)
    if model and model != listing.model:
        db.set_model(conn, row["id"], model)
        conn.commit()  # never hold a write lock across the slow model calls
    if fitment is None or (fitment.trans == "none" and fitment.afm == "false"):
        # Not a vehicle we buy; still worth keeping as a comp if it is one of our models.
        db.save_analysis(conn, row["id"], Analysis(), "skipped", None)
        db.save_valuation(conn, row["id"], None, None, is_target=False)
        return False
    analysis, is_parts = (analyze or reader.analyze)(listing, cfg)   # LLMError propagates to run()
    if analysis.engine_liters and not liters:
        fitment = fit.table().lookup(model, listing.year, analysis.engine_liters) or fitment
    db.save_analysis(conn, row["id"], analysis, reader.VERSION, asdict(fitment))
    if is_parts:
        db.save_valuation(conn, row["id"], None, None, is_target=False)
        return False

    if listing.lat is not None and listing.lon is not None:
        miles = road_miles(listing.lat, listing.lon, cfg)
    else:  # unknown location: assume the far edge of the radius so profit is not overstated
        miles = cfg["home"]["radius_mi"] * cfg["home"]["road_factor"]
    valuation = None
    if analysis.trans_failure in FAILED or analysis.afm_failure in FAILED:
        prices = matching_prices(db.running_comps(conn, model), year=listing.year, model=model,
                                 mileage=listing.mileage, mileage_band=cfg["valuation"]["mileage_band"])
        fast_sale, n = fast_sale_value(prices, fitment, analysis, cfg)
        valuation = valuate(fast_sale, fitment, analysis, road_miles=miles, comps_used=n, cfg=cfg)
    target = is_target(listing, fitment, analysis, valuation, miles, cfg)
    db.save_valuation(conn, row["id"], valuation, miles, is_target=target)
    return target


def run(conn: sqlite3.Connection, cfg: Mapping[str, Any], limit: int = 50) -> dict[str, int]:
    stats = {"analyzed": 0, "targets": 0, "errors": 0}
    llm_failures = 0
    for row in db.needs_analysis(conn, reader.VERSION, limit):
        try:
            stats["targets"] += evaluate(conn, row, cfg)
            stats["analyzed"] += 1
            llm_failures = 0
        except LLMError as exc:
            conn.rollback()
            stats["errors"] += 1
            llm_failures += 1
            log.warning("analysis failed for listing %s: %s", row["id"], exc)
            if llm_failures >= 3:
                log.error("model keeps failing; stopping this batch (is Ollama running?)")
                break
        except Exception:
            conn.rollback()
            stats["errors"] += 1
            log.exception("evaluate failed for listing %s", row["id"])
        conn.commit()
    return stats
