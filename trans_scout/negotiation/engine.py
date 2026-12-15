"""Conversation bookkeeping: turns the pure rules (state.py) into outbox messages, status changes and phone
notices. Synchronous and browser-free: the runner does the Facebook I/O, the web app calls the user actions."""
from __future__ import annotations

import json
import logging
import random
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from trans_scout.negotiation import templates
from trans_scout.negotiation.state import (Action, Convo, FollowState, Intent, Ladder, Reply, after_send,
                                           build_ladder, decide, followup, followup_offer, profit_at)
from trans_scout.storage import convos, db

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Notice:
    title: str
    message: str
    path: str = "/inbox"
    priority: str = "default"


def _json(text: str | None) -> dict[str, Any]:
    return json.loads(text or "{}") if text else {}


def _failures(a: Mapping[str, Any]) -> tuple[bool, bool]:
    return a.get("trans_failure") in ("yes", "maybe"), a.get("afm_failure") in ("yes", "maybe")


def ladder_of(row: Any) -> Ladder:
    d = _json(row["ladder"])
    return Ladder(steps=tuple(d["steps"]), cap=d["cap"], walk_away=d["walk_away"])


def convo_of(row: Any) -> Convo:
    return Convo(ladder=ladder_of(row), last_offer=row["last_offer"], counters_used=row["counters_used"],
                 asking=row["asking_at_last_msg"])


def _status_for_new(cfg: Mapping[str, Any], opener: bool = False) -> str:
    """First offers wait for your tap (approve_mode). Counters, answers and follow-ups stay inside the ladder
    you approved with the opener, so they go out on their own unless approve_replies is on."""
    m = cfg["messaging"]
    return "draft" if (m["approve_mode"] if opener else m["approve_replies"]) else "approved"


def _queue(conn: sqlite3.Connection, conv_id: int, kind: str, price: int | None, title: str, a: Mapping[str, Any],
           status: str, rng: random.Random | None = None) -> int:
    trans, afm = _failures(a)
    problem = templates.family_problem(a.get("failures") or ()) if a.get("family") else None
    text, variant = templates.render(kind, offer=price, title=title, trans=trans, afm=afm, rng=rng, problem=problem)
    return convos.add_message(conn, conv_id, "out", kind, text, status=status, price=price, variant=variant)


# ---------------- openers ----------------
def offer_blockers(row: Any, cfg: Mapping[str, Any]) -> list[str]:
    """Why this lead can't get an opener yet (empty list = ready). row is a listings row joined with deals."""
    a, v, f = _json(row["analysis"]), _json(row["valuation"]), _json(row["fitment"])
    n, cap = cfg["negotiation"], cfg["capital"]
    why = []
    if row["source"] != "facebook":
        why.append("only Facebook is messaged for now")
    if not row["active"]:
        why.append("listing is gone")
    if not row["is_target"] or not v.get("viable"):
        why.append("not a profitable lead")
    if a.get("is_parts"):
        why.append("parts listing")
    if (a.get("photos_graded") or 0) < n["min_photos_graded"]:
        why.append("no photo graded yet")
    if (a.get("confidence") or 0) < n["min_confidence"]:
        why.append("AI not sure enough it failed")
    if a.get("verified") is not True:
        why.append("not confirmed by the second read" if a.get("verified") is False else "second read pending")
    if f.get("platform") in ("GMT800", "GMT900", "K2XX", "T1XX") and f.get("platform") not in cap["generations"]:
        why.append(f"{f.get('platform')} switched off in settings")
    if "stage" in row.keys() and row["stage"] not in (None, "lead"):
        why.append(f"deal is already '{row['stage']}'")
    return why


def ladder_for(row: Any, cfg: Mapping[str, Any]) -> Ladder | None:
    v = dict(_json(row["valuation"]))
    spend = cfg["capital"]["max_spend_per_vehicle"]
    if spend:
        v["walk_away"] = min(int(v.get("walk_away", 0)), spend)
        v["target"] = min(int(v.get("target", 0)), spend)
    return build_ladder(v, row["price"], cfg)


def draft_openers(conn: sqlite3.Connection, cfg: Mapping[str, Any], now: datetime, *,
                  grade: Callable[[Any], bool] | None = None, rng: random.Random | None = None) -> list[Notice]:
    """Create opener drafts for ready leads, best profit first, within today's opener cap.
    grade(row) runs the photo grader for leads with no graded photo; it returns True if it graded one."""
    day = now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    used = convos.sent_today(conn, day, openers=True) + conn.execute(
        "SELECT count(*) FROM messages WHERE kind='opener' AND status IN ('draft','approved')").fetchone()[0]
    room = cfg["messaging"]["daily_cap"]["facebook"] - used
    if room <= 0:
        return []
    rows = conn.execute(
        "SELECT l.*, d.stage FROM listings l JOIN deals d ON d.listing_id=l.id "
        "WHERE l.is_target=1 AND l.active=1 AND d.stage='lead' AND l.source='facebook' "
        "AND NOT EXISTS (SELECT 1 FROM conversations c WHERE c.listing_id=l.id)").fetchall()
    rows = sorted(rows, key=lambda r: -profit_at(_json(r["valuation"]), r["price"] or 0)
                  if _json(r["valuation"]).get("fast_sale") else 0)
    made = 0
    for row in rows:
        if made >= room:
            break
        why = offer_blockers(row, cfg)
        if why == ["no photo graded yet"] and grade is not None and grade(row):
            row = db.get_listing(conn, row["id"])
            why = offer_blockers(row, cfg)
        if why:
            log.info("no opener for %s: %s", row["id"], "; ".join(why))
            continue
        ladder = ladder_for(row, cfg)
        if ladder is None:
            continue
        conv_id = convos.create(conn, row["id"], row["source"], asdict(ladder), ladder.opener, row["price"])
        _queue(conn, conv_id, "opener", ladder.opener, row["title"], _json(row["analysis"]),
               _status_for_new(cfg, opener=True), rng)
        made += 1
    if made and cfg["messaging"]["approve_mode"]:
        return [Notice(f"{made} offer{'s' if made > 1 else ''} ready to approve",
                       "Open the Offers tab, check the wording and tap Send.")]
    return []


# ---------------- after a send ----------------
def mark_sent(conn: sqlite3.Connection, msg: Any, *, thread_url: str | None = None,
              seller_name: str | None = None, seller_key: str | None = None) -> None:
    convos.set_message(conn, msg["id"], "sent")
    conv = convos.get(conn, msg["conversation_id"])
    fields: dict[str, Any] = {"last_out_at": db.now(), "asking_at_last_msg": conv["price"]}
    if thread_url:
        fields["thread_url"] = thread_url
    if seller_name:
        fields["seller_name"] = seller_name
    if seller_key:
        fields["seller_key"] = seller_key
    kind = msg["kind"]
    if kind == "opener":
        fields["status"] = "offered"
        db.set_stage(conn, conv["listing_id"], "offered")
    elif kind == "counter":
        c = after_send(convo_of(conv), Action("send", "counter", msg["price"]))
        fields.update(last_offer=c.last_offer, counters_used=c.counters_used, status="offered")
    elif kind == "close_high":
        fields["status"] = "closed_high"
    elif kind == "followup_raise":
        c = after_send(convo_of(conv), Action("send", "counter", msg["price"]))
        fields.update(last_offer=c.last_offer, counters_used=c.counters_used,
                      followups_sent=conv["followups_sent"] + 1)
    elif kind in ("followup", "stands", "price_drop"):
        fields["followups_sent"] = conv["followups_sent"] + (kind == "followup")
        fields["stands_sent"] = conv["stands_sent"] or kind == "stands"
        fields["drop_sent"] = conv["drop_sent"] or kind == "price_drop"
    elif kind.startswith("answer_"):
        fields["status"] = "offered"
    convos.update(conn, conv["id"], **fields)


def mark_unsendable(conn: sqlite3.Connection, msg: Any, reason: str) -> Notice | None:
    """The listing page said we already messaged, or the ad is gone: never retry."""
    convos.set_message(conn, msg["id"], "failed", error=reason)
    conv = convos.get(conn, msg["conversation_id"])
    if reason == "already_contacted":
        convos.update(conn, conv["id"], status="handoff", note="You already messaged this seller yourself")
        return None
    convos.update(conn, conv["id"], status="closed", note=reason)
    db.set_stage(conn, conv["listing_id"], "lost")
    return None


# ---------------- seller replies ----------------
def new_inbound(stored: Sequence[str], thread_theirs: Sequence[str]) -> list[str]:
    """Their messages in the thread that we have not stored yet (order kept)."""
    stored_list = list(stored)
    if list(thread_theirs[:len(stored_list)]) == stored_list:
        return list(thread_theirs[len(stored_list):])
    seen = set(stored_list)
    return [t for t in thread_theirs if t not in seen]


def apply_reply(conn: sqlite3.Connection, conv: Any, texts: Sequence[str], reply: Reply,
                cfg: Mapping[str, Any], rng: random.Random | None = None) -> list[Notice]:
    """Store the seller's new message(s), decide, queue the answer, return notices for the phone."""
    for t in texts:
        convos.add_message(conn, conv["id"], "in", "reply", t, status="received", intent=reply.intent.value,
                           price=reply.price)
    if conv["status"] in ("agreed", "handoff", "closed", "needs_user"):
        return [Notice(f"New message: {conv['title']}", texts[-1][:200], f"/convo/{conv['id']}")]
    db.set_stage(conn, conv["listing_id"], "negotiating")
    v, a = _json(conv["valuation"]), _json(conv["analysis"])
    action = decide(convo_of(conv), reply, cfg)
    base = {"last_in_at": db.now()}
    path, title = f"/convo/{conv['id']}", conv["title"]
    if action.kind == "agree":
        convos.update(conn, conv["id"], **base, status="agreed", agreed_price=action.price,
                      seller_price=reply.price)
        _queue(conn, conv["id"], "agree", action.price, title, a, _status_for_new(cfg), rng)
        profit = profit_at(v, action.price) if v.get("fast_sale") else None
        extra = " Tap to send the confirmation." if cfg["messaging"]["approve_replies"] else ""
        return [Notice(f"PRICE AGREED: {title} ${action.price:,}",
                       f"Est. profit ${profit:,} after repair, fuel and selling. Set up pickup with the seller.{extra}"
                       if profit is not None else f"Set up pickup with the seller.{extra}", path, "high")]
    if action.kind == "ask_user":
        convos.update(conn, conv["id"], **base, status="needs_user", seller_price=action.price)
        profit = profit_at(v, action.price)
        return [Notice(f"Seller wants ${action.price:,}: {title}",
                       f"Profit at ${action.price:,} ≈ ${profit:,} (walk-away ${convo_of(conv).ladder.walk_away:,}). "
                       "Accept, counter or pass?", path, "high")]
    if action.kind == "close":
        convos.update(conn, conv["id"], **base, status="closed", note=action.reason)
        db.set_stage(conn, conv["listing_id"], "lost")
        return []
    if action.kind == "handoff":
        convos.update(conn, conv["id"], **base, status="handoff", note=action.reason)
        return [Notice(f"Seller needs you: {title}", texts[-1][:200], path, "high")]
    convos.update(conn, conv["id"], **base, status="negotiating", seller_price=reply.price)
    _queue(conn, conv["id"], action.template or "counter", action.price, title, a, _status_for_new(cfg), rng)
    return [Notice(f"Reply drafted: {title}", "Approve it in the Offers tab.", path)] \
        if cfg["messaging"]["approve_replies"] else []


# ---------------- follow-ups ----------------
def draft_followups(conn: sqlite3.Connection, cfg: Mapping[str, Any], now: datetime,
                    rng: random.Random | None = None) -> int:
    made = 0
    for conv in convos.by_status(conn, "offered", "closed_high"):
        if not conv["last_out_at"] or convos.pending_drafts(conn, conv["id"]):
            continue
        if conv["status"] == "offered" and conv["last_in_at"] and conv["last_in_at"] > conv["last_out_at"]:
            continue
        due = followup(FollowState(
            status=conv["status"], last_out_at=datetime.fromisoformat(conv["last_out_at"]),
            followups_sent=conv["followups_sent"], stands_sent=bool(conv["stands_sent"]),
            drop_sent=bool(conv["drop_sent"]), asking_at_last_msg=conv["asking_at_last_msg"],
            asking_now=conv["price"], listing_active=bool(conv["active"])), now, cfg)
        if due is None:
            continue
        if due == "close":
            convos.update(conn, conv["id"], status="closed", note="listing gone")
            db.set_stage(conn, conv["listing_id"], "lost")
        elif due == "cold":
            convos.update(conn, conv["id"], status="cold")
            db.set_stage(conn, conv["listing_id"], "cold")
        else:
            offer = conv["last_offer"] if due != "stands" else ladder_of(conv).cap
            if due == "followup" and (raised := followup_offer(convo_of(conv), cfg)) is not None:
                due, offer = "followup_raise", raised
            _queue(conn, conv["id"], due, offer, conv["title"], _json(conv["analysis"]), _status_for_new(cfg), rng)
            made += 1
    return made


# ---------------- user actions (web app) ----------------
def approve(conn: sqlite3.Connection, msg_id: int, text: str | None = None) -> None:
    msg = convos.get_message(conn, msg_id)
    if msg is None or msg["status"] != "draft":
        raise ValueError("not a draft")
    clean = " ".join((text or msg["text"]).split())[:600] or msg["text"]
    convos.set_message(conn, msg_id, "approved", text=clean)


def skip(conn: sqlite3.Connection, msg_id: int) -> None:
    msg = convos.get_message(conn, msg_id)
    if msg is None or msg["status"] not in ("draft", "approved"):
        raise ValueError("nothing to skip")
    convos.set_message(conn, msg_id, "skipped")
    if msg["kind"] == "opener":
        convos.update(conn, msg["conversation_id"], status="skipped")


def user_decision(conn: sqlite3.Connection, conv_id: int, choice: str, price: int | None,
                  rng: random.Random | None = None) -> None:
    """Accept / counter / pass / takeover from the app. The user's tap is the approval."""
    conv = convos.get(conn, conv_id)
    if conv is None:
        raise ValueError("no such conversation")
    a, lad = _json(conv["analysis"]), ladder_of(conv)
    if choice == "accept":
        p = price or conv["seller_price"]
        if not p:
            raise ValueError("no price to accept")
        convos.update(conn, conv_id, status="agreed", agreed_price=p)
        _queue(conn, conv_id, "agree", p, conv["title"], a, "approved", rng)
    elif choice == "counter":
        if not price or price <= 0:
            raise ValueError("enter a counter price")
        if price > lad.walk_away:
            raise ValueError(f"${price:,} is above your walk-away (${lad.walk_away:,})")
        convos.update(conn, conv_id, status="negotiating")
        _queue(conn, conv_id, "counter", price, conv["title"], a, "approved", rng)
    elif choice == "pass":
        convos.update(conn, conv_id, status="negotiating")
        _queue(conn, conv_id, "close_high", None, conv["title"], a, "approved", rng)
    elif choice == "takeover":
        conn.execute("UPDATE messages SET status='skipped' WHERE conversation_id=? AND direction='out' "
                     "AND status IN ('draft','approved')", (conv_id,))
        convos.update(conn, conv_id, status="handoff", note="You took over")
    else:
        raise ValueError(f"unknown choice {choice!r}")
