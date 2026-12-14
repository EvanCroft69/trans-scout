"""Copart: VIEW + WATCHLIST ONLY.

Hard rule: this bot never bids, buys, or pays on Copart. `install_no_bid_guard` blocks, at the network level,
every request in the bot's Copart browser that could place a bid, buy it now, or pay, whatever code runs.
The only account action allowed is adding a lot to the user's watchlist.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from playwright.async_api import BrowserContext, Page, Route

from trans_scout.collectors.base import BotCheck, pause
from trans_scout.pricing.copart import CopartLot

log = logging.getLogger(__name__)
BASE = "https://www.copart.com"
SEARCH_API = "/public/lots/search-results"

# Yards within the 400 road-mile cap of Eagle Mountain, with estimated driving miles (straight-line x 1.25
# overstates the I-15/I-84 runs to Las Vegas and Boise). Denver, Casper and Reno are over the cap.
YARDS: dict[str, int] = {
    "UT - SALT LAKE CITY": 35, "UT - OGDEN": 80,
    "ID - BOISE": 365, "NV - LAS VEGAS": 390, "NV - LAS VEGAS WEST": 392, "NV - 57 Storage": 390,
}
MAKES = ("CHEVROLET", "GMC", "CADILLAC", "PONTIAC")
MODELS = ("SILVERADO", "SILVERADO 1500", "SILVERADO 2500", "SIERRA", "SIERRA 1500", "SIERRA 2500", "TAHOE",
          "SUBURBAN", "YUKON", "YUKON XL", "AVALANCHE", "ESCALADE", "ESCALADE ESV", "EXPRESS", "SAVANA",
          "CAMARO", "CORVETTE", "G8", "CTS")

# NO-BID GUARD. Reads (GET) are allowed except money-action pages. Writes (POST/PUT/PATCH/DELETE) to Copart are
# allowed ONLY to the search API and the watchlist API, and never if the path mentions bid/buy/purchase/pay.
MONEY = re.compile(r"bid|buy|purchase|pay|checkout|deposit|counter-?offer|invoice", re.I)
MONEY_PAGES = re.compile(r"/(placebid|bid/|buynow|buy-it-now|purchase|payment|checkout)", re.I)
WRITE_ALLOWLIST = (re.compile(r"^/public/lots/search-results$"), re.compile(r"watch-?list", re.I))


def is_forbidden(url: str, method: str) -> bool:
    """True for any Copart request the bot must never send: bids, buy-it-now, payments, or any unlisted write."""
    m = re.match(r"https?://(?:[\w-]+\.)*copart\.com(/[^?#]*)?", url)
    if not m:
        return False                         # not Copart (images CDN, fonts...)
    path = m.group(1) or "/"
    if method.upper() in ("GET", "HEAD", "OPTIONS"):
        return bool(MONEY_PAGES.search(path))
    if MONEY.search(path):
        return True
    return not any(rx.search(path) for rx in WRITE_ALLOWLIST)


async def install_no_bid_guard(ctx: BrowserContext) -> None:
    """Abort every forbidden request from the bot's Copart browser, whatever code or page script sends it."""
    async def guard(route: Route) -> None:
        req = route.request
        if is_forbidden(req.url, req.method):
            log.warning("no-bid guard blocked %s %s", req.method, req.url.split("?")[0])
            await route.abort()
        else:
            await route.continue_()
    await ctx.route("**/*", guard)


def _q(field: str, values: tuple[str, ...] | list[str]) -> list[str]:
    return [f'{field}:"{v}"' for v in values]


def search_body(page_no: int, size: int = 100) -> dict[str, Any]:
    return {
        "query": ["*"],
        "filter": {"MAKE": _q("lot_make_desc", MAKES), "MODL": _q("lot_model_desc", MODELS),
                   "YEAR": ["lot_year:[1999 TO 2020]"], "LOC": _q("yard_name", list(YARDS))},
        "exclusions": [], "sort": ["auction_date_utc asc"], "page": page_no, "size": size, "start": page_no * size,
        "watchListOnly": False, "bidEligibleVehiclesOnly": False, "bidStatus": "ALL", "freeFormSearch": False,
        "hideImages": False, "defaultSort": False, "vanityKeyword": False, "specificRowProvided": False,
        "displayName": "", "searchName": "", "backUrl": "", "includeTagByField": {}, "rawParams": {},
    }


def _int(v: Any) -> int:
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


def parse_lot(x: dict[str, Any]) -> CopartLot | None:
    if not x.get("ln"):
        return None
    dyn = x.get("dynamicLotDetails") or {}
    status = dyn.get("saleStatus") or (x.get("ess") or "").upper().replace(" ", "_")
    current = max(_int(dyn.get("currentBid")), _int(x.get("hb")))
    return CopartLot(
        lot=int(x["ln"]), url=f"{BASE}/lot/{int(x['ln'])}", year=x.get("lcy"), make=x.get("mkn") or "",
        model=x.get("lm") or "", trim=(x.get("ltd") or "").strip(), engine=x.get("egn"),
        odometer=_int(x.get("orr")) or None, yard=x.get("yn") or "", lat=x.get("lat"), lon=x.get("long"),
        damage=x.get("dd"), damage2=x.get("sdd"), condition=x.get("lcd"), sale_status=status,
        reserve_met=bool(dyn.get("sellerReserveMet")), current_bid=current,
        buy_now=_int(dyn.get("buyTodayBid") or x.get("bnp")), title_group=x.get("tgd"),
        auction_ms=x.get("ad"), acv=_int(x.get("lotPlugAcv")) or None, image=x.get("tims"),
        sold=bool(dyn.get("lotSold")),
    )


async def _post_json(page: Page, path: str, body: dict[str, Any]) -> dict[str, Any]:
    if is_forbidden(BASE + path, "POST"):
        raise RuntimeError(f"refusing forbidden Copart request {path}")
    return await page.evaluate(
        """async ([path, body]) => { const r = await fetch(path, {method: 'POST',
             headers: {'Content-Type': 'application/json'}, body}); return {status: r.status, json: await r.json().catch(() => null)}; }""",
        [path, json.dumps(body)])


class CopartCollector:
    name = "copart"

    async def open(self, page: Page) -> None:
        await page.goto(f"{BASE}/lotSearchResults?free=true&query=", wait_until="domcontentloaded", timeout=45000)
        await pause(6, 10)
        text = (await page.evaluate("() => document.body.innerText")).lower()
        if "pardon our interruption" in text or "captcha" in text or "access denied" in text:
            raise BotCheck("Copart bot check")

    async def search(self, page: Page) -> list[CopartLot]:
        """Every in-scope GM lot at the nearby yards (a few hundred lots, 100 per request)."""
        lots: list[CopartLot] = []
        for page_no in range(10):
            res = await _post_json(page, SEARCH_API, search_body(page_no))
            if res["status"] != 200 or not res["json"]:
                raise BotCheck(f"Copart search returned HTTP {res['status']}")
            results = res["json"]["data"]["results"]
            batch = [lot for lot in map(parse_lot, results.get("content") or []) if lot]
            lots += batch
            if not batch or len(lots) >= results.get("totalElements", 0):
                break
            await pause(3, 7)
        log.info("copart: %d lots at %d yards", len(lots), len(YARDS))
        return lots
