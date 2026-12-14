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
    r"lifter|tick\w*|afm|dod|project|not running|non[- ]running|broke|blown)\b", re.I)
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
               reposts: int = 1) -> CardScore:
    """reposts: how many listings in this scan share this title and price (scammers repost across cities)."""
    f = cfg["deal_filter"]
    if price is None or price < f["min_price"] or PLACEHOLDER.fullmatch(str(price)):
        return CardScore(False, "placeholder price")
    if NOT_A_SALE.search(title):
        return CardScore(False, "not a vehicle for sale")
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
    if ratio > f["max_price_ratio"]:
        return CardScore(False, f"priced like a runner ({ratio:.0%} of value)", ratio, profit, fixed_value)
    return CardScore(True, "cheap for its model", ratio, profit, fixed_value)
