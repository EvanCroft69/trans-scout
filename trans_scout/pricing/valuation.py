"""The max-offer function (PLAN.md "Pricing function"). Pure: no I/O."""
from __future__ import annotations

import math
from typing import Any, Mapping

from trans_scout.models import Analysis, Fitment, Valuation, Verdict
from trans_scout.pricing.rounding import marketplace_round

FAILED = {Verdict.YES, Verdict.MAYBE}


def haversine_mi(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def road_miles(lat: float, lon: float, cfg: Mapping[str, Any]) -> float:
    home = cfg["home"]
    return haversine_mi(home["lat"], home["lon"], lat, lon) * home["road_factor"]


def transport_cost(one_way_road_miles: float, cfg: Mapping[str, Any]) -> int:
    t = cfg["transport"]
    return round(one_way_road_miles * 2 / t["mpg"] * t["fuel_price"])


def _trans_type(fitment: Fitment, analysis: Analysis) -> str:
    if fitment.trans != "either":
        return fitment.trans
    if analysis.trans_speeds == 4:
        return "4L60E"
    if analysis.trans_speeds == 6:
        return "6L80E"
    return "unknown_trans"


def repair_cost(fitment: Fitment, analysis: Analysis, cfg: Mapping[str, Any]) -> int:
    r = cfg["repair"]
    total = 0
    if analysis.trans_failure in FAILED and fitment.trans != "none":
        total += r[_trans_type(fitment, analysis)]
    if analysis.afm_failure in FAILED and fitment.afm != "false":
        total += r["afm"]
    if analysis.other_damage:
        total += r["extra_damage"]
    return total


def valuate(
    fast_sale: int,
    fitment: Fitment,
    analysis: Analysis,
    *,
    road_miles: float,
    comps_used: int,
    cfg: Mapping[str, Any],
    repair: int | None = None,
) -> Valuation:
    """repair: parts cost for an 'Other deals' family (fitment-based GM repair cost when None)."""
    p = cfg["profit"]
    if repair is None:
        repair = repair_cost(fitment, analysis, cfg)
    elif analysis.other_damage:
        repair += cfg["repair"]["extra_damage"]
    transport = transport_cost(road_miles, cfg)
    selling = cfg["selling"]["cost"]
    costs = repair + transport + selling

    min_profit = round(max(p["min_floor"], p["min_pct_of_sale"] * fast_sale))
    walk_away = fast_sale - costs - min_profit
    notes: list[str] = []
    if comps_used < cfg["valuation"]["min_comps"]:
        notes.append(f"few comps ({comps_used}); value is a rough guess")

    if walk_away <= 0:
        return Valuation(fast_sale, repair, transport, selling, min_profit, walk_away, 0, 0,
                         comps_used, tuple(notes + ["no profit at any price"]))

    raw_target = max(fast_sale - costs - p["target_multiple"] * min_profit,
                     p["target_min_pct_of_walk"] * walk_away)
    target = marketplace_round(raw_target)
    if target <= 0:
        return Valuation(fast_sale, repair, transport, selling, min_profit, walk_away, 0, 0,
                         comps_used, tuple(notes + ["margin too thin for a real offer"]))
    opening = min(max(marketplace_round(p["opening_pct_of_target"] * raw_target), p["opening_floor"]), target)
    return Valuation(fast_sale, repair, transport, selling, min_profit, walk_away, target, opening,
                     comps_used, tuple(notes))
