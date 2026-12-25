"""Car haulers: a trailer big enough to bring home a broken Suburban (about 5,800 lb, 18.5 ft long), bought at a
good used price. A separate hunt from the failure/repair leads: no repair math, no offers. The bot finds them,
reads the size and rating from the ad, and lists them on the app's Haulers tab.

What "fits a Suburban" means here: a deck of at least [hauler] min_deck_ft (18 ft) and a rating of at least
[hauler] min_gvwr (9,900 lb, i.e. two 5,200 lb axles). A 7,000 lb trailer weighs ~2,000 lb itself, so it can only
carry ~5,000 lb: too little for a Suburban. Pure functions, no I/O."""
from __future__ import annotations

import re
from typing import Any, Mapping

# A trailer for hauling a vehicle, named in the title.
HAULER = re.compile(r"\b((car|auto|vehicle)[\s-]*(hauler|trailer|transport(er)?)|"
                    r"flat\s?bed trailer|equipment trailer|tilt(ing)?[\s-]*(deck|bed)?[\s-]*trailer|"
                    r"deck[\s-]?over|dove\s?tail trailer|(7|9\.9|10|12|14|16)\s?k\s+(lb\s+)?"
                    r"(flat\s?bed |car |tilt )?trailer)\b", re.I)
# Trailers that can't carry a Suburban, or ads that aren't a trailer for sale.
NOT_A_HAULER = re.compile(r"\b(tow[\s-]?dolly|dolly|utility trailer|boat|pontoon|camper|travel trailer|toy hauler|"
                          r"fifth wheel|5th wheel|rv|horse|livestock|stock trailer|cargo trailer|dump|motorcycle|"
                          r"atv|utv|snowmobile|sled|jet ?ski|kayak|ramps? only|winch only|axles?\s(only|for sale)|"
                          r"hitch|fenders?|tires?|wheels?|straps|lights? kit|wanted|iso|looking for|"
                          r"for rent|rental|hauling service)\b", re.I)
# Ad text that shows it's a service or a rental, not a trailer for sale.
JUNK_AD = re.compile(r"\b(for rent|rental|rent (a|my|our)|per day|/day|hauling services?|we haul|i haul|"
                     r"transport services?|will haul|looking for|wanted)\b", re.I)

_FT = r"(?:'|’|′|ft\b|feet\b|foot\b|-?ft\b)"
LENGTH = re.compile(rf"\b(1[4-9]|2[0-9]|30)\s*{_FT}|\b(?:\d{{1,3}}\s*(?:\"|in\b)?\s*[x×]\s*)(1[4-9]|2[0-9]|30)\b",
                    re.I)
# 10k, 9.9k, 14k (with or without lb / gvw / gvwr)
K_RATING = re.compile(r"\b(5|6|7|7\.7|8|9\.9|10|12|14|15|16)\s?k\b(?!\s*(?:lbs?\s*)?(?:mi\b|miles|winch|hitch|jack))", re.I)
LB_RATING = re.compile(r"\b(\d{1,2}),?(\d{3})\s*(?:lbs?|pounds?|#)?\s*(?:gvw|gvwr|capacity|rated|lbs?\b|pounds?\b)",
                       re.I)
AXLE = re.compile(r"\b(3,?500|5,?200|6,?000|7,?000|3\.5\s?k|5\.2\s?k|6\s?k|7\s?k|5\s?k)\s*(?:lbs?|#)?\s*axles?\b",
                  re.I)

FEATURES: tuple[tuple[str, str, str, re.Pattern], ...] = (
    # key, label, tone, pattern
    ("brakes", "Brakes", "good", re.compile(r"\b(electric|elec\.?|e-?|disc|surge)\s*brakes?|"
                                            r"brakes? (on )?(both|all|each)|(both|dual) axles? (have )?brakes?", re.I)),
    ("no_brakes", "No brakes", "fail", re.compile(r"\bno brakes?|brakes? (don'?t|do not|doesn'?t) work", re.I)),
    ("ramps", "Ramps", "good", re.compile(r"\bramps?\b|slide[\s-]?in ramps?", re.I)),
    ("tilt", "Tilt deck", "good", re.compile(r"\btilt(ing)?\b", re.I)),
    ("dovetail", "Dovetail", "good", re.compile(r"\bdove\s?tail\b", re.I)),
    ("winch", "Winch", "good", re.compile(r"\bwinch\b", re.I)),
    ("gooseneck", "Gooseneck hitch", "warn", re.compile(r"\bgoose\s?neck\b", re.I)),
    ("enclosed", "Enclosed", "info", re.compile(r"\benclosed\b", re.I)),
    ("no_title", "Title problem", "fail", re.compile(r"\b(no title|lost title|bill of sale only)\b", re.I)),
)


def is_hauler(title: str) -> bool:
    """A car hauler / flatbed / equipment trailer for sale, named in the title."""
    return bool(HAULER.search(title)) and not NOT_A_HAULER.search(title)


def is_junk(description: str | None) -> bool:
    return bool(description) and bool(JUNK_AD.search(description))


def deck_ft(text: str | None) -> int | None:
    """Longest deck length the ad states (14-30 ft), e.g. 20', 20ft, 7x20, 83" x 18."""
    found = [int(a or b) for a, b in LENGTH.findall(text or "")]
    return max(found) if found else None


def _num(s: str) -> float:
    return float(s.replace(",", "").lower().replace("k", "").strip())


def gvwr(text: str | None) -> int | None:
    """Highest weight rating the ad states, in lb: '10k', '9,990 GVW', or two '5200 lb axles' (= 10,400)."""
    t = text or ""
    found: list[int] = [round(float(m) * 1000) for m in K_RATING.findall(t)]
    found += [int(a + b) for a, b in LB_RATING.findall(t) if 5000 <= int(a + b) <= 20000]
    for m in AXLE.findall(t):
        v = _num(m)
        found.append(round((v * 1000 if v < 100 else v) * 2))   # tandem axles
    found = [v for v in found if 5000 <= v <= 20000]
    return max(found) if found else None


def features(text: str | None) -> list[tuple[str, str, str]]:
    """(key, label, tone) of every feature the ad mentions. 'No brakes' wins over 'Brakes'."""
    t = text or ""
    got = [(k, label, tone) for k, label, tone, rx in FEATURES if rx.search(t)]
    if any(k == "no_brakes" for k, _, _ in got):
        got = [g for g in got if g[0] != "brakes"]
    return got


def fit(text: str | None, cfg: Mapping[str, Any]) -> tuple[str, str]:
    """('fits' | 'small' | 'check', reason) for carrying a Suburban, from what the ad states."""
    h = cfg["hauler"]
    length, rating = deck_ft(text), gvwr(text)
    if length is not None and length < h["min_deck_ft"]:
        return "small", f"{length} ft deck, need {h['min_deck_ft']}+"
    if rating is not None and rating < h["min_gvwr"]:
        return "small", f"rated {rating:,} lb, need {h['min_gvwr']:,}+"
    if length is not None and rating is not None:
        return "fits", f"{length} ft, {rating:,} lb"
    missing = " and ".join(x for x, v in (("length", length), ("rating", rating)) if v is None)
    return "check", f"ad doesn't give the {missing}"


def decide(title: str, price: int | None, road_miles: float | None, cfg: Mapping[str, Any]) -> tuple[bool, str]:
    """Open the listing (read its ad) when the ask is in range and the title doesn't already show it's too small."""
    h = cfg["hauler"]
    if price is None or price < h["min_price"]:
        return False, "hauler: placeholder price"
    if price > h["max_ask"]:
        return False, f"hauler: asking over ${h['max_ask']:,}"
    if road_miles is not None and road_miles > h["max_road_miles"]:
        return False, f"hauler: {round(road_miles)} road mi > {h['max_road_miles']}"
    verdict, why = fit(title, cfg)
    if verdict == "small":
        return False, f"hauler: too small ({why})"
    return True, "hauler"


def priority(price: int) -> tuple:
    """Below Sprinters, above every failure lead; cheapest first. collect caps how many open per scan."""
    return (8, -price, 0, 0, 0)
