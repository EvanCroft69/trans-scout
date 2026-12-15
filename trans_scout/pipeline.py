"""Listing -> fitment -> AI analysis -> comps -> valuation -> lead. Glue only; logic lives in the modules."""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import asdict, replace
from typing import Any, Callable, Mapping

from trans_scout import families as fam_mod
from trans_scout.analysis import fitment as fit
from trans_scout.analysis import reader
from trans_scout.analysis.llm import LLMError
from trans_scout.models import Analysis, Fitment, Listing, Source, Valuation, Verdict
from trans_scout.pricing.deal_filter import PROBLEM_WORDS
from trans_scout.pricing.market_value import (blend_with_reference, comp_group, estimate_fixed_value,
                                              mileage_factor, reference_value, trim_factor)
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


def covered(year: int | None, price: int | None) -> bool:
    """True when every scan sees all listings at this year and price (the cheapest-first deal bands)."""
    from trans_scout.collectors.facebook import DEAL_BANDS
    return bool(year and price) and any(lo <= year <= hi and price <= cap
                                        for bands in DEAL_BANDS.values() for lo, hi, cap in bands)


class MarketValues:
    """Realistic fixed values from every priced listing seen in the last N days (loaded once per batch)."""

    def __init__(self, conn: sqlite3.Connection, cfg: Mapping[str, Any]):
        self.cfg = cfg
        self.rows = []
        mv = cfg["market_value"]
        for r in db.market_comp_rows(conn, days=mv["days"]):
            if PROBLEM_WORDS.search(r["title"] or ""):
                continue                               # "needs transmission" etc. is not a running-vehicle price
            model = r["model"] or fit.normalize_model(r["title"])
            # Gone after being seen on more than one day, within the window, from a price band every scan covers
            # completely (so not just out of view): most likely sold.
            sold = (not r["active"] and 1 <= (r["days_seen"] or 0) <= mv["sold_window_days"]
                    and covered(r["year"], r["price"]))
            fam = fam_mod.match(r["title"] or "", r["year"])
            group = f"family:{fam.key}" if fam else comp_group(model)
            self.rows.append({"group": group, "year": r["year"], "mileage": r["mileage"],
                              "price": r["price"], "sold": sold})

    def family_value(self, fam: fam_mod.Family, title: str, year: int | None,
                     mileage: int | None) -> tuple[int | None, int]:
        """(value, comps) for an 'Other deals' family: its quick-sale table is the ceiling, adjusted for
        mileage; live comps of the same family can only pull it down."""
        value, n = estimate_fixed_value(self.rows, None, year, mileage, self.cfg, group=f"family:{fam.key}")
        ref = fam_mod.reference_value(fam, title, year)
        if ref is not None:
            ref = round(ref * mileage_factor(mileage, self.cfg))
        return blend_with_reference(value, n, ref, self.cfg), n

    def fixed_value(self, title: str, year: int | None, mileage: int | None, *, cab: str | None = None,
                    drive: str | None = None) -> tuple[int | None, int]:
        """(value, comps), adjusted for trim/cab/drive. Falls back to the platform baseline when the market
        is thin."""
        model = fit.normalize_model(title)
        value, n = estimate_fixed_value(self.rows, model, year, mileage, self.cfg)
        ref = reference_value(comp_group(model), year, self.cfg)
        if ref is not None:
            ref = round(ref * mileage_factor(mileage, self.cfg))
        value = blend_with_reference(value, n, ref, self.cfg)
        if value is not None:
            value = round(value * trim_factor(title, model, cab, drive, self.cfg)[0])
        if value is None:
            f = fit.table().lookup(model, year, None)
            if f is not None:
                value = self.cfg["valuation"]["baseline_fast_sale"].get(f.platform)
        return value, n


def miles_for(row: Any, cfg: Mapping[str, Any]) -> float | None:
    if row["lat"] is None or row["lon"] is None:
        return None
    return road_miles(row["lat"], row["lon"], cfg)


def fast_sale_value(base: int, n: int, analysis: Analysis, cfg: Mapping[str, Any]) -> tuple[int, int]:
    """Adjust the market value for title and photo grade. Returns (fast_sale, comps_used)."""
    v = cfg["valuation"]
    title = v["title_pct"].get(analysis.title_status, v["title_pct"]["unknown"])
    # Comps and baselines describe a typical (grade B) vehicle, so grade is applied relative to B.
    grade = v["grade_pct"].get(analysis.grade, v["grade_pct"]["C"]) / v["grade_pct"]["B"]
    return round(base * grade * title), n


def is_target(listing: Listing, fitment: Fitment | None, analysis: Analysis, valuation: Valuation | None,
              miles: float | None, cfg: Mapping[str, Any]) -> bool:
    if fitment is None or valuation is None or not valuation.viable or analysis.already_fixed:
        return False
    trans_hit = analysis.trans_failure in FAILED and fitment.trans != "none"
    afm_hit = analysis.afm_failure in FAILED and fitment.afm != "false"
    if not (trans_hit or afm_hit):
        return False
    return miles is None or miles <= cfg["deal_filter"]["max_road_miles"]   # absolute cap


def evaluate_family(conn: sqlite3.Connection, row: sqlite3.Row, listing: Listing, fam: fam_mod.Family,
                    cfg: Mapping[str, Any], analyze: Callable[..., tuple[Analysis, bool]] | None,
                    values: MarketValues | None) -> bool:
    """'Other deals': read with the family's failure list, value against its quick-sale table, price with
    parts-only repair cost. Same offer math, limits and approval as the GM leads."""
    if analyze is not None:
        analysis, is_parts = analyze(listing, cfg)
    else:
        analysis, is_parts = reader.analyze_family(listing, fam, cfg)       # LLMError propagates to run()
    if analysis.family != fam.key:
        analysis = replace(analysis, family=fam.key)
    fitment = Fitment(fam.key, "none", "false")
    db.save_analysis(conn, row["id"], analysis, reader.FAMILY_VERSION, asdict(fitment), is_parts=is_parts)
    if is_parts:
        db.save_valuation(conn, row["id"], None, None, is_target=False)
        return False
    miles = miles_for(row, cfg)
    if miles is None:
        miles = float(cfg["deal_filter"]["max_road_miles"])
    valuation = None
    if analysis.failures:
        values = values or MarketValues(conn, cfg)
        base, n = values.family_value(fam, listing.title, listing.year, listing.mileage)
        if base:
            fast_sale, n = fast_sale_value(base, n, analysis, cfg)
            valuation = valuate(fast_sale, fitment, analysis, road_miles=miles, comps_used=n, cfg=cfg,
                                repair=fam_mod.repair_parts(fam, analysis.failures))
    target = bool(valuation and valuation.viable and analysis.failures and not analysis.already_fixed
                  and miles <= cfg["deal_filter"]["max_road_miles"])
    db.save_valuation(conn, row["id"], valuation, miles, is_target=target)
    return target


def evaluate(conn: sqlite3.Connection, row: sqlite3.Row, cfg: Mapping[str, Any],
             analyze: Callable[..., tuple[Analysis, bool]] | None = None,
             values: MarketValues | None = None) -> bool:
    """Analyze and value one stored listing. Returns True if it became a target lead."""
    listing = row_to_listing(row)
    fam = fam_mod.match(listing.title, listing.year)
    if fam is not None:
        return evaluate_family(conn, row, listing, fam, cfg, analyze, values)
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
    db.save_analysis(conn, row["id"], analysis, reader.VERSION, asdict(fitment), is_parts=is_parts)
    if is_parts:
        db.save_valuation(conn, row["id"], None, None, is_target=False)
        return False

    miles = miles_for(row, cfg)
    if miles is None:  # unknown location: assume the cap so profit is not overstated
        miles = float(cfg["deal_filter"]["max_road_miles"])
    valuation = None
    if analysis.trans_failure in FAILED or analysis.afm_failure in FAILED:
        values = values or MarketValues(conn, cfg)
        base, n = values.fixed_value(listing.title, listing.year, listing.mileage,
                                     cab=analysis.cab, drive=analysis.drive)
        base = base or cfg["valuation"]["baseline_fast_sale"].get(fitment.platform, 5000)
        fast_sale, n = fast_sale_value(base, n, analysis, cfg)
        valuation = valuate(fast_sale, fitment, analysis, road_miles=miles, comps_used=n, cfg=cfg)
    target = is_target(listing, fitment, analysis, valuation, miles, cfg)
    db.save_valuation(conn, row["id"], valuation, miles, is_target=target)
    return target


def describe_lead(row: Any) -> tuple[str, str]:
    """(vehicle, failures) in words, for the strict second read."""
    a = json.loads(row["analysis"] or "{}")
    f = json.loads(row["fitment"] or "{}") if row["fitment"] else {}
    fam = fam_mod.load().get(a.get("family"))
    year = row["year"] or ""
    if fam:
        names = [x.label for k in a.get("failures") or [] if (x := fam.failure(k))]
        return f"{year} {fam.label}", "; ".join(names) or "unknown"
    model = row["model"] or fit.normalize_model(row["title"]) or row["title"]
    trans = f.get("trans")
    vehicle = f"{year} {model}" + (f" ({trans} automatic transmission)" if trans not in (None, "none", "either")
                                    else " (automatic transmission)")
    parts = []
    if a.get("trans_failure") in ("yes", "maybe"):
        parts.append("failed automatic transmission")
    if a.get("afm_failure") in ("yes", "maybe"):
        parts.append("AFM/DOD lifter or cam failure (V8 cylinder deactivation)")
    return vehicle, "; ".join(parts) or "unknown"


def verify_targets(conn: sqlite3.Connection, cfg: Mapping[str, Any],
                   verify: Callable[..., tuple[bool, tuple[str, ...]]] | None = None) -> dict[str, int]:
    """Strict second read of every lead that hasn't had one. Only leads that pass can be featured or offered on."""
    stats = {"verified": 0, "failed": 0, "errors": 0}
    for row in db.unverified_targets(conn):
        vehicle, failures = describe_lead(row)
        try:
            passed, notes = (verify or reader.verify_lead)(row_to_listing(row), vehicle, failures, cfg)
        except LLMError as exc:
            stats["errors"] += 1
            log.warning("verify failed for listing %s: %s", row["id"], exc)
            continue
        db.set_verification(conn, row["id"], passed, notes)
        conn.commit()
        stats["verified" if passed else "failed"] += 1
    return stats


def run(conn: sqlite3.Connection, cfg: Mapping[str, Any], limit: int = 50) -> dict[str, int]:
    stats = {"analyzed": 0, "targets": 0, "errors": 0}
    llm_failures = 0
    values = MarketValues(conn, cfg)
    for row in db.needs_analysis(conn, (reader.VERSION, reader.FAMILY_VERSION), limit):
        try:
            stats["targets"] += evaluate(conn, row, cfg, values=values)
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
    if stats["targets"]:
        stats.update(verify_targets(conn, cfg))
    return stats


def stored_analysis(row: Any) -> Analysis:
    a = json.loads(row["analysis"] or "{}")
    fields = {k: v for k, v in a.items() if k in Analysis.__dataclass_fields__}
    fields["trans_failure"] = Verdict(fields.get("trans_failure", "no"))
    fields["afm_failure"] = Verdict(fields.get("afm_failure", "no"))
    fields["symptoms"] = tuple(fields.get("symptoms") or ())
    fields["visible_damage"] = tuple(fields.get("visible_damage") or ())
    fields["failures"] = tuple(fields.get("failures") or ())
    fields["failures_yes"] = tuple(fields.get("failures_yes") or ())
    fields["verify_notes"] = tuple(fields.get("verify_notes") or ())
    return Analysis(**fields)


def revalue(conn: sqlite3.Connection, cfg: Mapping[str, Any]) -> int:
    """Re-price every analyzed failed listing with the current market values (no AI calls). Returns leads."""
    values, leads = MarketValues(conn, cfg), 0
    rows = conn.execute("SELECT * FROM listings WHERE active=1 AND analysis_version NOT IN ('skipped') "
                        "AND (json_extract(analysis,'$.trans_failure') IN ('yes','maybe') "
                        "OR json_extract(analysis,'$.afm_failure') IN ('yes','maybe') "
                        "OR json_array_length(json_extract(analysis,'$.failures')) > 0)").fetchall()
    for row in rows:
        stored = stored_analysis(row)
        leads += evaluate(conn, row, cfg, analyze=lambda listing, c, a=stored: (a, False), values=values)
        conn.commit()
    return leads
