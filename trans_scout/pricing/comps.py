"""Comparable-listing math: percentiles over private-party running vehicles."""
from __future__ import annotations

from typing import Iterable, Sequence


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolated percentile (same as numpy's default)."""
    if not values:
        raise ValueError("no comps")
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (len(ordered) - 1) * pct / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def matching_prices(
    comps: Iterable[dict],
    *,
    year: int,
    model: str,
    mileage: int | None,
    mileage_band: int,
    year_band: int = 1,
) -> list[int]:
    """Prices of comps with the same model, year +/- year_band and mileage within the band."""
    model_l = model.lower()
    out: list[int] = []
    for c in comps:
        if (c.get("model") or "").lower() != model_l:
            continue
        if c.get("year") is None or abs(c["year"] - year) > year_band:
            continue
        if mileage is not None and c.get("mileage") is not None and abs(c["mileage"] - mileage) > mileage_band:
            continue
        if c.get("price"):
            out.append(int(c["price"]))
    return out
