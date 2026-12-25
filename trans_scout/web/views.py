"""View models for the phone app: turn database rows into what the templates show."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Mapping

from trans_scout import families as fam_mod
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
    fam = fam_mod.load().get(a.get("family"))
    fam_failures = [ff for k in (a.get("failures") or []) if fam and (ff := fam.failure(k))]
    if fam:
        failures = [ff.label for ff in fam_failures]
    trans_job = trans_type(f, a, fam_failures)
    engine_job = engine_type(a, fam_failures)
    sure = (set(a.get("failures_yes") or []) & set(a.get("failures") or []) if fam
            else {k for k in ("trans_failure", "afm_failure") if a.get(k) == "yes"})
    confirmed = a.get("verified") is True and bool(sure)
    if confirmed:
        why_not = None
    elif a.get("verified") is False:
        why_not = "; ".join((a.get("verify_notes") or ["didn't pass the second read"])[:2])
    elif not sure:
        why_not = "the seller only hints at a problem"
    else:
        why_not = "second read pending"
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
        "family": fam.key if fam else None, "family_label": fam.label if fam else None,
        "trans_job": trans_job, "engine_job": engine_job, "confirmed": confirmed, "why_not": why_not,
        "group": fam.label.split(" (")[0] if fam else GM_GROUP,
        "profit_at_target": (v["fast_sale"] - costs - v["target"]) if viable else None,
        "comps": v.get("comps_used", 0) if v else 0,
        "thin": bool(v) and v.get("comps_used", 0) < cfg["market_value"]["min_comps"],
    }


GM_GROUP = "GM full-size trucks & SUVs"
ENGINE_KEYS = {"lifters", "phasers", "ecoboost_chain", "timing_chain", "head_gasket", "oil_burn", "rocker",
               "oil_cooler", "engine", "vcm", "water_pump"}


def engine_type(a: dict[str, Any], fam_failures: list[Any]) -> str | None:
    for ff in fam_failures:
        if ff.key in ENGINE_KEYS:
            return ff.label.split(" (")[0]
    if a.get("afm_failure") in ("yes", "maybe"):
        return "GM AFM/DOD lifters"
    return None


def featured(c: dict[str, Any], min_profit: int) -> bool:
    """Top deals: confirmed, backed by real market data (not a thin-data estimate), and $min_profit+ at target."""
    return (c["confirmed"] and c["viable"] and not c["thin"] and (c["profit_at_target"] or 0) >= min_profit)


def grouped(cards: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Group cards by c[key] (a job type), biggest-profit groups first."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in cards:
        if c[key]:
            groups.setdefault(c[key], []).append(c)
    out = [{"label": k, "cards": sorted(v, key=sort_key), "viable": sum(c["viable"] for c in v),
            "best": max((c["profit_at_target"] or 0) for c in v)} for k, v in groups.items()]
    return sorted(out, key=lambda g: (-g["best"], -len(g["cards"]), g["label"]))


TRANS_KEYS = {"trans", "dsg", "cvt"}


def trans_type(f: dict[str, Any], a: dict[str, Any], fam_failures: list[Any]) -> str | None:
    """The transmission job on this lead ("6L80E", "4L60E / 4L65E transmission", ...), None if it isn't one."""
    for ff in fam_failures:
        if ff.key in TRANS_KEYS:
            return ff.label.replace(" transmission", "").replace("transmission (", "").rstrip(")")
    if a.get("trans_failure") in ("yes", "maybe") and f.get("trans") not in (None, "none"):
        t = f["trans"]
        if t == "either":
            return {4: "4L60E", 6: "6L80E"}.get(a.get("trans_speeds"), "4L60E or 6L80E")
        return t
    return None


def family_sections(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One section per family, in config order: its leads plus what the bot assumes for it."""
    out = []
    for fam in fam_mod.load().families:
        mine = sorted((c for c in cards if c["family"] == fam.key), key=sort_key)
        values = sorted({v for bands in fam.values.values() for _, _, v in bands})
        out.append({"key": fam.key, "label": fam.label, "cards": mine,
                    "viable": sum(c["viable"] for c in mine),
                    "years": f"{fam.years[0]}-{fam.years[1]}",
                    "failures": [{"label": f.label, "parts": f.parts} for f in fam.failures],
                    "sells": (values[0], values[-1]) if values else None})
    return out


def trans_sections(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every lead with a transmission job, grouped by transmission, best groups first."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for c in cards:
        if c["trans_job"]:
            groups.setdefault(c["trans_job"], []).append(c)
    out = [{"label": k, "cards": sorted(v, key=sort_key), "viable": sum(c["viable"] for c in v)}
           for k, v in groups.items()]
    return sorted(out, key=lambda g: (-g["viable"], -len(g["cards"]), g["label"]))


def sort_key(c: dict[str, Any]) -> tuple:
    """Things that need you first, then confirmed viable leads by profit at target, then the rest."""
    urgent = c["convo_tone"] == "todo" or c["convo_tone"] == "good"
    profit = c.get("profit_at_target")
    return (not urgent, not c["viable"], not c.get("confirmed", False),
            -(profit if profit is not None else -10**9))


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


def _pure(r: dict[str, Any]) -> bool:
    return r.get("sale_status") == "PURE_SALE"


def copart_sections(rows: list[dict[str, Any]], pure_only: bool = True) -> dict[str, Any]:
    """Copart page groups. Pure sale (no reserve) is what the user buys, so it leads every group; with pure_only
    the other sale types are hidden and only counted."""
    pure_first = lambda rs: sorted(rs, key=lambda r: not _pure(r))  # noqa: E731  (stable: keeps sale-date order)
    keep = (lambda r: _pure(r)) if pure_only else (lambda r: True)   # noqa: E731
    picks = [r for r in rows if r.get("watch")]
    mech = [r for r in rows if not r.get("watch") and r.get("signal")]
    rest = [r for r in rows if not r.get("watch") and not r.get("signal")]
    return {"picks": pure_first([r for r in picks if keep(r)]),
            "hidden_picks": sum(not keep(r) for r in picks),
            "mechanical": pure_first([r for r in mech if keep(r)]),
            "hidden_mech": sum(not keep(r) for r in mech),
            "rest": [r for r in rest if keep(r)],
            "pure_total": sum(_pure(r) for r in rows), "total": len(rows)}


def copart_card(r: dict[str, Any], now_ms: float) -> dict[str, Any]:
    """Display fields for one lot: sale type and condition badges, a countdown, a bigger photo."""
    cond = (r.get("condition") or "").upper()
    cond_badge = ("good", "Runs & drives") if "RUNS AND DRIVES" in cond else \
                 ("warn", "Starts, not confirmed driving") if "START" in cond else \
                 ("fail", cond.title() or "Condition unknown")
    status = r.get("sale_status") or ""
    sale_badge = ("good", "Pure sale") if status == "PURE_SALE" else \
                 ("info", "Reserve met") if status == "MINIMUM_BID" and r.get("reserve_met") else \
                 ("warn", status.replace("_", " ").title() or "Sale type unknown")
    left = None
    if r.get("auction_ms"):
        mins = int((r["auction_ms"] - now_ms) / 60000)
        left = "sold or closing" if mins <= 0 else f"in {mins // 1440}d {mins % 1440 // 60}h" if mins >= 1440 \
            else f"in {mins // 60}h {mins % 60}m"
    image = r.get("image") or ""
    yard = r.get("yard") or ""
    if " - " in yard:                                   # "UT - OGDEN" -> "Ogden, UT"
        state, city = yard.split(" - ", 1)
        yard = f"{city.title()}, {state.upper()}"
    words = [f"{w.title()}" if w.isalpha() and len(w) > 3 else w for w in (r.get("model") or "").split()]
    name = " ".join(str(x) for x in (r.get("year"), (r.get("make") or "").title(), " ".join(words), r.get("trim") or "")
                    if x).strip()
    return {**r, "yard_name": yard, "name": name, "cond_badge": cond_badge, "sale_badge": sale_badge, "left": left,
            "photo": image.replace("_thb.", "_ful.") if image.endswith("_thb.jpg") else image}


# ---------------- Haulers tab (car haulers big enough for a Suburban) ----------------
def hauler_card(row: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
    """A trailer listing for the Haulers tab: size and rating read from the ad, fit for a Suburban, price."""
    from trans_scout import hauler
    urls = photos.real(json.loads(row["photos"] or "[]"))
    text = f"{row['title']}\n{row['description'] or ''}"
    verdict, why = hauler.fit(text, cfg)
    good = cfg["hauler"]["good_price"]
    return {
        "id": row["id"], "title": nice_title(row["title"]), "price": row["price"],
        "url": row["url"] if str(row["url"]).startswith(("https://", "http://")) else "#",
        "location": row["location"], "miles": round(row["road_miles"]) if row["road_miles"] is not None else None,
        "photo": f"/photo/{row['id']}/0" if urls else None,
        "deck": hauler.deck_ft(text), "gvwr": hauler.gvwr(text), "verdict": verdict, "why": why,
        "features": [(label, tone) for _, label, tone in hauler.features(text)],
        "good_price": (row["price"] or 0) <= good, "over": max(0, (row["price"] or 0) - good),
        "read": bool(row["description"]), "summary": (row["description"] or "")[:220],
        "first_seen": row["first_seen"],
    }


def hauler_sections(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by = lambda v: sorted((c for c in cards if c["verdict"] == v), key=lambda c: c["price"] or 0)  # noqa: E731
    return [s for s in ({"key": "fits", "label": "Fits a Suburban", "cards": by("fits")},
                        {"key": "check", "label": "Check the size and rating", "cards": by("check")},
                        {"key": "small", "label": "Too small for a Suburban", "cards": by("small")}) if s["cards"]]


# ---------------- Vans tab (Sprinter project vans) ----------------
_COND_TONE = {"no_engine": "warn", "engine_bad": "fail", "trans_bad": "fail", "runs": "good", "no_title": "fail"}


def van_card(row: Any, target: int) -> dict[str, Any]:
    """A Sprinter listing for the Vans tab: price against the ~$1,000 goal and what the ad says about it."""
    from trans_scout import sprinter
    urls = photos.real(json.loads(row["photos"] or "[]"))
    text = f"{row['title']}\n{row['description'] or ''}"
    return {
        "id": row["id"], "title": nice_title(row["title"]), "price": row["price"],
        "url": row["url"] if str(row["url"]).startswith(("https://", "http://")) else "#",
        "location": row["location"], "mileage": row["mileage"],
        "miles": round(row["road_miles"]) if row["road_miles"] is not None else None,
        "photo": f"/photo/{row['id']}/0" if urls else None,
        "conditions": [(label, _COND_TONE[k]) for k, label in sprinter.conditions(text)],
        "read": bool(row["description"]), "summary": (row["description"] or "")[:220],
        "over": max(0, (row["price"] or 0) - target), "first_seen": row["first_seen"],
    }


def van_sections(cards: list[dict[str, Any]], target: int) -> list[dict[str, Any]]:
    at = sorted((c for c in cards if (c["price"] or 0) <= target), key=lambda c: c["price"] or 0)
    over = sorted((c for c in cards if (c["price"] or 0) > target), key=lambda c: c["price"] or 0)
    return [s for s in ({"label": f"At or under ${target:,}", "cards": at},
                        {"label": f"Over ${target:,}, offer around ${target:,}", "cards": over}) if s["cards"]]
