"""Facebook Marketplace collector. Slow on purpose: FB throttled after ~10 quick page views.

Each run searches a few in-scope MODELS (newest first, 400 mi, under a price cap). Every card is
checked against the fitment table, then the cheapest listings relative to their platform's typical
value are opened first: a truck priced far under market is the one most likely to have a problem.
The local AI then reads each opened listing. Parsing works on page text, not FB's DOM.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import date
from pathlib import Path
import logging
import re
from urllib.parse import quote

from playwright.async_api import Page

from trans_scout.analysis.fitment import normalize_model
from trans_scout.collectors.base import BotCheck, pause
from trans_scout.models import Listing, Source

log = logging.getLogger(__name__)
BASE = "https://www.facebook.com"
CITY = "saltlakecity"          # FB's area slug nearest Eagle Mountain
RADIUS_KM = 644                # 400 mi

@dataclass(frozen=True)
class Search:
    """One Marketplace search in the Vehicles category (no parts/general items), using FB's own filters."""
    query: str
    min_year: int
    max_year: int
    max_price: int
    min_price: int = 400
    sort: str = "price_ascend"        # deal searches: cheapest first
    scrolls: int = 3
    vehicles_only: bool = True        # False = regular Marketplace (sellers sometimes post trucks there)

    def url(self) -> str:
        if not self.vehicles_only:
            return (f"{BASE}/marketplace/{CITY}/search?query={quote(self.query)}&minPrice={self.min_price}"
                    f"&maxPrice={self.max_price}&radius={RADIUS_KM}&sortBy={self.sort}&exact=false")
        return (f"{BASE}/marketplace/{CITY}/vehicles?query={quote(self.query)}&minPrice={self.min_price}"
                f"&maxPrice={self.max_price}&minYear={self.min_year}&maxYear={self.max_year}"
                f"&radius={RADIUS_KM}&sortBy={self.sort}&exact=false")


# Deal searches, every scan: each model x generation, cheapest first, capped well under a running truck's
# price, so the first screens are exactly the cheap/broken ones we buy.
GENS = ((1999, 2006, 3500), (2007, 2014, 6000), (2014, 2019, 11000))
DEAL_SEARCHES = tuple(
    Search(model, lo, hi, cap) for model in ("silverado", "sierra", "tahoe", "yukon", "suburban")
    for lo, hi, cap in GENS
) + (Search("avalanche", 2002, 2013, 5000), Search("escalade", 2007, 2014, 7000))

# Market searches: every model, full price range, newest first. A few per scan (rotating); all of them,
# scrolled deep, on the first scan of each day. Together they keep the whole-market picture current.
MARKET_MODELS = ("silverado", "sierra", "tahoe", "suburban", "yukon", "avalanche", "escalade",
                 "express", "savana", "camaro", "corvette", "pontiac g8")
MARKET_PER_SCAN = 4
_market_rotation = itertools.cycle(MARKET_MODELS)


def market_search(model: str, deep: bool) -> Search:
    return Search(model, 1999, 2020, 40000, min_price=400, sort="creation_time_descend", scrolls=8 if deep else 2)


# Regular Marketplace (not the Vehicles category): problem keywords, newest first. Parts ads are dropped by
# is_candidate + the deal filter; the AI is told the listing was posted as a general item.
GENERAL_QUERIES = ("silverado needs transmission", "tahoe needs transmission", "sierra transmission",
                   "suburban transmission", "yukon transmission", "silverado lifter tick", "tahoe lifter",
                   "chevy truck mechanic special", "silverado runs but", "tahoe slipping")
GENERAL_PER_SCAN = 3
_general_rotation = itertools.cycle(GENERAL_QUERIES)


def general_search(query: str) -> Search:
    return Search(query, 0, 0, 12000, min_price=400, sort="creation_time_descend", scrolls=2, vehicles_only=False)


def plan_searches(deep_market: bool) -> list[Search]:
    models = MARKET_MODELS if deep_market else [next(_market_rotation) for _ in range(MARKET_PER_SCAN)]
    general = GENERAL_QUERIES if deep_market else [next(_general_rotation) for _ in range(GENERAL_PER_SCAN)]
    return (list(DEAL_SEARCHES) + [general_search(q) for q in general]
            + [market_search(m, deep_market) for m in models])


_DEEP_MARK = Path(__file__).resolve().parents[2] / "data" / "facebook_deep_market.txt"


def _deep_market_due() -> bool:
    return not _DEEP_MARK.exists() or _DEEP_MARK.read_text().strip() != date.today().isoformat()


def _mark_deep_done() -> None:
    _DEEP_MARK.parent.mkdir(parents=True, exist_ok=True)
    _DEEP_MARK.write_text(date.today().isoformat())


MAX_DETAIL_PER_RUN = 10       # listings read per run; each listing is read once, ever

CARD_JS = """() => [...new Set([...document.querySelectorAll('a[href*="/marketplace/item/"]')])]
  .map(a => [a.getAttribute('href').split('?')[0], a.innerText])"""


def _int(text: str | None) -> int | None:
    """Digits in text as an int; None for junk like '$1,234,567,890' (no real vehicle price or mileage)."""
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits and len(digits) <= 7 else None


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
    r"tonneau|cover|rack|hitch|camper shell|shell|lift kit|leveling kit|exhaust|intake|console|dash|"
    r"stereo|speakers?|bose|audio|radio|amp|subwoofer|oem|fenders?|axles?|battery|keys?|fob|manual|"
    r"lights?|grill|steering|cluster|module|computer|ecm|pcm|harness)\b", re.I)
YEAR_RANGE = re.compile(r"(?:19|20)\d\d\s*[-–]\s*(?:19|20)?\d\d")


def is_candidate(card: Listing) -> bool:
    """Whole vehicles of a model we buy; parts ads and other makes are skipped before any detail view."""
    if card.year is None or normalize_model(card.title) is None:
        return False
    return not (PARTS_WORDS.search(card.title) or YEAR_RANGE.search(card.title))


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
        # Posted outside the Vehicles category: could be a whole vehicle or just parts. Tell the AI.
        description = ("[Posted in Marketplace's general category, not Vehicles: decide from the text whether "
                       "this is a whole vehicle for sale or only parts]\n" + description)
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

    async def _search(self, page: Page, search: Search) -> list[Listing]:
        await page.goto(search.url(), wait_until="domcontentloaded", timeout=45000)
        await pause(5, 9)
        await self._text(page)
        seen = 0
        for _ in range(search.scrolls):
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

    async def search(self, page: Page) -> list[Listing]:
        """Phase 1: filtered deal searches + market searches (deep on the first scan of the day)."""
        deep = _deep_market_due()
        searches = plan_searches(deep)
        cards: dict[str, Listing] = {}
        for i, search in enumerate(searches):
            found = await self._search(page, search)
            kept = [c for c in found if is_candidate(c)]
            for card in kept:
                cards.setdefault(card.source_id, card)
            log.info("facebook: %-10s %d-%d <=$%s %s: %d cards, %d kept", search.query, search.min_year,
                     search.max_year, search.max_price, search.sort, len(found), len(kept))
            if i < len(searches) - 1:
                await pause(12, 30)
        if deep:
            _mark_deep_done()
        log.info("facebook: %d in-scope cards from %d searches (deep market: %s)", len(cards), len(searches), deep)
        return list(cards.values())

    async def read(self, page: Page, picked: list[Listing]) -> list[Listing]:
        """Phase 2: open the chosen listings, slowly."""
        results = []
        for card in picked:
            await pause(20, 60)       # long, random gaps between listing views
            try:
                results.append(await self._detail(page, card))
            except BotCheck:
                raise
            except Exception as exc:
                log.warning("facebook detail failed %s: %s", card.url, exc)
        return results
