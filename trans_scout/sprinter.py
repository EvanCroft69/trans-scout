"""Sprinter vans (Mercedes-Benz, Dodge and Freightliner Sprinter): bought as cheap project vans, around $1,000,
with or without a running engine. A separate hunt from the failure/repair leads: no repair math, no offers.
The bot finds them, reads the ad for condition words, and lists them on the app's Vans tab."""
from __future__ import annotations

import re
from typing import Any, Mapping

SPRINTER = re.compile(r"\bsprinter\b", re.I)
# Parts and accessories that mention a Sprinter but aren't a van for sale.
NOT_A_VAN = re.compile(r"\b(seats?|wheels?|rims?|tires?|bumper|mirror|headlights?|rack|ladder|part(s|ing)?|"
                       r"door|hood|transmission only|engine only|motor only|turbo|injectors?|bike|stroller)\b", re.I)

# Ads whose text shows they are not a van for sale: a part priced as new, or a job posting.
JUNK_AD = re.compile(r"\b(retails? for|brand new|has all (the )?hardware|busco|chofer|cdl|hiring|"
                     r"driver (wanted|needed)|now hiring|job)\b", re.I)


def is_junk(description: str | None) -> bool:
    return bool(description) and bool(JUNK_AD.search(description))


# Condition words a seller writes, in the order the app shows them. Only what the ad says; nothing is guessed.
CONDITIONS: tuple[tuple[str, str, re.Pattern], ...] = (
    ("no_engine", "No engine", re.compile(r"\b(no|without|w/o|missing( the)?|pulled( the)?) (engine|motor)\b|"
                                          r"\b(engine|motor) (is )?(removed|pulled|out|missing)\b", re.I)),
    ("engine_bad", "Bad engine", re.compile(r"\b(blown|seized|locked up|needs (an? )?(new )?(engine|motor)|"
                                            r"(engine|motor) (is )?(bad|blown|seized|knock\w*)|rod knock|"
                                            r"spun (a )?bearing|threw a rod|cracked block)\b", re.I)),
    ("trans_bad", "Bad transmission", re.compile(r"\b(needs (a )?(new )?trans\w*|trans\w* (is )?(bad|out|slip\w*|"
                                                 r"gone)|no reverse|won'?t shift|limp mode)\b", re.I)),
    ("runs", "Runs", re.compile(r"\b(runs (and|&) drives|runs great|runs good|runs fine|drives great|"
                                r"daily driven?|runs well)\b", re.I)),
    ("no_title", "Title problem", re.compile(r"\b(no title|lost title|bill of sale only|salvage|rebuilt title)\b",
                                             re.I)),
)


def is_sprinter(title: str, year: int | None) -> bool:
    """A Sprinter van listing (needs a model year, so parts ads without one drop out)."""
    return bool(year) and bool(SPRINTER.search(title)) and not NOT_A_VAN.search(title)


def conditions(text: str | None) -> list[tuple[str, str]]:
    """(key, label) of every condition the ad mentions."""
    t = text or ""
    return [(k, label) for k, label, rx in CONDITIONS if rx.search(t)]


def decide(price: int | None, road_miles: float | None, cfg: Mapping[str, Any]) -> tuple[bool, str]:
    """Open the listing (read its ad) when the ask is low enough that a ~$1,000 buy is realistic."""
    s = cfg["sprinter"]
    if price is None or price < s["min_price"]:
        return False, "sprinter: placeholder price"
    if price > s["max_ask"]:
        return False, f"sprinter: asking over ${s['max_ask']:,}"
    if road_miles is not None and road_miles > cfg["deal_filter"]["max_road_miles"]:
        return False, f"sprinter: {round(road_miles)} road mi > cap"
    return True, "sprinter"


def priority(price: int) -> tuple:
    """Above every failure lead (they're few, and the user asked for them), cheapest first."""
    return (9, -price, 0, 0, 0)
