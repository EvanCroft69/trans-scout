"""Realistic fixed-vehicle value from the live market: every asking price the scans have seen.

Pure functions over plain dicts (title-derived model, year, mileage, price), so they are testable
and reusable for both picking listings to open and valuing leads.
"""
from __future__ import annotations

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


def estimate_fixed_value(rows: list[Mapping[str, Any]], model: str | None, year: int | None,
                         mileage: int | None, cfg: Mapping[str, Any]) -> tuple[int | None, int]:
    """(realistic fast-sale price of this vehicle once repaired, number of comps used).

    Widens the year band (+/-2, then +/-4) until enough comps are found. Prices under 40% of the
    group median are dropped as likely broken/parts; the configured percentile of what remains is
    a price that undercuts most running trucks like it, so it sells fast.
    """
    group = comp_group(model)
    if group is None or year is None:
        return None, 0
    mv = cfg["market_value"]
    for year_band, mileage_band in ((2, mv["mileage_band"]), (2, None), (4, None)):
        prices = _similar(rows, group, year, mileage if mileage_band else None, year_band, mileage_band or 0)
        if len(prices) >= mv["min_comps"]:
            mid = median(prices)
            running = [p for p in prices if p >= mv["outlier_floor"] * mid]
            if len(running) >= mv["min_comps"]:
                return round(percentile(running, mv["sell_percentile"])), len(running)
    return None, 0
