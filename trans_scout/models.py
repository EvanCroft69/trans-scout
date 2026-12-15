"""Shared, immutable data types passed between collectors, analysis, pricing and storage."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Source(str, Enum):
    KSL = "ksl"
    FACEBOOK = "facebook"
    COPART = "copart"


class Verdict(str, Enum):
    YES = "yes"
    MAYBE = "maybe"
    NO = "no"


@dataclass(frozen=True)
class Listing:
    """A raw listing as a collector found it."""
    source: Source
    source_id: str
    url: str
    title: str
    price: int | None
    year: int | None = None
    make: str | None = None
    model: str | None = None
    trim: str | None = None
    mileage: int | None = None
    location: str | None = None
    lat: float | None = None
    lon: float | None = None
    description: str = ""
    photos: tuple[str, ...] = ()
    seller_type: str | None = None   # "private" | "dealer" | None
    title_status: str | None = None  # "clean" | "rebuilt" | "salvage" | None
    engine: str | None = None        # e.g. "5.3L 8-Cyl"
    posted_at: str | None = None     # ISO timestamp if known


@dataclass(frozen=True)
class Fitment:
    platform: str
    trans: str          # 6L80E | 6L90E | 4L60E | 4L65E | either | none
    afm: str            # "true" | "false" | "maybe"
    verify: bool = False


@dataclass(frozen=True)
class Analysis:
    """What the local AI read from the description and photos."""
    trans_failure: Verdict = Verdict.NO
    afm_failure: Verdict = Verdict.NO
    confidence: float = 0.0
    symptoms: tuple[str, ...] = ()
    other_damage: bool = False
    engine_damage: bool = False
    title_status: str = "unknown"
    engine_liters: float | None = None
    trans_speeds: int | None = None   # 4 or 6 if the listing says so
    grade: str = "C"                  # A-D from photos
    trim: str | None = None
    summary: str = ""
    already_fixed: bool = False       # "AFM delete done", "new trans"
    photos_graded: int = 0            # photos the vision model actually graded (offers need >= 1)
    visible_damage: tuple[str, ...] = ()
    drive: str | None = None          # 4WD | 2WD from photos
    cab: str | None = None            # regular | extended | crew from photos
    family: str | None = None         # "Other deals" family key (config/families.yaml); None = GM section
    failures: tuple[str, ...] = ()    # family failure keys the listing describes (yes or maybe)
    failures_yes: tuple[str, ...] = ()  # the subset the listing states outright ("yes")
    verified: bool | None = None      # strict second read: True passed, False failed, None not run yet
    verify_notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Valuation:
    fast_sale: int
    repair: int
    transport: int
    selling: int
    min_profit: int
    walk_away: int
    target: int
    opening: int
    comps_used: int
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def viable(self) -> bool:
        return self.walk_away > 0 and self.target > 0
