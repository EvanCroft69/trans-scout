"""View models for the phone app: turn database rows into what the templates show."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from trans_scout import photos
from trans_scout.config import settings

CONVO_LABEL = {
    "drafted": ("Offer ready to approve", "todo"), "offered": ("Offer sent", "info"),
    "negotiating": ("Negotiating", "info"), "needs_user": ("Needs you", "todo"), "handoff": ("Needs you", "todo"),
    "agreed": ("Price agreed", "good"), "closed_high": ("Seller too high", "muted"), "closed": ("Closed", "muted"),
    "cold": ("No reply", "muted"), "skipped": ("Skipped", "muted"),
}
GATED = ("GMT800", "GMT900", "K2XX", "T1XX")
_KEEP_CASE = {"lt", "ls", "ltz", "slt", "sle", "sl", "ss", "z71", "hd", "lml", "4x4", "4wd", "2wd", "awd", "ext",
              "esv", "xl", "at4", "rst", "wt"}


def nice_title(title: str) -> str:
    """'2018 Chevrolet silverado 1500 Long Bed — $8,000 firm' -> '2018 Chevrolet Silverado 1500 Long Bed'."""
    t = re.split(r"\s+[—–|]\s+|\s+-\s+\$", title or "")[0].strip()
    out = []
    for w in t.split():
        low = w.lower()
        if low in _KEEP_CASE:
            out.append(low.upper())
        elif w.islower() and w.isalpha():
            out.append(w.capitalize())
        else:
            out.append(w)
    return " ".join(out) or (title or "")


def local_time(iso: str | None) -> str:
    if not iso:
        return "—"
    t = datetime.fromisoformat(iso).astimezone()
    today = datetime.now().astimezone().date()
    clock = t.strftime("%-I:%M %p")
    return clock if t.date() == today else t.strftime("%b %-d, ") + clock


def card(row: Any, convo: Any | None = None) -> dict[str, Any]:
    """Flatten a listing row + JSON columns (+ its conversation, if any) into what the templates need."""
    cfg = settings()
    a = json.loads(row["analysis"] or "{}")
    v = json.loads(row["valuation"] or "{}") if row["valuation"] else {}
    f = json.loads(row["fitment"] or "{}") if row["fitment"] else {}
    urls = photos.real(json.loads(row["photos"] or "[]"))
    price = row["price"]
    costs = (v.get("repair", 0) + v.get("transport", 0) + v.get("selling", 0)) if v else 0
    profit_at_ask = (v["fast_sale"] - costs - price) if v.get("fast_sale") and price is not None else None
    failures = [x for x, k in (("Transmission", "trans_failure"), ("AFM", "afm_failure")) if a.get(k) in ("yes", "maybe")]
    keys = row.keys()
    viable = bool(v) and v.get("walk_away", 0) > 0 and v.get("target", 0) > 0
    label, tone = CONVO_LABEL.get(convo["status"], (convo["status"], "info")) if convo else (None, None)
    return {
        "id": row["id"], "source": row["source"],
        "url": row["url"] if str(row["url"]).startswith(("https://", "http://")) else "#",
        "title": nice_title(row["title"]), "raw_title": row["title"], "price": price,
        "mileage": row["mileage"], "location": row["location"],
        "miles": round(row["road_miles"]) if row["road_miles"] is not None else None,
        "photo": f"/photo/{row['id']}/0" if urls else None,
        "photos": [f"/photo/{row['id']}/{n}" for n in range(min(len(urls), photos.KEEP))] + urls[photos.KEEP:8],
        "summary": a.get("summary", ""), "symptoms": a.get("symptoms", []), "failures": failures,
        "maybe": any(a.get(k) == "maybe" for k in ("trans_failure", "afm_failure")),
        "confidence": a.get("confidence"), "grade": a.get("grade"), "title_status": a.get("title_status"),
        "salvage": a.get("title_status") == "salvage", "rebuilt": a.get("title_status") == "rebuilt",
        "other_damage": a.get("other_damage"), "visible_damage": a.get("visible_damage", []),
        "photos_graded": a.get("photos_graded", 0),
        "trans": f.get("trans"), "platform": f.get("platform"), "verify": f.get("verify"),
        "v": v, "viable": viable, "profit_at_ask": profit_at_ask,
        "min_profit": v.get("min_profit"),
        "stage": row["stage"] if "stage" in keys else None,
        "notes": row["notes"] if "notes" in keys else "",
        "first_seen": row["first_seen"], "description": row["description"] or "",
        "price_history": json.loads(row["price_history"] or "[]"),
        "seller_type": row["seller_type"],
        "over_budget": bool(v) and v.get("opening", 0) > cfg["capital"]["max_spend_per_vehicle"],
        "gen_off": bool(f) and f.get("platform") in GATED and f.get("platform") not in cfg["capital"]["generations"],
        "convo_id": convo["id"] if convo else None, "convo_label": label, "convo_tone": tone,
    }


def sort_key(c: dict[str, Any]) -> tuple:
    """Things that need you first, then viable leads by profit at asking price, non-viable last."""
    urgent = c["convo_tone"] == "todo" or c["convo_tone"] == "good"
    return (not urgent, not c["viable"], -(c["profit_at_ask"] if c["profit_at_ask"] is not None else -10**9))


def bot_status(conn: Any, hot: bool) -> dict[str, Any]:
    last = conn.execute("SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()
    day = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    today = conn.execute("SELECT count(*) FROM scan_runs WHERE started_at >= ?",
                         (day.astimezone(timezone.utc).isoformat(timespec="seconds"),)).fetchone()[0]
    if last is None:
        return {"text": "Waiting for the first scan", "tone": "muted"}
    if last["status"] == "running":
        text, tone = f"Scanning Facebook now (started {local_time(last['started_at'])})", "info"
    elif last["status"] == "blocked":
        text, tone = "Facebook pushed back: paused", "bad"
    else:
        text, tone = f"Last scan {local_time(last['finished_at'] or last['started_at'])} · {today} today", "muted"
    if hot:
        text, tone = "Live chat: replying within minutes · " + text, "good"
    return {"text": text, "tone": tone}


def badges(conn: Any) -> dict[str, int]:
    one = lambda q: conn.execute(q).fetchone()[0]  # noqa: E731
    return {
        "offers": one("SELECT count(*) FROM messages WHERE direction='out' AND status='draft'")
        + one("SELECT count(*) FROM conversations WHERE status IN ('needs_user','handoff','agreed')"),
    }
