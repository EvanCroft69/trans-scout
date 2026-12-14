"""Phone-first web app (installable PWA). Private: served on localhost + the Tailscale IP only."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware
from urllib.parse import quote, urlparse

from trans_scout.config import settings
from trans_scout.negotiation import engine
from trans_scout.negotiation.state import profit_at
from trans_scout.storage import convos, db

HERE = Path(__file__).parent
app = FastAPI(title="Trans Scout", docs_url=None, redoc_url=None)
# Only localhost and the Tailscale name may reach the app (blocks DNS-rebinding tricks).
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "*.ts.net", "testserver"])


@app.middleware("http")
async def same_origin_posts(request: Request, call_next):
    """Reject form posts that come from another site (CSRF)."""
    if request.method == "POST":
        origin = request.headers.get("origin") or request.headers.get("referer")
        if origin and urlparse(origin).netloc != request.headers.get("host"):
            return HTMLResponse("cross-site request blocked", status_code=403)
    return await call_next(request)


app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")

ACTIVE = ("lead", "offered", "negotiating")
OWNED = ("bought", "repairing", "listed")


def money(v: Any) -> str:
    return "—" if v is None else f"${int(v):,}"


templates.env.filters["money"] = money


def card(row: Any) -> dict[str, Any]:
    """Flatten a listing row + JSON columns into what the templates need."""
    a = json.loads(row["analysis"] or "{}")
    v = json.loads(row["valuation"] or "{}") if row["valuation"] else {}
    f = json.loads(row["fitment"] or "{}") if row["fitment"] else {}
    photos = json.loads(row["photos"] or "[]")
    price = row["price"]
    costs = (v.get("repair", 0) + v.get("transport", 0) + v.get("selling", 0)) if v else 0
    profit_at_ask = (v["fast_sale"] - costs - price) if v and price is not None else None
    failures = [x for x, k in (("Trans", "trans_failure"), ("AFM", "afm_failure")) if a.get(k) in ("yes", "maybe")]
    keys = row.keys()
    return {
        "id": row["id"], "source": row["source"],
        "url": row["url"] if str(row["url"]).startswith(("https://", "http://")) else "#", "title": row["title"], "price": price,
        "mileage": row["mileage"], "location": row["location"],
        "miles": round(row["road_miles"]) if row["road_miles"] is not None else None,
        "photo": photos[0] if photos else None, "photos": photos,
        "summary": a.get("summary", ""), "symptoms": a.get("symptoms", []), "failures": failures,
        "maybe": any(a.get(k) == "maybe" for k in ("trans_failure", "afm_failure")),
        "confidence": a.get("confidence"), "grade": a.get("grade"), "title_status": a.get("title_status"),
        "salvage": a.get("title_status") == "salvage", "other_damage": a.get("other_damage"),
        "trans": f.get("trans"), "platform": f.get("platform"), "verify": f.get("verify"),
        "v": v, "profit_at_ask": profit_at_ask,
        "stage": row["stage"] if "stage" in keys else None,
        "notes": row["notes"] if "notes" in keys else "",
        "first_seen": row["first_seen"], "description": row["description"] or "",
        "price_history": json.loads(row["price_history"] or "[]"),
        "seller_type": row["seller_type"],
        "over_budget": bool(v) and v.get("opening", 0) > settings()["capital"]["max_spend_per_vehicle"],
        "gen_off": bool(f) and f.get("platform") not in settings()["capital"]["generations"]
                   and f.get("platform") in ("GMT800", "GMT900", "K2XX", "T1XX"),
    }


def _sort_key(c: dict[str, Any]) -> float:
    return -(c["profit_at_ask"] if c["profit_at_ask"] is not None else -10**9)


@app.get("/", response_class=HTMLResponse)
def feed(request: Request, source: str | None = None, failure: str | None = None, show: str = "active"):
    stages = {"active": ACTIVE, "passed": ("passed", "lost", "cold")}.get(show, ACTIVE)
    if source not in (None, "", "ksl", "facebook", "copart"):
        raise HTTPException(400, "bad source")
    with db.session() as conn:
        rows = db.leads(conn, stages=stages, source=source or None)
    cards = [card(r) for r in rows]
    if failure in ("Trans", "AFM"):
        cards = [c for c in cards if failure in c["failures"]]
    cards.sort(key=_sort_key)
    return templates.TemplateResponse(request, "feed.html", {
        "cards": cards, "source": source or "", "failure": failure or "", "show": show, "tab": "leads"})


@app.get("/listing/{listing_id}", response_class=HTMLResponse)
def detail(request: Request, listing_id: int):
    with db.session() as conn:
        row = db.get_listing(conn, listing_id)
    if row is None:
        raise HTTPException(404)
    history = json.loads(row["stage_history"] or "[]") if row["stage_history"] else []
    deal = {k: row[k] for k in ("buy_price", "repair_actual", "other_costs", "list_price", "sale_price")}
    return templates.TemplateResponse(request, "detail.html", {
        "c": card(row), "history": history, "deal": deal, "stages": db.STAGES, "tab": "leads"})


def _opt_int(value: str | None) -> int | None:
    if value is None or value.strip() == "":
        return None
    try:
        n = int(value.replace("$", "").replace(",", "").strip())
    except ValueError:
        raise HTTPException(400, "numbers only")
    if not 0 <= n <= 500_000:
        raise HTTPException(400, "number out of range")
    return n


@app.post("/listing/{listing_id}/stage")
def set_stage(listing_id: int, stage: str = Form(...), notes: str = Form(""),
              buy_price: str = Form(""), repair_actual: str = Form(""), other_costs: str = Form(""),
              list_price: str = Form(""), sale_price: str = Form("")):
    if stage not in db.STAGES:
        raise HTTPException(400, "bad stage")
    fields: dict[str, Any] = {"notes": notes[:2000]}
    for name, raw in (("buy_price", buy_price), ("repair_actual", repair_actual), ("other_costs", other_costs),
                      ("list_price", list_price), ("sale_price", sale_price)):
        val = _opt_int(raw)
        if val is not None:
            fields[name] = val
    with db.session() as conn:
        if db.get_listing(conn, listing_id) is None:
            raise HTTPException(404)
        db.set_stage(conn, listing_id, stage, **fields)
    return RedirectResponse(f"/listing/{listing_id}", status_code=303)


@app.get("/deals", response_class=HTMLResponse)
def deals(request: Request):
    with db.session() as conn:
        rows = db.leads(conn, stages=OWNED + ("sold",))
    cards = [card(r) | {"buy_price": r["buy_price"], "sale_price": r["sale_price"]} for r in rows]
    return templates.TemplateResponse(request, "deals.html", {"cards": cards, "tab": "deals"})


@app.get("/goals", response_class=HTMLResponse)
def goals(request: Request):
    cfg = settings()
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    with db.session() as conn:
        stats = db.goal_stats(conn, month)
    goal = cfg["goals"]["monthly_profit"]
    return templates.TemplateResponse(request, "goals.html", {
        "s": stats, "goal": goal, "pct": min(100, round(100 * stats["profit"] / goal)) if goal else 0,
        "tab": "goals", "month": month})


@app.get("/market", response_class=HTMLResponse)
def market_view(request: Request):
    with db.session() as conn:
        scans = db.recent_scans(conn, 30)
    latest = json.loads(scans[0]["market"]) if scans else None
    history = [{"at": r["finished_at"], "site": r["site"], **json.loads(r["market"])["totals"],
                "opened": json.loads(r["run_stats"]).get("analyzed", 0)} for r in scans]
    return templates.TemplateResponse(request, "market.html", {
        "m": latest, "history": history, "tab": "market"})


def _conv_view(row: Any) -> dict[str, Any]:
    v = json.loads(row["valuation"] or "{}") if row["valuation"] else {}
    lad = json.loads(row["ladder"])
    sp = row["seller_price"]
    return {"id": row["id"], "listing_id": row["listing_id"], "title": row["title"], "status": row["status"],
            "asking": row["price"], "last_offer": row["last_offer"], "seller_price": sp,
            "agreed": row["agreed_price"], "cap": lad["cap"], "walk_away": lad["walk_away"], "steps": lad["steps"],
            "profit_seller": profit_at(v, sp) if v.get("fast_sale") and sp else None,
            "profit_agreed": profit_at(v, row["agreed_price"]) if v.get("fast_sale") and row["agreed_price"] else None,
            "note": row["note"], "seller": row["seller_name"], "url": row["url"]}


@app.get("/inbox", response_class=HTMLResponse)
def inbox(request: Request):
    with db.session() as conn:
        drafts = [dict(m) for m in convos.outbox(conn, "draft")]
        queued = [dict(m) for m in convos.outbox(conn, "approved")]
        groups = {k: [_conv_view(r) for r in convos.by_status(conn, *st)] for k, st in (
            ("decide", ("needs_user", "handoff")), ("agreed", ("agreed",)),
            ("live", ("offered", "negotiating", "closed_high")))}
    return templates.TemplateResponse(request, "inbox.html", {
        "drafts": drafts, "queued": queued, "g": groups, "tab": "offers",
        "approve_mode": settings()["messaging"]["approve_mode"]})


@app.get("/convo/{conv_id}", response_class=HTMLResponse)
def convo_page(request: Request, conv_id: int, error: str = ""):
    with db.session() as conn:
        row = convos.get(conn, conv_id)
        if row is None:
            raise HTTPException(404)
        msgs = [dict(m) for m in convos.messages(conn, conv_id)]
    return templates.TemplateResponse(request, "convo.html", {
        "c": _conv_view(row), "msgs": msgs, "tab": "offers", "error": error[:200]})


@app.post("/msg/{msg_id}/approve")
def msg_approve(msg_id: int, text: str = Form("")):
    with db.session() as conn:
        try:
            engine.approve(conn, msg_id, text[:600] or None)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    return RedirectResponse("/inbox", status_code=303)


@app.post("/msg/{msg_id}/skip")
def msg_skip(msg_id: int):
    with db.session() as conn:
        try:
            engine.skip(conn, msg_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    return RedirectResponse("/inbox", status_code=303)


@app.post("/convo/{conv_id}/decide")
def convo_decide(conv_id: int, choice: str = Form(...), price: str = Form("")):
    if choice not in ("accept", "counter", "pass", "takeover"):
        raise HTTPException(400, "bad choice")
    with db.session() as conn:
        try:
            engine.user_decision(conn, conv_id, choice, _opt_int(price))
        except ValueError as exc:
            conn.rollback()
            return RedirectResponse(f"/convo/{conv_id}?error={quote(str(exc)[:150])}", status_code=303)
    return RedirectResponse(f"/convo/{conv_id}", status_code=303)


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(HERE / "static" / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(HERE / "static" / "sw.js", media_type="application/javascript")
