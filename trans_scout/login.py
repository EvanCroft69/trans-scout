"""Opens a site in the bot's own browser profile so the user can log in or clear a bot check."""
from __future__ import annotations

import asyncio

from trans_scout.collectors.base import browser, first_page

START = {
    "ksl": "https://cars.ksl.com/",
    "facebook": "https://www.facebook.com/marketplace/",
    "copart": "https://www.copart.com/login/",
}


async def open_for_login(site: str) -> None:
    if site not in START:
        raise SystemExit(f"unknown site {site!r}; use one of {', '.join(START)}")
    async with browser(site) as ctx:
        page = await first_page(ctx)
        await page.goto(START[site])
        print(f"Log in to {site} in the window that opened (or clear the bot check). Close the window when done.")
        while ctx.pages:
            await asyncio.sleep(1)
