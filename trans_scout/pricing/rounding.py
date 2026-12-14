"""Marketplace-style round numbers: offers people actually type ($800, $2,250, $5,000)."""
from __future__ import annotations


def marketplace_round(amount: float) -> int:
    """Round DOWN to a natural step: $100 under $2k, $250 under $5k, $500 above."""
    if amount <= 0:
        return 0
    step = 100 if amount < 2000 else 250 if amount < 5000 else 500
    return int(amount // step * step)
