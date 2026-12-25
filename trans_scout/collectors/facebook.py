"""Facebook Marketplace collector. Slow on purpose: FB throttled after ~10 quick page views.

Each run searches a few in-scope MODELS (newest first, 400 mi, under a price cap). Every card is
checked against the fitment table, then the cheapest listings relative to their platform's typical
value are opened first: a truck priced far under market is the one most likely to have a problem.
The local AI then reads each opened listing. Parsing works on page text, not FB's DOM.
"""
from __future__ import annotations

from trans_scout.photos import real as real_photos

import time
from dataclasses import dataclass, replace
from typing import Callable
import logging
import re
from statistics import median
from urllib.parse import quote

from playwright.async_api import Page

from trans_scout.analysis.fitment import normalize_model
from trans_scout.families import load as load_families, match as match_family
from trans_scout.collectors.base import BotCheck, pause
from trans_scout.models import Listing, Source
from trans_scout.config import settings as _settings
from trans_scout.sprinter import is_sprinter
from trans_scout.hauler import is_hauler

log = logging.getLogger(__name__)
BASE = "https://www.facebook.com"
CITY = "saltlakecity"          # FB's area slug nearest Eagle Mountain
RADIUS_KM = 644                # 400 mi
FAMILY_MAX_PAGES = 20          # follow-up pages per "Other deals" band

@dataclass(frozen=True)
class Search:
    """One Marketplace search. kind: 'deal' (one make, one generation, cheapest first), 'market' (one make,
    newest first: every new listing since the last scan, and an unbiased sample for resale prices) or 'general'
    (regular Marketplace keywords, for trucks posted outside the Vehicles category)."""
    kind: str
    target: str                      # make slug (deal/market) or keyword query (general)
    min_year: int = 0
    max_year: int = 0
    max_price: int = 40000
    min_price: int = 200
    sort: str = "price_ascend"
    scrolls: int = 8                 # upper bound per page (~100 true results need ~4); stops earlier at their end
    max_pages: int = 0               # follow-up pages allowed for a deal band (0 = MAX_PAGES_PER_BAND)

    def url(self) -> str:
        common = f"minPrice={self.min_price}&maxPrice={self.max_price}&radius={RADIUS_KM}&sortBy={self.sort}&exact=false"
        if self.kind == "general":
            return f"{BASE}/marketplace/{CITY}/search?query={quote(self.target)}&{common}"
        return f"{BASE}/marketplace/category/{self.target}?minYear={self.min_year}&maxYear={self.max_year}&{common}"

    @property
    def make_words(self) -> tuple[str, ...]:
        return MAKE_WORDS.get(self.target, ())

    @property
    def label(self) -> str:
        if self.kind == "general":
            return f"general '{self.target}'"
        return f"{self.kind} {self.target} {self.min_year}-{self.max_year} <=${self.max_price}"


# Facebook tags each listing with one exact model name ("Silverado 1500 Crew Cab", "1500 Extended Cab",
# "Silverado (Classic) 1500 ..."), each with its own page, so model pages miss most trucks (live check
# 2026-12-14: the Silverado 1500 page had 2 cheap 2007-2014 trucks; the Chevrolet make page had ~90 Chevys).
# Make pages hold every listing of that make. When a make's real results run out, Facebook keeps scrolling
# with unrelated vehicles; the scan stops there (see padded()) and filters to in-scope models locally.
MAKE_WORDS = {"chevrolet": ("chevrolet", "chevy"), "gmc": ("gmc",), "cadillac": ("cadillac",),
              "pontiac": ("pontiac",)}
DEAL_BANDS: dict[str, tuple[tuple[int, int, int], ...]] = {
    "chevrolet": ((1999, 2006, 3500), (2007, 2014, 6000), (2015, 2021, 11000)),
    "gmc": ((1999, 2006, 3500), (2007, 2014, 6000), (2015, 2021, 11000)),
    "cadillac": ((2002, 2014, 7000),),
    "pontiac": ((2008, 2009, 8000),),
}
DEAL_SEARCHES = tuple(Search("deal", make, lo, hi, cap) for make, bands in DEAL_BANDS.items()
                      for lo, hi, cap in bands)

# "Other deals" families (config/families.yaml): their own make/model pages, fewer follow-up pages each so the
# scan stays inside the daily page budget. Their price bands count as fully covered for sold-comp tracking.
_FAMILIES = load_families()
for _s in _FAMILIES.searches:
    MAKE_WORDS.setdefault(_s.slug, _s.words)
    DEAL_BANDS.setdefault(_s.slug, ())
    DEAL_BANDS[_s.slug] = DEAL_BANDS[_s.slug] + ((_s.min_year, _s.max_year, _s.max_price),)
FAMILY_SEARCHES = tuple(Search("deal", s.slug, s.min_year, s.max_year, s.max_price, max_pages=FAMILY_MAX_PAGES)
                        for s in _FAMILIES.searches)
# Once a day: every family page newest first at all prices, so their resale values come from real running
# vehicles (the cheapest-first pages above are mostly broken ones and would bias values low).
FAMILY_MARKET_SEARCHES = tuple(dict.fromkeys(
    Search("market", s.slug, s.min_year, s.max_year, 40000, sort="creation_time_descend", scrolls=8)
    for s in _FAMILIES.searches))

MARKET_SEARCHES = (
    Search("market", "chevrolet", 1999, 2021, 40000, sort="creation_time_descend", scrolls=10),
    Search("market", "gmc", 1999, 2021, 40000, sort="creation_time_descend", scrolls=10),
    Search("market", "cadillac", 2002, 2014, 40000, sort="creation_time_descend", scrolls=12),
    Search("market", "pontiac", 2008, 2009, 40000, sort="creation_time_descend", scrolls=6),
)

GENERAL_QUERIES = ("silverado needs transmission", "tahoe needs transmission", "sierra transmission",
                   "suburban transmission", "yukon transmission", "silverado lifter tick", "tahoe lifter",
                   "chevy truck mechanic special", "silverado runs but", "tahoe slipping")
GENERAL_SEARCHES = tuple(Search("general", q, max_price=12000, sort="creation_time_descend", scrolls=3)
                         for q in GENERAL_QUERIES + _FAMILIES.keywords)

# Sprinter vans (Vans tab): Facebook's search covers the Mercedes, Dodge and Freightliner badges at once, and finds
# vans posted outside the Vehicles category. Every scan, newest first, under settings [sprinter] max_ask.
SPRINTER_QUERIES = ("sprinter", "sprinter van", "sprinter no engine", "sprinter blown engine")
SPRINTER_SEARCHES = tuple(Search("general", q, max_price=_settings()["sprinter"]["max_ask"],
                                 sort="creation_time_descend", scrolls=3) for q in SPRINTER_QUERIES)
# Car haulers big enough for a Suburban (Haulers tab). Every scan, newest first, under [hauler] max_ask.
HAULER_QUERIES = ("car hauler", "car trailer", "flatbed trailer", "equipment trailer")
HAULER_SEARCHES = tuple(Search("general", q, max_price=_settings()["hauler"]["max_ask"],
                               sort="creation_time_descend", scrolls=3) for q in HAULER_QUERIES)


# Later scans of the day: every deal band newest first, one page. A full cheapest-first sweep runs once a day;
# in between, anything new in the band shows up at the top of its newest-first page.
FRESH_SEARCHES = tuple(replace(s, sort="creation_time_descend", scrolls=4, max_pages=1)
                       for s in DEAL_SEARCHES + FAMILY_SEARCHES)


def plan_searches(sweep: bool = False) -> list[Search]:
    """sweep (first scan of the day): every deal band cheapest first, paged to its top price, then keywords and
    the market samples. Otherwise: every band newest first plus the keywords."""
    if sweep:
        return (list(DEAL_SEARCHES) + list(FAMILY_SEARCHES) + list(GENERAL_SEARCHES) + list(SPRINTER_SEARCHES)
                + list(HAULER_SEARCHES) + list(MARKET_SEARCHES) + list(FAMILY_MARKET_SEARCHES))
    return list(FRESH_SEARCHES) + list(GENERAL_SEARCHES) + list(SPRINTER_SEARCHES) + list(HAULER_SEARCHES)


REAL_CAP = 60          # Facebook loads ~85-100 cards per search; a page this full means the band continues past it
MAX_PAGES_PER_BAND = 20
MAX_CRASHES_PER_SCAN = 8          # Chromium tab crashes before the scan gives up (an error, not a block)


def is_crash(exc: BaseException) -> bool:
    """Chromium killed or closed the tab. That's our browser, not Facebook, so it never counts as throttling."""
    text = f"{type(exc).__name__} {exc}".lower()
    return any(w in text for w in ("target crashed", "page crashed", "targetclosed", "has been closed"))


def true_count(titles: list[str], prices: list[int | None], make_words: tuple[str, ...], floor: int) -> int:
    """How many leading cards are the search's own results. Facebook's make pages mix other makes in all the
    way down (live check 2026-12-14: ~50-75% Chevrolets on the Chevrolet page), so the make never ends it. The
    end is where the price falls back to the search's floor and stays there: Facebook fills the rest of the
    page with other vehicles starting over at the minimum. A single low card (a price drop) doesn't count."""
    low = floor * 1.03 + 50
    climbed = floor + max(300, 0.2 * floor)
    top = floor
    for i, p in enumerate(prices):
        if i >= 20 and p is not None and p <= low and top >= climbed:
            nxt = [q for q in prices[i:i + 6] if q is not None]
            if len(nxt) >= 4 and sum(q <= low + max(150, 0.05 * floor) for q in nxt) >= len(nxt) - 1:
                return i
        if p is not None and i >= 1:
            top = max(top, p)
    return len(prices)


def next_page(search: Search, titles: list[str], prices: list[int | None]) -> Search | None:
    """The follow-up search when a cheapest-first page came back full: same band, starting where its prices
    had got to (median of the last 10 in-band prices, so one odd price can't skip part of the band). None when
    the band is covered."""
    if search.sort != "price_ascend" or search.kind != "deal":
        return None
    n = true_count(titles, prices, search.make_words, search.min_price)
    band = [p for p in prices[:n] if p is not None and search.min_price <= p <= search.max_price]
    if n < REAL_CAP or len(band) < 10:
        return None
    reached = int(median(band[-10:]))
    if reached >= search.max_price or max(band) >= 0.98 * search.max_price:
        return None
    return replace(search, min_price=max(reached, search.min_price + 1))


def padded(titles: list[str], make_words: tuple[str, ...], window: int = 40, min_share: float = 0.10) -> bool:
    """True once a make search has run past its real results: under min_share of the last `window` new cards
    are that make (Facebook fills the rest of the page with other vehicles)."""
    if not make_words or len(titles) < window:
        return False
    recent = [t.lower() for t in titles[-window:]]
    return sum(any(w in t for w in make_words) for t in recent) / window < min_share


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
    low = text.lower()
    for phrase in ("temporarily blocked", "you're going too fast", "you’re going too fast", "misusing this feature",
                   "we limit how often", "confirm it's you", "confirm it’s you", "confirm your identity",
                   "security check", "suspicious activity", "your account has been locked"):
        if phrase in low:
            raise BotCheck(f"Facebook warning: '{phrase}'")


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
    if is_sprinter(card.title, card.year) or is_hauler(card.title):
        return True
    if card.year is None or (normalize_model(card.title) is None and match_family(card.title, card.year) is None):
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
        location=location, description=description[:6000], photos=tuple(real_photos(photos)[:8]) or card.photos,
        seller_type="dealer" if dealer else "private", title_status=title_status,
    )


class FacebookCollector:
    name = "facebook"

    async def _text(self, page: Page) -> str:
        text = await page.evaluate("() => document.body.innerText")
        check_blocked(text, page.url)
        return text

    async def _search(self, page: Page, search: Search) -> list[Listing]:
        """Scroll until the results end, Facebook pads with other makes, or the search's scroll cap."""
        await page.goto(search.url(), wait_until="domcontentloaded", timeout=45000)
        await pause(5, 9)
        await self._text(page)
        found: dict[str, Listing] = {}
        titles: list[str] = []
        prices: list[int | None] = []
        stalls, why = 0, "scroll cap"
        for n in range(search.scrolls + 1):
            before = len(found)
            for href, text in await page.evaluate(CARD_JS):
                card = parse_card(href, text)
                if card and card.source_id not in found:
                    found[card.source_id] = card
                    titles.append(card.title)
                    prices.append(card.price)
            if true_count(titles, prices, search.make_words, search.min_price) < len(prices) - 10:
                why = "true results ended"
                break
            if padded(titles, search.make_words):
                why = "past the make's results"
                break
            stalls = stalls + 1 if len(found) == before and n else 0
            if stalls >= 2:
                why = "end of results"
                break
            if n == search.scrolls or self.scrolls_left <= 0:
                why = "scroll cap" if n == search.scrolls else "scan scroll budget"
                break
            self.scrolls_left -= 1
            await page.mouse.wheel(0, 3000)
            await pause(2, 4)
        log.info("facebook: %s: %d cards, %d scrolls, stopped: %s", search.label, len(found), n, why)
        return list(found.values())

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

    def __init__(self, search_pause: tuple[float, float] = (12, 30), read_pause: tuple[float, float] = (25, 60),
                 empty_streak: int = 3, scroll_budget: int = 400):
        self.search_pause, self.read_pause, self.empty_streak = search_pause, read_pause, empty_streak
        self.scrolls_left = scroll_budget          # per scan: bounds how hard a scan pages through results
        self.page: Page | None = None              # the live tab; replaced if Chromium crashes it
        self.crashes = 0
        self.cut_offs: list[Search] = []

    async def _replace_page(self, page: Page) -> Page:
        """Chromium killed the tab (usually memory after long scrolling): close it and carry on in a fresh one."""
        self.crashes += 1
        if self.crashes > MAX_CRASHES_PER_SCAN:
            raise RuntimeError(f"browser tab crashed {self.crashes} times this scan; stopping")
        log.warning("facebook: browser tab crashed; opening a fresh tab (%d this scan)", self.crashes)
        try:
            await page.close()
        except Exception:
            pass
        self.page = await page.context.new_page()
        return self.page

    async def search(self, page: Page, on_search: Callable[[Search, list[Listing], float, str | None], None]
                     | None = None, budget: int | None = None, sweep: bool = False,
                     reserve: int = 0, resume: list[Search] | None = None) -> list[Listing]:
        """Phase 1: the full scan, up to `budget` page loads. on_search(search, cards, seconds, error) records
        each search. Several empty searches in a row = Facebook quietly throttling: stop (BotCheck).
        resume: cheapest-first bands an earlier scan today had to cut off; they run first, from where they
        stopped. Bands this scan cuts off are left in self.cut_offs for the next scan."""
        searches = list(resume or ()) + plan_searches(sweep)
        self.cut_offs = []
        if budget is not None and budget < len(searches):
            log.warning("facebook: page budget %d < %d searches; deal searches run first", budget, len(searches))
            searches = searches[:max(budget, 0)]
        cards: dict[str, Listing] = {}
        empty = 0
        queue, i, pages = list(searches), -1, {}
        page = self.page = page
        retried: set[Search] = set()
        while queue:
            search = queue.pop(0)
            i += 1
            if budget is not None and i >= budget:
                log.warning("facebook: page budget reached; %d searches skipped", len(queue) + 1)
                break
            started, found, error = time.monotonic(), [], None
            try:
                found = await self._search(page, search)
            except BotCheck:
                raise
            except Exception as exc:          # one bad page must not sink the scan
                error = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("facebook: %s failed: %s", search.label, error)
                if is_crash(exc):
                    page = await self._replace_page(page)
                    if search not in retried:
                        retried.add(search)
                        queue.insert(0, search)
            for card in found:
                if is_candidate(card):
                    cards.setdefault(card.source_id, card)
            if on_search:
                on_search(search, found, time.monotonic() - started, error)
            if error is None:                 # a failed page says nothing about throttling
                empty = empty + 1 if not found else 0
            if empty >= self.empty_streak:
                raise BotCheck(f"{empty} searches in a row returned nothing (quiet throttling?)")
            log.info("facebook: %s: %d cards, %d in scope", search.label, len(found), sum(map(is_candidate, found)))
            nxt = next_page(search, [c.title for c in found], [c.price for c in found])
            band = (search.target, search.min_year)
            limit = search.max_pages or MAX_PAGES_PER_BAND
            room = budget is None or budget - (i + 1) > len(queue) + reserve   # the rest of the plan + reads
            if nxt and not room:
                log.warning("facebook: %s cut off at $%d: page budget kept for the rest of the scan",
                            search.label, nxt.min_price)
                self.cut_offs.append(nxt)
            elif nxt and pages.get(band, 1) < limit:
                pages[band] = pages.get(band, 1) + 1
                queue.insert(0, nxt)               # finish this price band before moving on
            elif nxt:
                log.warning("facebook: %s still cut off after %d pages; the next scan picks up at $%d",
                            search.label, limit, nxt.min_price)
                self.cut_offs.append(nxt)
            if queue:
                await pause(*self.search_pause)
        log.info("facebook: %d in-scope cards from %d searches", len(cards), i + 1)
        return list(cards.values())

    async def read(self, page: Page, picked: list[Listing]) -> list[Listing]:
        """Phase 2: open the chosen listings, slowly."""
        results = []
        page = self.page or page
        for card in picked:
            await pause(*self.read_pause)     # long, random gaps between listing views
            try:
                results.append(await self._detail(page, card))
            except BotCheck:
                raise
            except Exception as exc:
                log.warning("facebook detail failed %s: %s", card.url, exc)
                if is_crash(exc):
                    page = await self._replace_page(page)
        return results
