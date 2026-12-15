"""Decides which search cards are worth opening (pure). Only listings priced far under their realistic
fixed value, inside 400 road miles, with a real price and a real vehicle, get the AI's attention."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from trans_scout.pricing.valuation import transport_cost

NOT_A_SALE = re.compile(
    r"\b(wanted|looking for|iso|in search of|we buy|buying|cash for|will buy|part(?:ing)? (?:it )?out|"
    r"rent(?:al)?|lease takeover|trade only|down ?payment|enganche|financ\w*|credit|buy here pay here|"
    r"pagos|payments?|se renta)\b", re.I)
PROBLEM_WORDS = re.compile(
    r"\b(needs? (?:a )?(?:trans|transmission|motor|engine|work|tlc)|bad (?:trans|transmission)|slip\w*|"
    r"mechanic(?:'?s)? special|as[- ]is|doesn'?t (?:move|go|shift)|won'?t (?:move|go|shift)|no reverse|"
    r"lifter|tick\w*|afm|dod|project|not running|non[- ]running|broke|blown|head gaskets?|timing chain|"
    r"jumped time|overheat\w*|knock\w*|misfire\w*|cam phasers?|water pump|dsg|cvt|limp mode)\b", re.I)
PLACEHOLDER = re.compile(r"1234|12345|123456|(\d)\1{2,}")   # $1234, $12345, $1111, $999


@dataclass(frozen=True)
class CardScore:
    ok: bool
    reason: str
    ratio: float | None = None
    profit_at_ask: int | None = None
    fixed_value: int | None = None


def score_card(*, title: str, price: int | None, road_miles: float | None,
               fixed_value: int | None, cfg: Mapping[str, Any], year: int | None = None,
               reposts: int = 1, scope: tuple[bool, str] = (True, ""),
               cheapest_repair: int | None = None, problem_title: bool = False) -> CardScore:
    """reposts: how many listings in this scan share this title and price (scammers repost across cities)."""
    f = cfg["deal_filter"]
    if price is None or price < f["min_price"] or PLACEHOLDER.fullmatch(str(price)):
        return CardScore(False, "placeholder price")
    if NOT_A_SALE.search(title):
        return CardScore(False, "not a vehicle for sale")
    if not scope[0]:
        return CardScore(False, f"out of scope: {scope[1]}")
    if road_miles is not None and road_miles > f["max_road_miles"]:
        return CardScore(False, f"{round(road_miles)} road mi > {f['max_road_miles']} cap")
    if not fixed_value:
        return CardScore(False, "no market value")
    ratio = price / fixed_value
    miles = road_miles if road_miles is not None else f["max_road_miles"]
    profit = round(fixed_value - f["assumed_repair"] - transport_cost(miles, cfg) - cfg["selling"]["cost"] - price)
    if reposts > 1:
        return CardScore(False, f"same title+price posted {reposts}x (likely scam)", ratio, profit, fixed_value)
    if year and year >= f["scam_min_year"] and ratio < f["scam_ratio"]:
        return CardScore(False, f"too cheap to be real ({ratio:.0%} of value, likely scam)", ratio, profit, fixed_value)
    if ratio > f["max_price_ratio"] and not problem_title:        # a named problem is worth a lowball at any ask
        return CardScore(False, f"priced like a runner ({ratio:.0%} of value)", ratio, profit, fixed_value)
    # Best case: the cheapest failure this model can have, and the seller takes a deep lowball. If even that
    # can't clear the minimum profit, reading the listing is a wasted page view.
    p = cfg["profit"]
    best_walk = round(fixed_value - (cheapest_repair or f["assumed_repair"]) - transport_cost(miles, cfg)
                      - cfg["selling"]["cost"] - max(p["min_floor"], p["min_pct_of_sale"] * fixed_value))
    floor = max(p["opening_floor"], f["lowball_floor_pct"] * price)
    if best_walk < floor:
        return CardScore(False, f"can't clear min profit even at a lowball (max pay ${best_walk})", ratio,
                         profit, fixed_value)
    return CardScore(True, "cheap for its model", ratio, profit, fixed_value)


def priority(*, problem_title: bool, problem_search: bool, ratio: float | None, profit: int | None,
             cheap_ratio: float, preferred: bool = False) -> tuple:
    """Sort key for opening cards, best first:
    3  the title names a problem (by profit at asking),
    2  the user's preferred vehicles (the ones they make offers on), problem-search hits first, cheapest first,
    1  surfaced by a problem-keyword search (fuzzy: any Sierra can match "sierra transmission") or cheap,
    0  the rest; a cheap running truck is the most common wasted read."""
    r = ratio or 1
    if problem_title:
        return (3, int(problem_search), profit or 0)
    if preferred:
        return (2, int(problem_search), -r)
    if problem_search or r <= cheap_ratio:
        return (1, int(problem_search), -r)
    return (0, 0, -r)
