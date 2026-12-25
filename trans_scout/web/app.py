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
from trans_scout import photos
from trans_scout.storage import convos, db
from trans_scout.web import views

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
templates.env.filters["nice"] = views.nice_title
templates.env.filters["when"] = views.local_time


def page(request: Request, name: str, ctx: dict[str, Any]):
    """Render a page with the header status line and tab badges every page shows."""
    from trans_scout.negotiation.runner import is_hot
    with db.session() as conn:
        extra = {"status": views.bot_status(conn, is_hot(settings())), "badges": views.badges(conn)}
    return templates.TemplateResponse(request, name, extra | ctx)


def _convos_by_listing(conn: Any) -> dict[int, Any]:
    return {r["listing_id"]: r for r in conn.execute("SELECT * FROM conversations")}


JOBS = ("all", "trans", "engine", "unconfirmed")


@app.get("/", response_class=HTMLResponse)
def feed(request: Request, job: str = "all", group: str = "", show: str = "active"):
    """All makes in one place: Top deals, then transmission and engine jobs; vague or unverified leads apart."""
    if job not in JOBS:
        raise HTTPException(400, "bad section")
    stages = {"active": ACTIVE, "passed": ("passed", "lost", "cold")}.get(show, ACTIVE)
    with db.session() as conn:
        rows = db.leads(conn, stages=stages)
        conv = _convos_by_listing(conn)
    every = [views.card(r, conv.get(r["id"])) for r in rows]
    groups = sorted({c["group"] for c in every})
    cards = [c for c in every if not group or c["group"] == group]
    confirmed = [c for c in cards if c["confirmed"] or c["convo_tone"] in ("todo", "good")]
    unconfirmed = [c for c in cards if c not in confirmed]
    floor = settings()["app"]["featured_min_profit"]
    top = sorted((c for c in confirmed if views.featured(c, floor)), key=views.sort_key)
    counts = {"all": len(confirmed), "trans": sum(bool(c["trans_job"]) for c in confirmed),
              "engine": sum(bool(c["engine_job"]) for c in confirmed), "unconfirmed": len(unconfirmed)}
    ctx = {"job": job, "group": group, "groups": groups, "show": show, "counts": counts, "floor": floor,
           "tab": "leads", "top": [], "sections": []}
    if job == "unconfirmed":
        ctx["sections"] = [{"label": "Unconfirmed", "cards": sorted(unconfirmed, key=views.sort_key)}]
    elif job == "trans":
        ctx["sections"] = views.grouped(confirmed, "trans_job")
    elif job == "engine":
        ctx["sections"] = views.grouped(confirmed, "engine_job")
    else:
        top_ids = {c["id"] for c in top}
        rest = [c for c in confirmed if c["id"] not in top_ids]
        ctx["top"] = top
        ctx["sections"] = [s for s in (
            {"label": "Transmission jobs", "cards": sorted((c for c in rest if c["trans_job"]), key=views.sort_key)},
            {"label": "Engine jobs", "cards": sorted((c for c in rest if c["engine_job"] and not c["trans_job"]),
                                                     key=views.sort_key)},
            {"label": "Other jobs", "cards": sorted((c for c in rest if not c["trans_job"] and not c["engine_job"]),
                                                    key=views.sort_key)}) if s["cards"]]
    return page(request, "feed.html", ctx)


@app.get("/other")
def other_redirect():
    return RedirectResponse("/", status_code=307)


@app.get("/transmissions")
def trans_redirect():
    return RedirectResponse("/?job=trans", status_code=307)


@app.get("/listing/{listing_id}", response_class=HTMLResponse)
def detail(request: Request, listing_id: int):
    with db.session() as conn:
        row = db.get_listing(conn, listing_id)
        conv = convos.for_listing(conn, listing_id) if row is not None else None
    if row is None:
        raise HTTPException(404)
    history = json.loads(row["stage_history"] or "[]") if row["stage_history"] else []
    deal = {k: row[k] for k in ("buy_price", "repair_actual", "other_costs", "list_price", "sale_price")}
    return page(request, "detail.html", {
        "c": views.card(row, conv), "history": history, "deal": deal, "stages": db.STAGES, "tab": "leads"})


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
    cards = [views.card(r) | {"buy_price": r["buy_price"], "sale_price": r["sale_price"]} for r in rows]
    return page(request, "deals.html", {"cards": cards, "tab": "deals"})


@app.get("/goals", response_class=HTMLResponse)
def goals(request: Request):
    cfg = settings()
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    with db.session() as conn:
        stats = db.goal_stats(conn, month)
    goal = cfg["goals"]["monthly_profit"]
    return page(request, "goals.html", {
        "s": stats, "goal": goal, "pct": min(100, round(100 * stats["profit"] / goal)) if goal else 0,
        "tab": "goals", "month": month})


@app.get("/copart", response_class=HTMLResponse)
def copart_view(request: Request, show: str = "pure"):
    """Pure sale lots first (what the user buys), then mechanical lots that don't qualify yet, then the rest.
    View only: open a lot on Copart and decide yourself."""
    from trans_scout.copart_scan import lot_row
    if show not in ("pure", "all"):
        raise HTTPException(400, "bad filter")
    with db.session() as conn:
        rows = [lot_row(r) for r in db.copart_lots(conn, "scope")]
        last = conn.execute("SELECT finished_at, stats FROM scan_runs WHERE site='copart' AND status='ok' "
                            "ORDER BY id DESC LIMIT 1").fetchone()
    now_ms = datetime.now().timestamp() * 1000
    for r in rows:
        r["name"] = views.nice_title(f"{r['year']} {r['make']} {r['model']} {r['trim']}")
        r["sale"] = (datetime.fromtimestamp(r["auction_ms"] / 1000).astimezone().strftime("%a %b %-d, %-I:%M %p")
                     if r.get("auction_ms") else "date not set")
    rows = [views.copart_card(r, now_ms) for r in rows]
    stats = json.loads(last["stats"] or "{}") if last else {}
    return page(request, "copart.html", {
        "tab": "copart", "show": show, **views.copart_sections(rows, pure_only=show == "pure"),
        "last": last["finished_at"] if last else None, "lots": stats.get("lots")})


@app.get("/vans", response_class=HTMLResponse)
def vans_view(request: Request):
    """Sprinter vans (Mercedes, Dodge, Freightliner) as ~$1,000 project vans, engine or not. Find only: no offers."""
    from trans_scout import sprinter
    s = settings()["sprinter"]
    with db.session() as conn:
        rows = [r for r in db.sprinter_rows(conn, s["max_ask"]) if sprinter.is_sprinter(r["title"], r["year"]) and not sprinter.is_junk(r["description"])
                and (r["road_miles"] is None or r["road_miles"] <= settings()["deal_filter"]["max_road_miles"])]
    cards = [views.van_card(r, s["target_buy"]) for r in rows]
    return page(request, "vans.html", {"tab": "vans", "sections": views.van_sections(cards, s["target_buy"]),
                                       "total": len(cards), "target": s["target_buy"], "max_ask": s["max_ask"]})


@app.get("/haulers", response_class=HTMLResponse)
def haulers_view(request: Request):
    """Car haulers big enough to bring home a Suburban, at a good used price. Find only: no offers."""
    from trans_scout import hauler
    cfg = settings()
    h = cfg["hauler"]
    with db.session() as conn:
        rows = [r for r in db.hauler_rows(conn, h["max_ask"]) if hauler.is_hauler(r["title"])
                and r["price"] >= h["min_price"]
                and not hauler.is_junk(r["description"])
                and (r["road_miles"] is None or r["road_miles"] <= h["max_road_miles"])]
    cards = [views.hauler_card(r, cfg) for r in rows]
    return page(request, "haulers.html", {"tab": "haulers", "sections": views.hauler_sections(cards),
                                          "total": len(cards), "h": h})


@app.get("/market", response_class=HTMLResponse)
def market_view(request: Request):
    with db.session() as conn:
        scans = db.recent_scans(conn, 30)
    latest = json.loads(scans[0]["market"]) if scans else None
    history = [{"at": r["finished_at"], "site": r["site"], **json.loads(r["market"])["totals"],
                "opened": json.loads(r["run_stats"]).get("analyzed", 0)} for r in scans]
    return page(request, "market.html", {
        "m": latest, "history": history, "tab": "market"})


def _conv_view(row: Any) -> dict[str, Any]:
    v = json.loads(row["valuation"] or "{}") if row["valuation"] else {}
    lad = json.loads(row["ladder"])
    sp = row["seller_price"]
    label, tone = views.CONVO_LABEL.get(row["status"], (row["status"], "info"))
    return {"id": row["id"], "listing_id": row["listing_id"], "title": views.nice_title(row["title"]),
            "status": row["status"], "label": label, "tone": tone,
            "photo": f"/photo/{row['listing_id']}/0", "last_in": row["last_in_at"], "last_out": row["last_out_at"],
            "fast_sale": v.get("fast_sale"), "min_profit": v.get("min_profit"), "target": v.get("target"),
            "asking": row["price"], "last_offer": row["last_offer"], "seller_price": sp,
            "agreed": row["agreed_price"], "cap": lad["cap"], "walk_away": lad["walk_away"], "steps": lad["steps"],
            "profit_seller": profit_at(v, sp) if v.get("fast_sale") and sp else None,
            "profit_agreed": profit_at(v, row["agreed_price"]) if v.get("fast_sale") and row["agreed_price"] else None,
            "note": row["note"], "seller": row["seller_name"], "url": row["url"]}


@app.get("/inbox", response_class=HTMLResponse)
def inbox(request: Request):
    with db.session() as conn:
        drafts = []
        for m in convos.outbox(conn, "draft"):
            row = db.get_listing(conn, m["listing_id"])
            c = views.card(row)
            drafts.append(dict(m) | {"title": c["title"], "photo": c["photo"], "asking": c["price"],
                                     "miles": c["miles"], "failures": c["failures"], "maybe": c["maybe"],
                                     "summary": c["summary"], "v": c["v"],
                                     "profit": profit_at(c["v"], m["price"]) if c["v"].get("fast_sale") and m["price"] else None})
        queued = [dict(m) for m in convos.outbox(conn, "approved")]
        groups = {k: [_conv_view(r) for r in convos.by_status(conn, *st)] for k, st in (
            ("decide", ("needs_user", "handoff")), ("agreed", ("agreed",)),
            ("live", ("offered", "negotiating", "closed_high")))}
    return page(request, "inbox.html", {
        "drafts": drafts, "queued": queued, "g": groups, "tab": "offers",
        "approve_mode": settings()["messaging"]["approve_mode"]})


@app.get("/convo/{conv_id}", response_class=HTMLResponse)
def convo_page(request: Request, conv_id: int, error: str = ""):
    with db.session() as conn:
        row = convos.get(conn, conv_id)
        if row is None:
            raise HTTPException(404)
        msgs = [dict(m) for m in convos.messages(conn, conv_id)]
    return page(request, "convo.html", {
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


@app.get("/photo/{listing_id}/{n}")
def photo(listing_id: int, n: int):
    if not 0 <= n < photos.KEEP:
        raise HTTPException(404)
    with db.session() as conn:
        row = db.get_listing(conn, listing_id)
    if row is None:
        raise HTTPException(404)
    p = photos.get(listing_id, n, json.loads(row["photos"] or "[]"))
    if p is None:
        return FileResponse(HERE / "static" / "no-photo.svg", media_type="image/svg+xml")
    return FileResponse(p, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(HERE / "static" / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(HERE / "static" / "sw.js", media_type="application/javascript")
