"""Copart lot evaluation (pure). Decides which lots belong on the watchlist and the most to bid.

The bot never bids. `max_bid` is shown to the user so they can bid themselves.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from trans_scout.pricing.valuation import transport_cost

MECH_SIGNALS = ("MECHANICAL",)
LIGHT_DAMAGE = {"MECHANICAL", "MINOR DENT/SCRATCHES", "NORMAL WEAR", "VANDALISM", "HAIL", "None", "", None}


@dataclass(frozen=True)
class CopartLot:
    lot: int
    url: str
    year: int | None
    make: str
    model: str
    trim: str
    engine: str | None
    odometer: int | None
    yard: str
    lat: float | None
    lon: float | None
    damage: str | None
    damage2: str | None
    condition: str | None          # RUNS AND DRIVES | ENGINE START PROGRAM | ENHANCED VEHICLES
    sale_status: str               # PURE_SALE | MINIMUM_BID | ON_APPROVAL | ...
    reserve_met: bool
    current_bid: int
    buy_now: int
    title_group: str | None
    auction_ms: int | None
    acv: int | None
    image: str | None
    sold: bool

    @property
    def title(self) -> str:
        return f"{self.year} {self.make.title()} {self.model.title()} {self.trim}".strip()


def copart_fees(bid: float, cfg: Mapping[str, Any]) -> int:
    c = cfg["copart"]
    for top, buyer, virtual in c["fee_tiers"]:
        if bid <= top:
            return int(buyer + virtual + c["fixed_fees"])
    return int(c["fee_tiers"][-1][1] + c["fee_tiers"][-1][2] + c["fixed_fees"])


def max_bid_for(budget: float, cfg: Mapping[str, Any]) -> int:
    """Highest whole-$25 bid where bid + Copart fees <= budget (0 if none)."""
    bid = 0
    while bid + 25 + copart_fees(bid + 25, cfg) <= budget:
        bid += 25
    return bid


def mechanical_signal(lot: CopartLot) -> str | None:
    """Why this lot looks like a failed drivetrain rather than a wreck."""
    if lot.damage in MECH_SIGNALS:
        return "primary damage MECHANICAL"
    if lot.damage2 in MECH_SIGNALS and lot.damage in LIGHT_DAMAGE:
        return "secondary damage MECHANICAL"
    if lot.condition == "ENGINE START PROGRAM" and lot.damage in LIGHT_DAMAGE:
        return "engine starts, not confirmed to drive"
    return None


def sale_ok(lot: CopartLot) -> tuple[bool, str]:
    if lot.sold:
        return False, "sold"
    if lot.sale_status == "PURE_SALE":
        return True, "pure sale"
    if lot.sale_status == "MINIMUM_BID" and lot.reserve_met:
        return True, "minimum bid, reserve met"
    return False, f"{lot.sale_status.lower().replace('_', ' ')}" + (" (reserve not met)" if lot.sale_status == "MINIMUM_BID" else "")


@dataclass(frozen=True)
class LotDecision:
    watch: bool
    reason: str
    signal: str | None
    fast_sale: int | None
    repair: int
    transport: int
    max_bid: int
    profit_at_current: int | None


def evaluate_lot(lot: CopartLot, *, in_scope: bool, repair: int, fixed_value: int | None,
                 road_miles: float | None, cfg: Mapping[str, Any]) -> LotDecision:
    c, v = cfg["copart"], cfg["valuation"]
    miles = road_miles if road_miles is not None else cfg["deal_filter"]["max_road_miles"]
    transport = round(transport_cost(miles, cfg))
    repair_total = repair + c["unknown_mech_extra"]
    signal = mechanical_signal(lot)
    fast_sale = None
    if fixed_value:
        grade = v["grade_pct"][c["condition_grade"]] / v["grade_pct"]["B"]
        title = v["title_pct"]["salvage" if (lot.title_group or "").startswith("SALVAGE") else "clean"]
        fast_sale = round(fixed_value * grade * title)
    budget = None
    if fast_sale:
        min_profit = max(cfg["profit"]["min_floor"], cfg["profit"]["min_pct_of_sale"] * fast_sale)
        budget = fast_sale - repair_total - transport - cfg["selling"]["cost"] - min_profit
    max_bid = max_bid_for(budget, cfg) if budget and budget > 0 else 0
    profit = None
    if fast_sale:
        cost = lot.current_bid + copart_fees(lot.current_bid, cfg)
        profit = round(fast_sale - repair_total - transport - cfg["selling"]["cost"] - cost)

    def d(watch: bool, reason: str) -> LotDecision:
        return LotDecision(watch, reason, signal, fast_sale, repair_total, transport, max_bid, profit)

    if not in_scope:
        return d(False, "not a 6L80/6L90/4L60/AFM vehicle")
    if road_miles is not None and road_miles > cfg["deal_filter"]["max_road_miles"] + 5:
        return d(False, f"{round(road_miles)} road mi > cap")
    if lot.title_group in c["skip_title_groups"]:
        return d(False, f"title {lot.title_group.lower()}")
    if lot.damage in c["skip_damage"] or lot.damage2 in c["skip_damage"]:
        return d(False, f"damage {(lot.damage if lot.damage in c['skip_damage'] else lot.damage2).lower()}")
    if signal is None:
        return d(False, f"no mechanical-failure signal (damage {str(lot.damage).lower()})")
    ok, why = sale_ok(lot)
    if not ok:
        return d(False, why)
    if not fixed_value:
        return d(False, "no market value for this model")
    if max_bid <= 0:
        return d(False, "no profit at any price")
    if lot.current_bid >= max_bid:
        return d(False, f"current bid ${lot.current_bid:,} >= max bid ${max_bid:,}")
    return d(True, f"{why}; {signal}")
