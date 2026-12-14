"""Repository for conversations, the message outbox and messaging page loads. Callers never write SQL."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from trans_scout.storage.db import now

CONV_FIELDS = {"seller_name", "seller_key", "thread_url", "inbox_snippet", "status", "ladder", "last_offer",
               "counters_used", "asking_at_last_msg", "seller_price", "agreed_price", "followups_sent",
               "stands_sent", "drop_sent", "last_out_at", "last_in_at", "note"}
OPEN = ("drafted", "offered", "negotiating", "needs_user", "closed_high")


def create(conn: sqlite3.Connection, listing_id: int, source: str, ladder: dict, last_offer: int,
           asking: int | None) -> int:
    ts = now()
    cur = conn.execute(
        "INSERT INTO conversations (listing_id, source, status, ladder, last_offer, asking_at_last_msg, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (listing_id, source, "drafted", json.dumps(ladder), last_offer, asking, ts, ts))
    return int(cur.lastrowid)


def update(conn: sqlite3.Connection, conv_id: int, **f: Any) -> None:
    bad = set(f) - CONV_FIELDS
    if bad:
        raise ValueError(f"unknown fields {bad}")
    if "ladder" in f and not isinstance(f["ladder"], str):
        f["ladder"] = json.dumps(f["ladder"])
    sets = ", ".join(f"{k}=?" for k in f)
    conn.execute(f"UPDATE conversations SET {sets}, updated_at=? WHERE id=?", [*f.values(), now(), conv_id])


def get(conn: sqlite3.Connection, conv_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT c.*, l.title, l.price, l.url, l.valuation, l.analysis, l.active "
                        "FROM conversations c JOIN listings l ON l.id=c.listing_id WHERE c.id=?",
                        (conv_id,)).fetchone()


def for_listing(conn: sqlite3.Connection, listing_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM conversations WHERE listing_id=?", (listing_id,)).fetchone()


def seller_used(conn: sqlite3.Connection, seller_key: str) -> bool:
    return conn.execute("SELECT 1 FROM conversations WHERE seller_key=? AND status != 'drafted'",
                        (seller_key,)).fetchone() is not None


def by_status(conn: sqlite3.Connection, *statuses: str) -> list[sqlite3.Row]:
    q = ("SELECT c.*, l.title, l.price, l.url, l.valuation, l.analysis, l.active FROM conversations c "
         f"JOIN listings l ON l.id=c.listing_id WHERE c.status IN ({','.join('?' * len(statuses))}) "
         "ORDER BY c.updated_at DESC")
    return conn.execute(q, statuses).fetchall()


def hot(conn: sqlite3.Connection, since_utc: str) -> list[sqlite3.Row]:
    """Conversations a seller replied in since `since_utc`, or with an approved reply waiting to go out."""
    return conn.execute(
        "SELECT DISTINCT c.id FROM conversations c LEFT JOIN messages m ON m.conversation_id=c.id "
        "AND m.direction='out' AND m.status='approved' AND m.kind != 'opener' "
        "WHERE c.status IN ('offered','negotiating','needs_user','agreed') "
        "AND (c.last_in_at >= ? OR m.id IS NOT NULL)", (since_utc,)).fetchall()


def add_message(conn: sqlite3.Connection, conv_id: int, direction: str, kind: str, text: str, *,
                status: str, price: int | None = None, variant: int | None = None, intent: str | None = None) -> int:
    ts = now()
    cur = conn.execute(
        "INSERT INTO messages (conversation_id, direction, kind, text, price, variant, status, intent, created_at, "
        "approved_at, sent_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (conv_id, direction, kind, text, price, variant, status, intent, ts,
         ts if status == "approved" else None, ts if status in ("sent", "received") else None))
    return int(cur.lastrowid)


def messages(conn: sqlite3.Connection, conv_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (conv_id,)).fetchall()


def get_message(conn: sqlite3.Connection, msg_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM messages WHERE id=?", (msg_id,)).fetchone()


def set_message(conn: sqlite3.Connection, msg_id: int, status: str, *, text: str | None = None,
                error: str | None = None) -> None:
    ts = now()
    conn.execute(
        "UPDATE messages SET status=?, text=COALESCE(?, text), error=?, "
        "approved_at=CASE WHEN ?='approved' THEN ? ELSE approved_at END, "
        "sent_at=CASE WHEN ?='sent' THEN ? ELSE sent_at END WHERE id=?",
        (status, text, error, status, ts, status, ts, msg_id))


def outbox(conn: sqlite3.Connection, status: str = "approved") -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT m.*, c.listing_id, c.thread_url, c.seller_key, c.status AS conv_status, l.url, l.title "
        "FROM messages m JOIN conversations c ON c.id=m.conversation_id JOIN listings l ON l.id=c.listing_id "
        "WHERE m.direction='out' AND m.status=? ORDER BY m.kind != 'opener', m.id", (status,)).fetchall()


def pending_drafts(conn: sqlite3.Connection, conv_id: int) -> int:
    return conn.execute("SELECT count(*) FROM messages WHERE conversation_id=? AND direction='out' "
                        "AND status IN ('draft','approved')", (conv_id,)).fetchone()[0]


def sent_today(conn: sqlite3.Connection, day_start_utc: str, *, openers: bool) -> int:
    q = ("SELECT count(*) FROM messages WHERE direction='out' AND status='sent' AND sent_at >= ? AND "
         + ("kind='opener'" if openers else "kind!='opener'"))
    return conn.execute(q, (day_start_utc,)).fetchone()[0]


def log_page(conn: sqlite3.Connection, site: str, kind: str, note: str | None = None) -> None:
    conn.execute("INSERT INTO msg_page_log (site, kind, at, note) VALUES (?,?,?,?)", (site, kind, now(), note))
