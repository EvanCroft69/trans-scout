"""One messaging pass between scans: draft offers and follow-ups, send approved messages, read seller replies.
Gated by messaging hours, the Facebook page-load budget (shared with scans) and the daily message caps."""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Mapping

from trans_scout import pipeline, safety
from trans_scout.analysis import reader
from trans_scout.collectors.base import BotCheck, browser, first_page, pause
from trans_scout.models import Analysis
from trans_scout.negotiation import engine, replies
from trans_scout.negotiation.messengers import facebook as fb
from trans_scout.notify.ntfy import push
from trans_scout.storage import convos, db

log = logging.getLogger(__name__)
WATCH = ("offered", "negotiating", "closed_high", "needs_user", "agreed")
MAX_SENDS_PER_PASS = 6


def in_message_hours(now: datetime, cfg: Mapping[str, Any]) -> bool:
    lo, hi = cfg["messaging"]["hours"]
    return lo <= now.hour < hi


def _day_start_utc(now: datetime) -> str:
    return now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()


def photo_grader(conn: Any, cfg: Mapping[str, Any]):  # noqa: ANN201
    """Grade photos for a lead that has none graded, then re-price it. Returns True if a photo was graded."""
    def grade(row: Any) -> bool:
        fields = asdict(pipeline.stored_analysis(row))
        fields = reader.grade_photos(pipeline.row_to_listing(row), fields, cfg)
        if not fields.get("photos_graded"):
            return False
        new = Analysis(**fields)
        pipeline.evaluate(conn, row, cfg, analyze=lambda listing, c: (new, False))
        conn.commit()
        return True
    return grade


def _push_all(notices: list[engine.Notice], cfg: Mapping[str, Any]) -> None:
    for n in notices:
        push(n.title, n.message, cfg, path=n.path, priority=n.priority)


async def _send_one(page: Any, conn: Any, msg: Any, cfg: Mapping[str, Any]) -> list[engine.Notice]:
    """Send one approved message. Never retries a send that may have gone out."""
    convos.log_page(conn, "facebook", "send")
    if msg["kind"] == "opener":
        res = await fb.send_opener(page, msg["url"], msg["text"],
                                   seller_used=lambda key: convos.seller_used(conn, key))
    else:
        row = await _find_row(page, conn, msg["conversation_id"])
        if row is None:
            convos.set_message(conn, msg["id"], "failed", error="chat not found in the Marketplace inbox")
            convos.update(conn, msg["conversation_id"], status="handoff", note="chat not found")
            return [engine.Notice(f"Couldn't find the chat: {msg['title']}",
                                  "Send it yourself from Messenger; the bot stopped this conversation.",
                                  f"/convo/{msg['conversation_id']}", "high")]
        convos.log_page(conn, "facebook", "inbox")
        res = await fb.send_in_chat(page, row, msg["text"])
    if res.status == "sent":
        engine.mark_sent(conn, msg, seller_name=res.seller_name, seller_key=res.seller_key)
        if msg["kind"] != "opener":
            convos.update(conn, msg["conversation_id"], inbox_snippet=f"You: {msg['text']}")
        return []
    if res.status in ("already_contacted", "gone"):
        engine.mark_unsendable(conn, msg, res.status)
        return []
    convos.set_message(conn, msg["id"], "failed", error=res.status)
    convos.update(conn, msg["conversation_id"], status="handoff", note=f"send {res.status}")
    return [engine.Notice(f"Check this message: {msg['title']}",
                          f"The bot couldn't confirm it sent ({res.status}). Look in Messenger before resending.",
                          f"/convo/{msg['conversation_id']}", "high")]


async def _find_row(page: Any, conn: Any, conv_id: int) -> fb.InboxRow | None:
    conv = convos.get(conn, conv_id)
    convos.log_page(conn, "facebook", "inbox")
    return next((r for r in await fb.read_inbox(page) if fb.matches(r, conv["title"], conv["seller_name"])), None)


async def _check_replies(page: Any, conn: Any, cfg: Mapping[str, Any]) -> list[engine.Notice]:
    """One inbox load; a chat counts as new when its preview changed and the last message is the seller's."""
    notices: list[engine.Notice] = []
    watched = convos.by_status(conn, *WATCH)
    if not watched:
        return notices
    convos.log_page(conn, "facebook", "inbox")
    rows = await fb.read_inbox(page)
    for conv in watched:
        row = next((r for r in rows if fb.matches(r, conv["title"], conv["seller_name"])), None)
        if row is None or row.snippet == (conv["inbox_snippet"] or ""):
            continue
        convos.update(conn, conv["id"], inbox_snippet=row.snippet)
        text = fb.seller_text(row)
        if text is None:
            continue
        if text == "":
            convos.update(conn, conv["id"], status="handoff", note="long reply: read it in Messenger")
            notices.append(engine.Notice(f"Seller wrote a long reply: {conv['title']}",
                                         "Read it in Messenger; the bot handed this one to you.",
                                         f"/convo/{conv['id']}", "high"))
            continue
        stored = [m for m in convos.messages(conn, conv["id"])]
        if [m["text"] for m in stored if m["direction"] == "in"][-1:] == [text]:
            continue
        history = [("me" if m["direction"] == "out" else "them", m["text"]) for m in stored
                   if m["status"] in ("sent", "received")] + [("them", text)]
        reply = await asyncio.to_thread(
            replies.classify, text, history=history, last_offer=conv["last_offer"],
            title=conv["title"], asking=conv["price"], cfg=cfg)
        notices += engine.apply_reply(conn, convos.get(conn, conv["id"]), [text], reply, cfg)
        conn.commit()
    return notices


async def tick(cfg: Mapping[str, Any], *, check_inbox: bool = True) -> dict[str, Any]:
    now = datetime.now()
    stats: dict[str, Any] = {"sent": 0, "drafted": 0}
    if not in_message_hours(now, cfg):
        return stats
    notices: list[engine.Notice] = []
    with db.session() as conn:
        budget = safety.msg_budget(safety.usage(conn, "facebook", now), cfg)
        notices += engine.draft_openers(conn, cfg, now, grade=photo_grader(conn, cfg))
        stats["drafted"] = engine.draft_followups(conn, cfg, now)
        conn.commit()
        day = _day_start_utc(now)
        openers_left = cfg["messaging"]["daily_cap"]["facebook"] - convos.sent_today(conn, day, openers=True)
        replies_left = cfg["messaging"]["daily_reply_cap"] - convos.sent_today(conn, day, openers=False)
        queue = [m for m in convos.outbox(conn)
                 if (m["kind"] == "opener" and openers_left > 0) or (m["kind"] != "opener" and replies_left > 0)]
        queue = queue[:max(0, budget - 1)]          # keep one page for the inbox check
        if budget < 2 or (not queue and not (check_inbox and convos.by_status(conn, *WATCH))):
            _push_all(notices, cfg)
            return stats
    try:
        async with browser("facebook") as ctx:
            page = await first_page(ctx)
            with db.session() as conn:
                for msg in queue[:MAX_SENDS_PER_PASS]:
                    notices += await _send_one(page, conn, msg, cfg)
                    conn.commit()
                    stats["sent"] += 1
                    await pause(*cfg["messaging"]["send_pause"])
                if check_inbox:
                    notices += await _check_replies(page, conn, cfg)
    except BotCheck as exc:
        with db.session() as conn:
            convos.log_page(conn, "facebook", "blocked", str(exc)[:200])
        stats["blocked"] = str(exc)
        notices.append(engine.Notice("Facebook pushed back (messaging)",
                                     f"{exc}. Messaging and scanning pause; the bot backs off.", "/", "high"))
    _push_all(notices, cfg)
    return stats


def is_hot(cfg: Mapping[str, Any], now: datetime | None = None) -> bool:
    """A seller is actively replying (or a reply you approved is waiting): check the inbox every few minutes."""
    from datetime import timedelta, timezone
    now = now or datetime.now()
    since = (now - timedelta(minutes=cfg["messaging"]["hot_window_minutes"])).astimezone(timezone.utc)
    with db.session() as conn:
        return bool(convos.hot(conn, since.isoformat(timespec="seconds")))


def next_check(now: datetime, cfg: Mapping[str, Any], hot: bool = False) -> datetime:
    from datetime import timedelta
    lo, hi = cfg["messaging"]["hot_check_minutes" if hot else "check_minutes"]
    return now + timedelta(minutes=random.uniform(lo, hi))
