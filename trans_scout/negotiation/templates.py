"""Short, Marketplace-style messages (PLAN.md "Message templates"). Rotated; the variant is recorded for stats."""
from __future__ import annotations

import random
import re

TEMPLATES: dict[str, tuple[str, ...]] = {
    "opener": (
        "Hey is this still available? Would you take ${offer} cash? I can grab it tomorrow",
        "Would you do ${offer} cash as is? I can come get it today or tomorrow",
        "Hi! ${offer} cash and I'll tow it, can pick up tomorrow. Interested?",
        "Still available? I'd do ${offer} cash, can come today",
    ),
    "counter": (
        "Could you do ${offer}? I can come today",
        "Best I can do is ${offer} cash, I'd pick it up tomorrow",
        "I could do ${offer} cash and haul it off for you",
    ),
    "agree": (
        "Deal, ${offer} works. Let me figure out a time to grab it and I'll message you shortly",
        "Sounds good, ${offer} it is. I'll message you soon to set up pickup",
    ),
    "close_high": (
        "That's more than I can do on it with the {problem}. If it doesn't sell let me know",
        "Too much for me with the {problem} unfortunately. Offer stands if anything changes",
    ),
    "followup": (
        "Hey just checking if you still have this? ${offer} cash still stands",
        "Still interested if you haven't sold it, ${offer} cash and I can grab it this week",
    ),
    "followup_raise": (
        "Hey still have this? I could do ${offer} cash and come grab it this week",
        "Just checking back on the {model}. If it's still around I can do ${offer} cash, pick up whenever works",
        "Still interested if you haven't sold it. Could come up to ${offer} cash and get it out of your way",
    ),
    "stands": (
        "Hey is the {model} still around? ${offer} cash still stands if you want it gone",
    ),
    "price_drop": (
        "Saw you dropped the price, would you do ${offer}? Can pick up tomorrow",
    ),
    "answer_pickup": (
        "I can come today or tomorrow with a trailer. Would you do ${offer}?",
    ),
    "answer_payment": (
        "Cash. ${offer} and I'll bring a trailer",
    ),
    "answer_purpose": (
        "I fix these, I'll do the {problem} myself. ${offer} cash work?",
    ),
}

_MODEL_WORDS = ("silverado", "sierra", "tahoe", "yukon", "suburban", "avalanche", "escalade", "express",
                "savana", "camaro", "corvette", "g8", "ram", "durango", "wrangler", "explorer", "expedition",
                "jetta", "gti", "gli", "passat", "tiguan", "outback", "forester", "legacy", "impreza", "odyssey",
                "pilot", "accord", "mdx", "ridgeline", "traverse", "acadia", "enclave", "outlook", "equinox",
                "terrain", "caravan", "sonata", "optima", "sorento")
_SPECIAL = {"g8": "G8", "gti": "GTI", "gli": "GLI", "mdx": "MDX", "ram": "Ram"}
_PHRASES = [(r"\bgrand cherokee\b", "Grand Cherokee"), (r"\bf[- ]?150\b", "F-150"),
            (r"\btown (?:and|&) country\b", "Town & Country"), (r"\bsanta fe\b", "Santa Fe")]
# How a seller would say each family failure ("I'll do the {problem} myself").
FAILURE_WORDS = {"lifters": "lifters", "trans": "transmission", "oil_cooler": "oil cooler",
                 "phasers": "cam phasers", "ecoboost_chain": "timing chain", "timing_chain": "timing chain",
                 "water_pump": "water pump", "ptu": "PTU", "dsg": "DSG", "head_gasket": "head gaskets",
                 "cvt": "transmission", "vcm": "misfire", "oil_burn": "oil burning", "rocker": "ticking",
                 "engine": "engine"}


def short_model(title: str) -> str:
    """'2012 GMC Yukon SLT 4x4' -> 'Yukon'. Falls back to 'truck'."""
    low = title.lower()
    for pattern, name in _PHRASES:
        if re.search(pattern, low):
            return name
    for w in _MODEL_WORDS:
        if re.search(rf"\b{w}\b", low):
            return _SPECIAL.get(w, w.capitalize())
    return "truck"


def family_problem(failures: tuple[str, ...] | list[str]) -> str:
    words = list(dict.fromkeys(FAILURE_WORDS.get(f, "repair") for f in failures)) or ["repair"]
    return " and ".join(words[:2])


def problem_words(trans: bool, afm: bool) -> str:
    if trans and afm:
        return "trans and lifters"
    return "lifters" if afm else "transmission"


def render(kind: str, *, offer: int | None, title: str, trans: bool = True, afm: bool = False,
           rng: random.Random | None = None, problem: str | None = None) -> tuple[str, int]:
    """Returns (text, variant index)."""
    options = TEMPLATES[kind]
    i = (rng or random).randrange(len(options))
    text = (options[i]
            .replace("{offer}", f"{offer:,}" if offer is not None else "")
            .replace("{model}", short_model(title))
            .replace("{problem}", problem or problem_words(trans, afm)))
    return text, i
