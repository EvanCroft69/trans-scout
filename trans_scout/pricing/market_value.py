"""Realistic fixed-vehicle value from the live market: every asking price the scans have seen.

Pure functions over plain dicts (title-derived model, year, mileage, price), so they are testable
and reusable for both picking listings to open and valuing leads.
"""
from __future__ import annotations

import re
from statistics import median
from typing import Any, Iterable, Mapping

from trans_scout.pricing.comps import percentile

# Models that sell into the same buyer pool and price alike.
COMP_GROUPS: dict[str, str] = {
    "silverado 1500": "half-ton truck", "sierra 1500": "half-ton truck", "silverado": "half-ton truck",
    "sierra": "half-ton truck", "silverado classic": "half-ton truck", "sierra classic": "half-ton truck",
    "silverado 1500 ld": "half-ton truck", "sierra 1500 limited": "half-ton truck",
    "avalanche": "avalanche",
    "tahoe": "tahoe/yukon", "yukon": "tahoe/yukon", "yukon denali": "yukon denali",
    "suburban": "suburban/yukon xl", "yukon xl": "suburban/yukon xl", "yukon xl denali": "yukon denali",
    "escalade": "escalade", "escalade esv": "escalade", "escalade ext": "escalade",
    "silverado 2500": "hd truck", "silverado 2500hd": "hd truck", "sierra 2500": "hd truck",
    "sierra 2500hd": "hd truck", "silverado 3500": "hd truck", "silverado 3500hd": "hd truck",
    "sierra 3500": "hd truck", "sierra 3500hd": "hd truck",
    "express 1500": "van", "express 2500": "van", "express 3500": "van",
    "savana 1500": "van", "savana 2500": "van", "savana 3500": "van",
    "camaro": "camaro", "camaro zl1": "camaro", "corvette": "corvette", "cts-v": "cts-v", "cts v": "cts-v",
    "g8": "g8",
}


def comp_group(model: str | None) -> str | None:
    return COMP_GROUPS.get((model or "").lower())


TOP_TRIM = re.compile(r"\b(ltz|slt|denali|high country|platinum|premier|at4|ss|zl1)\b", re.I)
BASE_TRIM = re.compile(r"\b(wt|work truck|ls|sl|base|fleet|police|ppv|ssv)\b", re.I)
REG_CAB = re.compile(r"\b(regular cab|reg cab|single cab|pickup 2d|2d)\b", re.I)
TWO_WD = re.compile(r"\b(2wd|2 wd|rwd|2x4|4x2|two wheel)\b", re.I)
TRUCKS = ("half-ton truck", "hd truck")


def trim_factor(title: str, model: str | None, cab: str | None, drive: str | None,
                cfg: Mapping[str, Any]) -> tuple[float, list[str]]:
    """Comps mix every trim, cab and drive, so the comp value is a typical (mid-trim, crew/extended, 4x4)
    vehicle. Adjust for what this one actually is, from the title and what the AI saw in the photos."""
    t = cfg["valuation"]["trim"]
    group = comp_group(model)
    f, why = 1.0, []
    if TOP_TRIM.search(title or ""):
        f *= t["top"]
        why.append("top trim")
    elif BASE_TRIM.search(title or ""):
        f *= t["base"]
        why.append("base trim")
    if group in TRUCKS and (REG_CAB.search(title or "") or (cab or "").lower().startswith("reg")):
        f *= t["regular_cab"]
        why.append("regular cab")
    if TWO_WD.search(title or "") or (drive or "").lower() in ("2wd", "rwd"):
        f *= t["two_wd"]
        why.append("2WD")
    return f, why


def _similar(rows: Iterable[Mapping[str, Any]], group: str, year: int, mileage: int | None,
             year_band: int, mileage_band: int) -> list[int]:
    out = []
    for r in rows:
        if r.get("group") != group or not r.get("price") or r.get("year") is None:
            continue
        if abs(r["year"] - year) > year_band:
            continue
        if mileage and r.get("mileage") and abs(r["mileage"] - mileage) > mileage_band:
            continue
        out.append(int(r["price"]))
    return out


def _band(rows: list[Mapping[str, Any]], group: str, year: int, mileage: int | None,
          mv: Mapping[str, Any], need: int) -> list[int]:
    """Similar listings: the tightest year/mileage window that has `need` of them (mileage ignored if unknown)."""
    for years, miles in mv.get("windows", [[2, mv["mileage_band"]]]):
        prices = _similar(rows, group, year, mileage, years, miles)
        if len(prices) >= need:
            return prices
    return []


def estimate_fixed_value(rows: list[Mapping[str, Any]], model: str | None, year: int | None,
                         mileage: int | None, cfg: Mapping[str, Any],
                         group: str | None = None) -> tuple[int | None, int]:
    """(quick-sale price of this vehicle once repaired, from the real market; number of comps used).

    - Asking prices: the sell_percentile of similar RUNNING listings (same group, close in year and miles;
      under outlier_floor x median dropped as broken/parts), times asking_to_sale. Needs min_comps.
    - Sold prices: listings gone within sold_window_days were most likely sold; weighted in as they build up.
    None when the market is too thin to say.
    """
    group = group or comp_group(model)
    if group is None or year is None:
        return None, 0
    mv = cfg["market_value"]
    value, n = None, 0
    asking = _band([r for r in rows if not r.get("sold")], group, year, mileage, mv, mv["min_comps"])
    if asking:
        mid = median(asking)
        running = [p for p in asking if p >= mv["outlier_floor"] * mid]
        if len(running) >= mv["min_comps"]:
            value, n = percentile(running, mv["sell_percentile"]) * mv["asking_to_sale"], len(running)
    sold = _band([r for r in rows if r.get("sold")], group, year, mileage, mv, mv["min_sold_comps"])
    if sold:
        mid = median(sold)
        sold = [p for p in sold if p >= mv["outlier_floor"] * mid]
    if len(sold) >= mv["min_sold_comps"]:
        sold_value = median(sold) * mv["sold_to_sale"]
        w = min(1.0, len(sold) / mv["sold_full_weight"]) if value is not None else 1.0
        value = sold_value if value is None else w * sold_value + (1 - w) * value
        n += len(sold)
    return (round(value), n) if value is not None else (None, 0)


def reference_value(group: str | None, year: int | None, cfg: Mapping[str, Any]) -> int | None:
    bands = cfg["valuation"]["reference"].get(group or "", [])
    return next((int(v) for lo, hi, v in bands if year and lo <= year <= hi), None)


def blend_with_reference(value: int | None, comps: int, reference: int | None,
                         cfg: Mapping[str, Any]) -> int | None:
    """Market first, safely: with enough real comps the value is the market's, capped at the researched
    reference. Without them, the reference minus thin_haircut (and the lead is flagged thin, see is_thin)."""
    mv = cfg["market_value"]
    if value is not None and comps >= mv["min_comps"]:
        return min(value, reference) if reference is not None else value
    if reference is None:
        return None
    thin = round(reference * mv["thin_haircut"])
    return min(thin, value) if value is not None else thin


def is_thin(comps: int, cfg: Mapping[str, Any]) -> bool:
    return comps < cfg["market_value"]["min_comps"]


def mileage_factor(mileage: int | None, cfg: Mapping[str, Any]) -> float:
    """References assume ~200k miles. Every 10k over that takes mileage_per_10k off, down to mileage_floor."""
    v = cfg["valuation"]
    if not mileage or mileage <= v["mileage_start"]:
        return 1.0
    return max(v["mileage_floor"], 1 - v["mileage_per_10k"] * (mileage - v["mileage_start"]) / 10000)
