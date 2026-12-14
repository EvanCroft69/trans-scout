"""Collector interface, shared browser handling and politeness helpers."""
from __future__ import annotations

import asyncio
import logging
import random
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable, Protocol

from playwright.async_api import BrowserContext, Page, async_playwright

from trans_scout.config import DATA_DIR
from trans_scout.models import Listing

log = logging.getLogger(__name__)
PROFILES = DATA_DIR / "browser-profiles"


class BotCheck(RuntimeError):
    """The site showed a captcha/checkpoint. Stop, back off, and ask the user to clear it."""


class Collector(Protocol):
    name: str

    async def collect(self, page: Page, known: Callable[[str], int | None]) -> list[Listing]:
        """Return new or changed listings. `known(source_id)` gives the stored price, or None if unseen."""
        ...


async def pause(low: float, high: float) -> None:
    """Human-paced random wait."""
    await asyncio.sleep(random.uniform(low, high))


@asynccontextmanager
async def browser(profile: str, *, headless: bool = False) -> AsyncIterator[BrowserContext]:
    """A persistent, logged-in browser profile per site (data/browser-profiles/<profile>)."""
    PROFILES.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(PROFILES / profile), headless=headless, viewport={"width": 1280, "height": 900},
        )
        try:
            yield ctx
        finally:
            await ctx.close()


async def first_page(ctx: BrowserContext) -> Page:
    return ctx.pages[0] if ctx.pages else await ctx.new_page()
