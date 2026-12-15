"""'Other deals': non-GM-transmission vehicle families from config/families.yaml (see that file's header).

Matching, reference values and parts costs are pure lookups; the pipeline does the I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import yaml

from trans_scout.config import CONFIG_DIR


@dataclass(frozen=True)
class Failure:
    key: str
    label: str
    parts: int
    clues: str


@dataclass(frozen=True)
class Family:
    key: str
    label: str
    models: tuple[re.Pattern, ...]
    exclude: re.Pattern | None
    years: tuple[int, int]
    failures: tuple[Failure, ...]
    values: dict[str, tuple[tuple[int, int, int], ...]]

    def failure(self, key: str) -> Failure | None:
        return next((f for f in self.failures if f.key == key), None)

    @property
    def cheapest_parts(self) -> int:
        return min(f.parts for f in self.failures)


@dataclass(frozen=True)
class FamilySearch:
    slug: str
    min_year: int
    max_year: int
    max_price: int
    words: tuple[str, ...]


@dataclass(frozen=True)
class Families:
    families: tuple[Family, ...]
    searches: tuple[FamilySearch, ...]
    keywords: tuple[str, ...]

    def get(self, key: str | None) -> Family | None:
        return next((f for f in self.families if f.key == key), None)


def _norm(title: str) -> str:
    return " " + re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.&\- ]", " ", title.lower())) + " "


def parse(raw: dict[str, Any]) -> Families:
    fams = []
    for key, f in raw["families"].items():
        fams.append(Family(
            key=key, label=f["label"],
            models=tuple(re.compile(p) for p in f["models"]),
            exclude=re.compile(f["exclude"]) if f.get("exclude") else None,
            years=(int(f["years"][0]), int(f["years"][1])),
            failures=tuple(Failure(k, v["label"], int(v["parts"]), v.get("clues", ""))
                           for k, v in f["failures"].items()),
            values={m: tuple(tuple(int(x) for x in band) for band in bands) for m, bands in f["values"].items()},
        ))
    searches = tuple(FamilySearch(s[0], int(s[1]), int(s[2]), int(s[3]), tuple(s[4])) for s in raw.get("search", []))
    return Families(tuple(fams), searches, tuple(raw.get("keywords", [])))


@lru_cache(maxsize=1)
def load(path: Path = CONFIG_DIR / "families.yaml") -> Families:
    return parse(yaml.safe_load(path.read_text()))


def match(title: str, year: int | None, fams: Families | None = None) -> Family | None:
    """The family a listing title belongs to (None if it isn't one of them, or the year/engine rules it out)."""
    if not year:
        return None
    t = _norm(title)
    for f in (fams or load()).families:
        if not (f.years[0] <= year <= f.years[1]):
            continue
        if any(p.search(t) for p in f.models):
            if f.exclude is not None and f.exclude.search(t):
                return None
            return f
    return None


def reference_value(fam: Family, title: str, year: int | None) -> int | None:
    """Quick-sale value once repaired, from the most specific model table that has this year."""
    if not year:
        return None
    t = _norm(title)
    tables = [bands for model, bands in fam.values.items() if model != "default" and f" {model} " in t]
    tables.append(fam.values.get("default", ()))
    for bands in tables:
        for lo, hi, value in bands:
            if lo <= year <= hi:
                return value
    return None


def repair_parts(fam: Family, failed: Iterable[str]) -> int:
    """Parts-only cost of the named failures (unknown keys ignored)."""
    return sum(f.parts for k in dict.fromkeys(failed) if (f := fam.failure(k)) is not None)
