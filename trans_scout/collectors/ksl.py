"""KSL Cars collector: newest-first searches, detail pages only for new or re-priced listings."""
from __future__ import annotations

import logging
import re
from typing import Callable

from bs4 import BeautifulSoup
from playwright.async_api import Page

from trans_scout.collectors.base import BotCheck, pause
from trans_scout.models import Listing, Source

log = logging.getLogger(__name__)
BASE = "https://cars.ksl.com"

# Newest first is KSL's default sort. Years cover every fitment rule.
SEARCHES = (
    "/search/make/Chevrolet;GMC/model/Silverado+1500;Sierra+1500;Tahoe;Yukon;Yukon+XL;Suburban;Avalanche"
    "/yearFrom/1999/yearTo/2020",
    "/search/make/Chevrolet;GMC/model/Silverado+2500;Silverado+3500;Sierra+2500;Sierra+3500;2500;3500;"
    "Express+2500;Express+3500;Savana+2500;Savana+3500/yearFrom/2010/yearTo/2019",
    "/search/make/Cadillac/model/Escalade;Escalade+ESV;Escalade+EXT/yearFrom/2002/yearTo/2014",
    "/search/make/Chevrolet/model/Camaro/yearFrom/2010/yearTo/2015",
    "/search/make/Chevrolet/model/Corvette/yearFrom/2006/yearTo/2014",
    "/search/make/Pontiac/model/G8/yearFrom/2008/yearTo/2009",
)
MAX_DETAIL_PER_RUN = 25
MAX_LOAD_MORE = 3


def _int(text: str | None) -> int | None:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else None


def check_blocked(html: str) -> None:
    if "Press & Hold" in html or "Access to this page has been denied" in html:
        raise BotCheck("KSL bot check")


def parse_search(html: str) -> list[Listing]:
    soup = BeautifulSoup(html, "html.parser")
    out: list[Listing] = []
    for card in soup.select("a[data-item-id][role=listitem]"):
        parts = [p.strip() for p in card.get_text("|", strip=True).split("|") if p.strip()]
        title = card.get("aria-label") or (parts[0] if parts else "")
        mileage = next((_int(p) for p in parts if p.endswith("Miles")), None)
        price_i = next((i for i, p in enumerate(parts) if p.startswith("$")), None)
        price = _int(parts[price_i]) if price_i is not None else None
        dealer_mark = price_i is not None and price_i + 1 < len(parts) and parts[price_i + 1] == "*"
        location = next((p for p in parts if re.fullmatch(r"[A-Za-z .'-]+, [A-Z]{2}", p)), None)
        year = _int(title[:4]) if re.match(r"\d{4} ", title) else None
        img = card.find("img")
        out.append(Listing(
            source=Source.KSL, source_id=card["data-item-id"], url=card.get("href") or f"{BASE}/listing/{card['data-item-id']}",
            title=title, price=price, year=year, mileage=mileage, location=location,
            photos=(img["src"],) if img and img.get("src") else (),
            seller_type="dealer" if dealer_mark else None,
        ))
    return out


def _section(lines: list[str], label: str) -> str | None:
    try:
        i = lines.index(label)
    except ValueError:
        return None
    return lines[i + 1] if i + 1 < len(lines) else None


def parse_listing(html: str, card: Listing) -> Listing:
    soup = BeautifulSoup(html, "html.parser")
    lines = [l for l in soup.get_text("\n", strip=True).split("\n") if l.strip()]
    description = _section(lines, "Description") or ""
    seller = (_section(lines, "Seller Type:") or "").lower()
    title_field = (_section(lines, "Title") or "").lower()
    title_status = next((t for t in ("salvage", "rebuilt", "clean") if t in title_field), None)
    photos = tuple(dict.fromkeys(re.findall(r"https://image\.ksldigital\.com/[a-f0-9-]+\.(?:jpg|jpeg|png)", html)))
    return Listing(
        source=card.source, source_id=card.source_id, url=card.url, title=card.title, price=card.price,
        year=card.year, make=_section(lines, "Make"), model=None, trim=_section(lines, "Trim"),
        mileage=card.mileage, location=card.location, description=description[:6000],
        photos=photos[:12] or card.photos,
        seller_type="dealer" if "dealer" in seller else "private" if seller else card.seller_type,
        title_status=title_status, engine=_section(lines, "Engine"),
    )


class KSLCollector:
    name = "ksl"

    async def _load(self, page: Page, url: str) -> str:
        await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        await pause(3, 6)
        html = await page.content()
        check_blocked(html)
        return html

    async def collect(self, page: Page, known: Callable[[str], int | None]) -> list[Listing]:
        results: list[Listing] = []
        details_left = MAX_DETAIL_PER_RUN
        for path in SEARCHES:
            html = await self._load(page, BASE + path)
            cards = parse_search(html)
            for _ in range(MAX_LOAD_MORE):
                # Only page further while everything on screen is new to us.
                if not cards or any(known(c.source_id) is not None for c in cards):
                    break
                button = page.get_by_role("button", name="Load more")
                if not await button.count():
                    break
                await button.click()
                await pause(3, 6)
                cards = parse_search(await page.content())
            for card in cards:
                old_price = known(card.source_id)
                if old_price is not None and old_price == card.price:
                    results.append(card)          # refresh last_seen only
                    continue
                if details_left <= 0:
                    results.append(card)
                    continue
                details_left -= 1
                try:
                    results.append(parse_listing(await self._load(page, card.url), card))
                except BotCheck:
                    raise
                except Exception as exc:  # one bad page must not stop the run
                    log.warning("ksl detail failed %s: %s", card.url, exc)
                    results.append(card)
            await pause(5, 12)
        return results
