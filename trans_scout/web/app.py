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


@app.get("/", response_class=HTMLResponse)
def feed(request: Request, source: str | None = None, failure: str | None = None, show: str = "active"):
    stages = {"active": ACTIVE, "passed": ("passed", "lost", "cold")}.get(show, ACTIVE)
    if source not in (None, "", "ksl", "facebook", "copart"):
        raise HTTPException(400, "bad source")
    with db.session() as conn:
        rows = db.leads(conn, stages=stages, source=source or None)
        conv = _convos_by_listing(conn)
    cards = [c for c in (views.card(r, conv.get(r["id"])) for r in rows) if not c["family"]]
    if failure in ("Transmission", "AFM"):
        cards = [c for c in cards if failure in c["failures"]]
    cards.sort(key=views.sort_key)
    return page(request, "feed.html", {
        "cards": cards, "source": source or "", "failure": failure or "", "show": show, "tab": "leads",
        "section": "gm", "counts": _section_counts()})


def _active_cards() -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = db.leads(conn, stages=ACTIVE)
        conv = _convos_by_listing(conn)
    return [views.card(r, conv.get(r["id"])) for r in rows]


def _section_counts() -> dict[str, int]:
    cards = _active_cards()
    return {"gm": sum(not c["family"] for c in cards), "other": sum(bool(c["family"]) for c in cards),
            "trans": sum(bool(c["trans_job"]) for c in cards)}


@app.get("/other", response_class=HTMLResponse)
def other(request: Request):
    """'Other deals': one section per vehicle family."""
    cards = _active_cards()
    sections = views.family_sections([c for c in cards if c["family"]])
    return page(request, "other.html", {"sections": sections, "tab": "leads", "section": "other",
                                        "counts": _section_counts()})


@app.get("/transmissions", response_class=HTMLResponse)
def transmissions(request: Request):
    """Every transmission job, GM and other makes, grouped by transmission."""
    groups = views.trans_sections(_active_cards())
    return page(request, "transmissions.html", {"groups": groups, "tab": "leads", "section": "trans",
                                                "counts": _section_counts()})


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
def copart_view(request: Request):
    """Lots worth a look, by lot number, then the rest of the in-scope GM lots with why they don't qualify.
    View only: open a lot on Copart and decide yourself."""
    from trans_scout.copart_scan import lot_row
    with db.session() as conn:
        rows = [lot_row(r) for r in db.copart_lots(conn, "scope")]
        last = conn.execute("SELECT finished_at, stats FROM scan_runs WHERE site='copart' AND status='ok' "
                            "ORDER BY id DESC LIMIT 1").fetchone()
    for r in rows:
        r["name"] = views.nice_title(f"{r['year']} {r['make']} {r['model']} {r['trim']}")
        r["sale"] = (datetime.fromtimestamp(r["auction_ms"] / 1000).astimezone().strftime("%a %b %-d, %-I:%M %p")
                     if r.get("auction_ms") else "date not set")
    stats = json.loads(last["stats"] or "{}") if last else {}
    return page(request, "copart.html", {
        "tab": "copart", "matches": [r for r in rows if r["watch"]], "others": [r for r in rows if not r["watch"]],
        "last": last["finished_at"] if last else None, "total": stats.get("lots")})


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
