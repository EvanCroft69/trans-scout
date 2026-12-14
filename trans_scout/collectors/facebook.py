"""Facebook Marketplace collector. Slow on purpose: FB throttled after ~10 quick page views.

Each run does a few rotating keyword searches (newest first, 400 mi) and opens only a handful of
new listings with long, random gaps. Parsing works on page text, which is far more stable than FB's DOM.
"""
from __future__ import annotations

import itertools
import logging
import re
from typing import Callable
from urllib.parse import quote

from playwright.async_api import Page

from trans_scout.analysis.fitment import normalize_model
from trans_scout.collectors.base import BotCheck, pause
from trans_scout.models import Listing, Source

log = logging.getLogger(__name__)
BASE = "https://www.facebook.com"
CITY = "saltlakecity"          # FB's area slug nearest Eagle Mountain
RADIUS_KM = 644                # 400 mi

QUERIES = (
    "needs transmission", "bad transmission", "transmission slipping", "mechanic special truck",
    "lifter tick", "bad lifter", "won't shift", "limp mode truck", "transmission went out",
    "needs lifters", "misfire tahoe", "misfire silverado", "transmision mala",
)
QUERIES_PER_RUN = 3
MAX_DETAIL_PER_RUN = 6
_rotation = itertools.cycle(QUERIES)

CARD_JS = """() => [...new Set([...document.querySelectorAll('a[href*="/marketplace/item/"]')])]
  .map(a => [a.getAttribute('href').split('?')[0], a.innerText])"""


def search_url(query: str, max_price: int = 15000) -> str:
    return (f"{BASE}/marketplace/{CITY}/search?query={quote(query)}&maxPrice={max_price}"
            f"&radius={RADIUS_KM}&sortBy=creation_time_descend&exact=false")


def _int(text: str | None) -> int | None:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else None


def check_blocked(text: str, url: str) -> None:
    if "/checkpoint/" in url or "/login" in url:
        raise BotCheck(f"Facebook checkpoint or logged out ({url})")
    if "You're Temporarily Blocked" in text or "temporarily blocked" in text.lower():
        raise BotCheck("Facebook temporary block")


def parse_card(href: str, text: str) -> Listing | None:
    """Card text: [Just listed] $price [$old_price] title location [NNK miles]."""
    m = re.search(r"/marketplace/item/(\d+)", href)
    if not m:
        return None
    lines = [l.strip() for l in text.replace("\\n", "\n").split("\n") if l.strip() and l.strip() != "Just listed"]
    prices = [l for l in lines if re.fullmatch(r"\$[\d,]+|Free", l)]
    rest = [l for l in lines if l not in prices]
    if not rest:
        return None
    title = rest[0]
    location = next((l for l in rest[1:] if re.fullmatch(r"[A-Za-z .'-]+, [A-Za-z ]+", l)), None)
    miles_line = next((l for l in rest if re.search(r"\d+K? miles", l, re.I)), None)
    mileage = None
    if miles_line:
        n = _int(miles_line)
        mileage = n * 1000 if n is not None and "k" in miles_line.lower() else n
    year_m = re.match(r"((?:19|20)\d\d)\b", title)
    price = 0 if prices and prices[0] == "Free" else _int(prices[0]) if prices else None
    return Listing(source=Source.FACEBOOK, source_id=m.group(1), url=f"{BASE}/marketplace/item/{m.group(1)}/",
                   title=title, price=price, year=int(year_m.group(1)) if year_m else None,
                   mileage=mileage, location=location)


def is_candidate(card: Listing) -> bool:
    """Whole vehicles of a model we buy; parts ads and other makes are skipped before any detail view."""
    return card.year is not None and normalize_model(card.title) is not None


def parse_detail(text: str, card: Listing, photos: tuple[str, ...]) -> Listing:
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    description = ""
    if "Seller's description" in lines:
        start = lines.index("Seller's description") + 1
        end = next((i for i in range(start, len(lines)) if lines[i] in ("See more", "Seller information")
                    or lines[i].endswith("Location is approximate")), len(lines))
        description = "\n".join(lines[start:end])
    driven = next((l for l in lines if l.startswith("Driven ")), None)
    title_line = next((l.lower() for l in lines if l.lower().endswith("title") and len(l) < 30), "")
    title_status = next((t for t in ("salvage", "rebuilt", "clean") if t in title_line), None)
    listed = next((l for l in lines if l.startswith("Listed ") and " in " in l), None)
    location = listed.split(" in ", 1)[1] if listed else card.location
    dealer = bool(re.search(r"\bdealer\b|dealership|auto sales", description, re.I))
    return Listing(
        source=card.source, source_id=card.source_id, url=card.url, title=lines[0] if lines else card.title,
        price=card.price, year=card.year, mileage=_int(driven) if driven else card.mileage,
        location=location, description=description[:6000], photos=photos[:8] or card.photos,
        seller_type="dealer" if dealer else "private", title_status=title_status,
    )


class FacebookCollector:
    name = "facebook"

    async def _text(self, page: Page) -> str:
        text = await page.evaluate("() => document.body.innerText")
        check_blocked(text, page.url)
        return text

    async def _search(self, page: Page, query: str) -> list[Listing]:
        await page.goto(search_url(query), wait_until="domcontentloaded", timeout=45000)
        await pause(5, 9)
        await self._text(page)
        for _ in range(2):
            await page.mouse.wheel(0, 2500)
            await pause(2, 4)
        cards = [parse_card(h, t) for h, t in await page.evaluate(CARD_JS)]
        return [c for c in cards if c is not None]

    async def _detail(self, page: Page, card: Listing) -> Listing:
        await page.goto(card.url, wait_until="domcontentloaded", timeout=45000)
        await pause(6, 10)
        see_more = page.get_by_text("See more", exact=True)
        if await see_more.count():
            try:
                await see_more.first.click(timeout=3000)
                await pause(1, 2)
            except Exception:  # expanding is optional
                pass
        text = await self._text(page)
        photos = tuple(await page.evaluate(
            """() => [...new Set([...document.querySelectorAll('img[src*="scontent"]')]
                 .filter(i => i.naturalWidth >= 400).map(i => i.src))]"""))
        return parse_detail(text, card, photos)

    async def collect(self, page: Page, known: Callable[[str], int | None]) -> list[Listing]:
        results: list[Listing] = []
        details_left = MAX_DETAIL_PER_RUN
        for _ in range(QUERIES_PER_RUN):
            query = next(_rotation)
            for card in await self._search(page, query):
                if not is_candidate(card):
                    continue
                old = known(card.source_id)
                if (old is not None and old == card.price) or details_left <= 0:
                    results.append(card)
                    continue
                details_left -= 1
                await pause(20, 60)       # long, random gaps between listing views
                try:
                    results.append(await self._detail(page, card))
                except BotCheck:
                    raise
                except Exception as exc:
                    log.warning("facebook detail failed %s: %s", card.url, exc)
                    results.append(card)
            await pause(30, 90)
        return results
