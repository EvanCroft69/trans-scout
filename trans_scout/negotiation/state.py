"""Negotiation rules (PLAN.md "Negotiation" + "Follow-ups"). Pure: no I/O, no clock reads.

The ladder is opener -> mid -> cap. cap = min(target, asking): the most the bot will agree to on its own.
Between cap and walk_away the user decides. Nothing above walk_away is ever offered.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Mapping

from trans_scout.pricing.rounding import marketplace_round


class Intent(str, Enum):
    ACCEPT = "accept"          # seller agrees to our last offer
    COUNTER = "counter"        # seller names a price
    ASK_BEST = "ask_best"      # "what's your best?", "can you do better?"
    REJECT = "reject"          # "no", "firm", "not that low" (no number)
    QUESTION = "question"      # asks us something
    SOLD = "sold"              # sold / pending / no longer available
    OTHER = "other"            # anything else: hand to the user


class Question(str, Enum):
    PICKUP = "pickup"          # when/where can you get it
    PAYMENT = "payment"        # cash? how will you pay
    PURPOSE = "purpose"        # what are you going to do with it
    OTHER = "other"


@dataclass(frozen=True)
class Reply:
    intent: Intent
    price: int | None = None
    question: Question | None = None


@dataclass(frozen=True)
class Ladder:
    steps: tuple[int, ...]     # offers in order, all <= cap
    cap: int                   # the bot agrees on its own up to this
    walk_away: int             # never above this

    @property
    def opener(self) -> int:
        return self.steps[0]


@dataclass(frozen=True)
class Convo:
    ladder: Ladder
    last_offer: int
    counters_used: int = 0     # raises after the opener (max from settings)
    asking: int | None = None


@dataclass(frozen=True)
class Action:
    kind: str                  # send | agree | ask_user | close | handoff
    template: str | None = None  # message template key when a message goes out
    price: int | None = None
    reason: str = ""


def build_ladder(v: Mapping[str, Any], asking: int | None, cfg: Mapping[str, Any]) -> Ladder | None:
    """v is a stored valuation dict. None when there is no offer worth making."""
    n = cfg["negotiation"]
    walk_away, target, opening = int(v.get("walk_away", 0)), int(v.get("target", 0)), int(v.get("opening", 0))
    if walk_away <= 0 or target <= 0 or opening <= 0:
        return None
    cap = min(target, walk_away)
    opener = opening
    if asking:
        cap = min(cap, asking)
        # Not so low the seller ignores it, but leave room for follow-ups and counters to come up.
        firm = min(n["opener_min_pct_of_asking"] * asking, n["opener_max_pct_of_cap"] * cap)
        opener = max(opener, marketplace_round(firm))
        opener = min(opener, marketplace_round(n["opener_pct_of_asking"] * asking))
    opener = min(opener, cap)
    if opener < n["min_offer"]:
        if cap < n["min_offer"]:
            return None
        opener = n["min_offer"]
    mid = marketplace_round((opener + cap) / 2)
    steps = tuple(sorted({opener, mid, cap}))
    return Ladder(steps=steps, cap=cap, walk_away=walk_away)


def next_step(c: Convo) -> int | None:
    return next((s for s in c.ladder.steps if s > c.last_offer), None)


def decide(c: Convo, r: Reply, cfg: Mapping[str, Any]) -> Action:
    max_counters = cfg["negotiation"]["max_counters"]
    can_raise = c.counters_used < max_counters and next_step(c) is not None

    if r.intent is Intent.SOLD:
        return Action("close", reason="sold or pending")
    if r.intent is Intent.ACCEPT:
        return Action("agree", "agree", c.last_offer, "seller accepted our offer")
    if r.intent is Intent.COUNTER and r.price is not None:
        p = r.price
        if p <= c.last_offer or p <= c.ladder.cap:
            return Action("agree", "agree", p, f"seller asked ${p:,}, within the bot's limit (${c.ladder.cap:,})")
        if p <= c.ladder.walk_away:
            return Action("ask_user", None, p, f"seller wants ${p:,}: above target, under walk-away")
        if can_raise:
            return Action("send", "counter", next_step(c), f"seller wants ${p:,}, above walk-away; raising")
        return Action("send", "close_high", None, f"seller wants ${p:,}, above walk-away; no raises left")
    if r.intent in (Intent.ASK_BEST, Intent.REJECT, Intent.COUNTER):
        if can_raise:
            return Action("send", "counter", next_step(c), "seller wants more; raising one step")
        return Action("send", "close_high", None, "no raises left")
    if r.intent is Intent.QUESTION and r.question in (Question.PICKUP, Question.PAYMENT, Question.PURPOSE):
        return Action("send", f"answer_{r.question.value}", c.last_offer, f"canned answer: {r.question.value}")
    return Action("handoff", reason="reply the bot can't handle")


def followup_offer(c: Convo, cfg: Mapping[str, Any]) -> int | None:
    """An unanswered follow-up raises one ladder step (counts as a counter). None: repeat the last offer."""
    if c.counters_used >= cfg["negotiation"]["max_counters"]:
        return None
    return next_step(c)


def after_send(c: Convo, a: Action) -> Convo:
    """State after the action's message went out."""
    if a.kind == "send" and a.template == "counter" and a.price:
        return replace(c, last_offer=a.price, counters_used=c.counters_used + 1)
    return c


@dataclass(frozen=True)
class FollowState:
    status: str                # offered | closed_high
    last_out_at: datetime
    followups_sent: int
    stands_sent: bool
    drop_sent: bool
    asking_at_last_msg: int | None
    asking_now: int | None
    listing_active: bool


def followup(f: FollowState, now: datetime, cfg: Mapping[str, Any]) -> str | None:
    """Which follow-up is due: followup | stands | price_drop | cold | close | None."""
    m = cfg["messaging"]
    if not f.listing_active:
        return "close"
    age = now - f.last_out_at
    dropped = (f.asking_now is not None and f.asking_at_last_msg is not None
               and f.asking_now < f.asking_at_last_msg)
    if dropped and not f.drop_sent and age >= timedelta(hours=m["price_drop_wait_hours"]):
        return "price_drop"
    if f.status == "offered":
        days = m["followup_days"]
        if f.followups_sent < len(days):
            return "followup" if age >= timedelta(days=days[f.followups_sent] - (days[f.followups_sent - 1]
                                                                                   if f.followups_sent else 0)) else None
        return "cold" if age >= timedelta(days=m["cold_after_days"]) else None
    if f.status == "closed_high" and not f.stands_sent and age >= timedelta(days=m["no_followup_days"]):
        return "stands"
    return None


def profit_at(v: Mapping[str, Any], price: int) -> int:
    return int(v["fast_sale"]) - int(v["repair"]) - int(v["transport"]) - int(v["selling"]) - price
