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
    max_pay: int | None = None        # most we could pay in the best case (cheapest failure, minimum profit)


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
    if ratio < f["scam_ratio"] and ((year and year >= f["scam_min_year"])
                                    or fixed_value >= f.get("scam_min_value", 10**9)):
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
    return CardScore(True, "cheap for its model", ratio, profit, fixed_value, best_walk)


def priority(*, problem_title: bool, problem_search: bool, ratio: float | None, profit: int | None,
             cheap_ratio: float, preferred: bool = False, max_pay: int | None = None) -> tuple:
    """Sort key for opening cards, best first. Tier by how strongly the card points at a failure:
    3  the title names a problem,
    2  surfaced by a problem-keyword search, or priced far under a runner,
    0  the rest (cheap-ish, nothing says it's broken).
    Within a tier, the biggest upside first: max_pay is the most we could pay and still clear the minimum
    profit, so a high value means room to buy. Every $3,000+ lead so far had a big max_pay; low-value SUVs
    came back with $100-900 targets. Preferred vehicles only break ties."""
    r = ratio or 1
    room = max_pay or 0
    if problem_title:
        tier = 3
    elif problem_search or r <= cheap_ratio:
        tier = 2
    else:
        tier = 0
    return (tier, room, int(preferred), int(problem_search), -r)
