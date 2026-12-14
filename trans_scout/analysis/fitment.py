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


_TABLE: FitmentTable | None = None


def table() -> FitmentTable:
    global _TABLE
    if _TABLE is None:
        _TABLE = FitmentTable.load()
    return _TABLE


def normalize_model(text: str) -> str | None:
    """Find the most specific known model name in a listing title."""
    t = " " + re.sub(r"[^a-z0-9.\- ]", " ", text.lower()) + " "
    t = re.sub(r"\s+", " ", t)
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
