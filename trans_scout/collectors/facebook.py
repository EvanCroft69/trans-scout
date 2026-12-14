"""Facebook Marketplace collector. Slow on purpose: FB throttled after ~10 quick page views.

Each run searches a few in-scope MODELS (newest first, 400 mi, under a price cap). Every card is
checked against the fitment table, then the cheapest listings relative to their platform's typical
value are opened first: a truck priced far under market is the one most likely to have a problem.
The local AI then reads each opened listing. Parsing works on page text, not FB's DOM.
"""
from __future__ import annotations

import itertools
import logging
import re
from typing import Callable
from urllib.parse import quote

from playwright.async_api import Page

from trans_scout.analysis.fitment import normalize_model, table
from trans_scout.collectors.base import BotCheck, pause
from trans_scout.models import Listing, Source

log = logging.getLogger(__name__)
BASE = "https://www.facebook.com"
CITY = "saltlakecity"          # FB's area slug nearest Eagle Mountain
RADIUS_KM = 644                # 400 mi

# One search per in-scope model, every run, up to the price of a nice fixed truck: this captures the
# whole local market for these models (for price stats and comps), not just the obvious problem ads.
QUERIES = (
    ("silverado", 25000), ("sierra", 25000), ("tahoe", 25000), ("suburban", 25000), ("yukon", 25000),
    ("avalanche", 20000), ("escalade", 25000), ("silverado 2500", 25000), ("sierra 2500", 25000),
    ("express van", 20000), ("savana", 20000), ("camaro", 25000), ("corvette", 30000), ("pontiac g8", 20000),
)
QUERIES_PER_RUN = len(QUERIES)
MAX_SCROLLS = 6               # keep scrolling while new cards keep appearing
MAX_DETAIL_PER_RUN = 10       # listings read per run; each listing is read once, ever
_rotation = itertools.cycle(QUERIES)

CARD_JS = """() => [...new Set([...document.querySelectorAll('a[href*="/marketplace/item/"]')])]
  .map(a => [a.getAttribute('href').split('?')[0], a.innerText])"""


def search_url(query: str, max_price: int = 10000) -> str:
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


PARTS_WORDS = re.compile(
    r"\b(seats?|wheels?|rims?|tires?|parts?|part out|engine|motor|transmission|trans|doors?|tailgate|bumper|"
    r"headlights?|taillights?|grille|hood|mirrors?|radiator|seat covers?|floor mats?|running boards?|"
    r"tonneau|cover|rack|hitch|camper shell|shell|lift kit|leveling kit|exhaust|intake|console|dash)\b", re.I)
YEAR_RANGE = re.compile(r"(?:19|20)\d\d\s*[-–]\s*(?:19|20)?\d\d")


def is_candidate(card: Listing) -> bool:
    """Whole vehicles of a model we buy; parts ads and other makes are skipped before any detail view."""
    if card.year is None or normalize_model(card.title) is None:
        return False
    return not (PARTS_WORDS.search(card.title) or YEAR_RANGE.search(card.title))


def price_ratio(card: Listing, baselines: dict[str, int]) -> float | None:
    """Asking price / typical fixed value for the card's platform. Low = likely a problem vehicle.
    None when the vehicle is out of scope (no fitment, or a transmission we don't do and no AFM)."""
    model = normalize_model(card.title)
    f = table().lookup(model, card.year, None)
    if f is None or (f.trans == "none" and f.afm == "false") or card.price is None:
        return None
    return card.price / baselines.get(f.platform, 6000)


def pick_for_detail(cards: list[Listing], known: Callable[[str], int | None],
                    baselines: dict[str, int], budget: int) -> tuple[list[Listing], list[Listing]]:
    """Split cards into (open now, store card only). New or re-priced in-scope cards, cheapest-for-model first."""
    scored = []
    rest = []
    for c in cards:
        ratio = price_ratio(c, baselines)
        old = known(c.source_id)
        unchanged = old is not None and old == c.price
        if ratio is None or unchanged:
            rest.append(c)
        else:
            scored.append((ratio, c))
    scored.sort(key=lambda rc: rc[0])
    picked = [c for _, c in scored[:budget]]
    return picked, rest + [c for _, c in scored[budget:]]


_END_MARKERS = ("See more", "See less", "Seller information", "Seller details")


def _description(lines: list[str]) -> str:
    """Vehicle listings: 'Seller's description'. General listings: 'Details' > 'Condition' > value > text."""
    if "Seller's description" in lines:
        start = lines.index("Seller's description") + 1
    elif "Details" in lines:
        start = lines.index("Details") + 1
        if start < len(lines) and lines[start] == "Condition":
            start += 2
    else:
        return ""
    out = []
    for line in lines[start:]:
        if line in _END_MARKERS or line.endswith("Location is approximate"):
            break
        out.append(line.removesuffix(" See less").removesuffix(" See more"))
    return "\n".join(out)


def parse_detail(text: str, card: Listing, photos: tuple[str, ...]) -> Listing:
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    description = _description(lines)
    if "About this vehicle" not in lines:
        # Posted outside the Vehicles category: usually parts. Tell the AI.
        description = "[Posted as a general item, not as a vehicle]\n" + description
    driven = next((l for l in lines if l.startswith("Driven ")), None)
    title_line = next((l.lower() for l in lines if l.lower().endswith("title") and len(l) < 30), "")
    title_status = next((t for t in ("salvage", "rebuilt", "clean") if t in title_line), None)
    listed = next((l for l in lines if l.startswith("Listed ") and " in " in l), None)
    location = listed.split(" in ", 1)[1] if listed else card.location
    dealer = bool(re.search(r"\bdealer\b|dealership|auto sales", description, re.I))
    return Listing(
        source=card.source, source_id=card.source_id, url=card.url, title=card.title,  # page's first line is FB chrome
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

    async def _search(self, page: Page, query: str, max_price: int) -> list[Listing]:
        await page.goto(search_url(query, max_price), wait_until="domcontentloaded", timeout=45000)
        await pause(5, 9)
        await self._text(page)
        seen = 0
        for _ in range(MAX_SCROLLS):
            await page.mouse.wheel(0, 3000)
            await pause(2, 4)
            count = await page.evaluate("() => document.querySelectorAll('a[href*=\"/marketplace/item/\"]').length")
            if count == seen:
                break
            seen = count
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

    def __init__(self, baselines: dict[str, int] | None = None):
        if baselines is None:
            from trans_scout.config import settings
            baselines = dict(settings()["valuation"]["baseline_fast_sale"])
        self.baselines = baselines

    async def collect(self, page: Page, known: Callable[[str], int | None]) -> list[Listing]:
        cards: dict[str, Listing] = {}
        for _ in range(QUERIES_PER_RUN):
            query, max_price = next(_rotation)
            for card in await self._search(page, query, max_price):
                if is_candidate(card):
                    cards.setdefault(card.source_id, card)
            await pause(20, 45)
        picked, rest = pick_for_detail(list(cards.values()), known, self.baselines, MAX_DETAIL_PER_RUN)
        log.info("facebook: %d in-scope cards, opening %d", len(cards), len(picked))
        results = list(rest)
        for card in picked:
            await pause(20, 60)       # long, random gaps between listing views
            try:
                results.append(await self._detail(page, card))
            except BotCheck:
                raise
            except Exception as exc:
                log.warning("facebook detail failed %s: %s", card.url, exc)
                results.append(card)
        return results
