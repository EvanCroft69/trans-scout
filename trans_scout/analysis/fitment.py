"""Model/year/engine -> transmission + AFM, from config/fitment.yaml."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from trans_scout.config import CONFIG_DIR
from trans_scout.models import Fitment

_ENGINE_CODES = {"5300": 5.3, "4800": 4.8, "6000": 6.0, "6200": 6.2, "4300": 4.3}


@dataclass(frozen=True)
class _Rule:
    platform: str
    models: frozenset[str]
    years: tuple[int, int]
    engines: frozenset[float] | None
    trans: str
    afm: str
    verify: bool


def _known_models(rules: list[_Rule]) -> list[str]:
    names = {m for r in rules for m in r.models}
    return sorted(names, key=len, reverse=True)


class FitmentTable:
    def __init__(self, rules: list[_Rule]):
        self._rules = rules
        self.models = _known_models(rules)

    @classmethod
    def load(cls, path: Path = CONFIG_DIR / "fitment.yaml") -> "FitmentTable":
        raw = yaml.safe_load(path.read_text())
        rules = [
            _Rule(
                platform=r["platform"],
                models=frozenset(m.lower() for m in r["models"]),
                years=(int(r["years"][0]), int(r["years"][1])),
                engines=frozenset(float(e) for e in r["engines"]) if r.get("engines") else None,
                trans=r["trans"],
                afm=str(r["afm"]).lower(),
                verify=bool(r.get("verify", False)),
            )
            for r in raw["rules"]
        ]
        return cls(rules)

    def lookup(self, model: str | None, year: int | None, liters: float | None) -> Fitment | None:
        if not model or not year:
            return None
        model = model.lower()
        for r in self._rules:
            if model not in r.models or not (r.years[0] <= year <= r.years[1]):
                continue
            if liters is not None and r.engines is not None and liters not in r.engines:
                continue
            # Engine unknown: the first year match is used and flagged for verification.
            return Fitment(r.platform, r.trans, r.afm, r.verify or (liters is None and r.engines is not None))
        return None

    def targeted(self, model: str | None, year: int | None, liters: float | None) -> bool | None:
        """Could this model/year (engine if known) have a transmission or AFM we buy? None when unknown."""
        if not model or not year:
            return None
        hits = [r for r in self._rules if model.lower() in r.models and r.years[0] <= year <= r.years[1]
                and (liters is None or r.engines is None or liters in r.engines)]
        return any(r.trans != "none" or r.afm != "false" for r in hits)

    def cheapest_repair(self, model: str | None, year: int | None, liters: float | None,
                        repair: dict) -> int | None:
        """Cheapest failure we could be buying on this model/year: sets the best-case profit of a search card."""
        if not model or not year:
            return None
        costs = []
        for r in self._rules:
            if model.lower() not in r.models or not (r.years[0] <= year <= r.years[1]):
                continue
            if liters is not None and r.engines is not None and liters not in r.engines:
                continue
            if r.trans == "either":
                costs.append(min(repair["4L60E"], repair["6L80E"]))
            elif r.trans in repair:
                costs.append(repair[r.trans])
            if r.afm != "false":
                costs.append(repair["afm"])
        return min(costs) if costs else None


_TABLE: FitmentTable | None = None


def table() -> FitmentTable:
    global _TABLE
    if _TABLE is None:
        _TABLE = FitmentTable.load()
    return _TABLE


def normalize_model(text: str) -> str | None:
    """Find the most specific known model name in a listing title."""
    # Facebook labels many years "(classic)"; the year decides the platform, so the label is dropped.
    t = " " + re.sub(r"[^a-z0-9.\- ]", " ", re.sub(r"\(?\bclassic\b\)?", " ", text.lower())) + " "
    t = re.sub(r"\s+", " ", t)
    # Facebook's own model list titles many GM trucks "Chevrolet 1500 Extended Cab" / "GMC 2500 HD".
    t = re.sub(r" (?:chevrolet|chevy) (1500|2500|3500)( hd)? ", lambda m: f" silverado {m.group(1)}{'hd' if m.group(2) else ''} ", t)
    t = re.sub(r" gmc (1500|2500|3500)( hd)? ", lambda m: f" sierra {m.group(1)}{'hd' if m.group(2) else ''} ", t)
    for name in table().models:
        if f" {name} " in t:
            return name
    return None


def extract_liters(text: str | None) -> float | None:
    if not text:
        return None
    t = text.lower()
    m = re.search(r"\b([4-6]\.[0-8])\s*(?:l\b|liter|litre|v8|v6|\b)", t)
    if m:
        return float(m.group(1))
    for code, liters in _ENGINE_CODES.items():
        if code in t:
            return liters
    return None


DIESEL = re.compile(r"\b(diesel|duramax|cummins|allison|lml|lmm|lbz|lb7|l5p)\b", re.I)
_V8_CAMARO = re.compile(r"\b(ss|zl1|1ss|2ss|v8|6\.2)\b", re.I)


def cheapest_repair(title: str, year: int | None, repair: dict) -> int | None:
    return table().cheapest_repair(normalize_model(title), year, extract_liters(title), repair)


def card_in_scope(title: str, year: int | None) -> tuple[bool, str]:
    """Search-card gate: can this title/year be one of our vehicles? (Engine is rarely in the title.)"""
    if DIESEL.search(title):
        return False, "diesel (Allison, not ours)"
    model = normalize_model(title)
    liters = extract_liters(title)
    if model and model.startswith("camaro") and (year or 0) >= 2010 and not _V8_CAMARO.search(title):
        return False, "Camaro without SS/ZL1 in the title (V6 = 6L50)"
    ok = table().targeted(model, year, liters)
    if ok is False:
        return False, f"no 6L80/6L90/4L60/AFM in a {year} {model}"
    return True, ""
