"""Facebook Marketplace chat I/O (Playwright). Only what the negotiation needs: send an opener from a listing,
find our chats in the Marketplace inbox (Buying tab), read the seller's latest message from the inbox preview,
reply through the chat popup. (Encrypted chat history is not restored in the bot's browser, so the preview is
the reliable source; long previews that are cut off go to the user.)

Safety: every page goes through check_blocked; a send that can't be confirmed is reported as "unverified" and
is never retried automatically (no double messages). Typing is human-paced; there are no evasion tricks.
"""
from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass

from playwright.async_api import Page

from trans_scout.collectors.base import pause
from trans_scout.collectors.facebook import check_blocked

log = logging.getLogger(__name__)
INBOX = "https://www.facebook.com/marketplace/inbox/"
GONE = ("listing is no longer available", "this item has been sold", "this listing has been removed",
        "content isn't available")


@dataclass(frozen=True)
class SendResult:
    status: str                    # sent | unverified | already_contacted | gone | no_box
    seller_name: str | None = None
    seller_key: str | None = None
    thread_url: str | None = None


@dataclass(frozen=True)
class InboxRow:
    name: str
    title: str
    snippet: str
    unread: bool


async def _open(page: Page, url: str) -> str:
    await page.goto(url, wait_until="domcontentloaded")
    await page.wait_for_timeout(random.randint(6000, 9000))
    text = await page.evaluate("() => document.body.innerText || ''")
    check_blocked(text, page.url)
    return text


async def _type(page: Page, locator, text: str) -> None:  # noqa: ANN001 (playwright Locator)
    await locator.click()
    await locator.fill("")
    await locator.press_sequentially(text, delay=random.randint(45, 110))
    await page.wait_for_timeout(random.randint(600, 1500))


def seller_key_from(html_hrefs: list[str]) -> str | None:
    for h in html_hrefs:
        m = re.search(r"/marketplace/profile/(\d+)", h or "")
        if m:
            return m.group(1)
    return None


async def send_opener(page: Page, url: str, text: str, *, seller_used) -> SendResult:  # noqa: ANN001
    """seller_used(key) -> bool: one conversation per seller."""
    body = await _open(page, url)
    if any(g in body.lower() for g in GONE):
        return SendResult("gone")
    hrefs = await page.evaluate("() => [...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href'))")
    key = seller_key_from(hrefs)
    if key and seller_used(key):
        return SendResult("already_contacted", seller_key=key)
    if await page.locator('[aria-label="Message again"]:visible').count():
        return SendResult("already_contacted", seller_key=key)
    box = page.locator("textarea:visible").first
    send = page.locator('[aria-label^="Send message to"]:visible').first
    if not await box.count() or not await send.count():
        return SendResult("no_box", seller_key=key)
    label = await send.get_attribute("aria-label") or ""
    name = label.replace("Send message to", "").strip() or None
    await _type(page, box, text)
    await send.click()
    await page.wait_for_timeout(random.randint(5000, 8000))
    check_blocked(await page.evaluate("() => document.body.innerText || ''"), page.url)
    ok = await page.locator('[aria-label="Message again"]:visible').count() or not await page.locator(
        "textarea:visible").count()
    return SendResult("sent" if ok else "unverified", seller_name=name, seller_key=key)


ROWS_JS = r"""() => {
  // Buying tab rows read: seller name / "· listing title" / last message / time
  const main = document.querySelector('[role=main]') || document.body;
  const out = [], seen = new Set();
  for (const el of main.querySelectorAll('div, a')) {
    const L = (el.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    const i = L.findIndex(s => s.startsWith('· '));
    if (i < 1 || L.length > 6 || !el.querySelector('img, image, svg')) continue;
    const up = el.parentElement;
    if (up && main.contains(up) && (up.innerText || '') === (el.innerText || '')) continue;   // keep the outermost
    const key = L[i - 1] + '|' + L[i];
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({name: L[i - 1], title: L[i].slice(2), snippet: L[i + 1] || ''});
  }
  return out;
}"""


def parse_row(name: str, title: str, snippet: str) -> InboxRow | None:
    name, title = name.strip(), title.strip().lstrip("· ").strip()
    if not name or not title:
        return None
    return InboxRow(name, title, snippet.strip(), unread=False)


async def read_inbox(page: Page) -> list[InboxRow]:
    """Marketplace inbox, Buying tab (our offers live there)."""
    await _open(page, INBOX.rstrip("/") + "?targetTab=BUYER")
    rows = await page.evaluate(ROWS_JS)
    return [r for r in (parse_row(x["name"], x["title"], x["snippet"]) for x in rows) if r]


def matches(row: InboxRow, listing_title: str, seller_name: str | None) -> bool:
    t, lt = row.title.lower().rstrip("…. "), listing_title.lower()
    if not t or not (lt.startswith(t) or t.startswith(lt) or t in lt):
        return False
    return not seller_name or seller_name.lower().startswith(row.name.lower().split()[0])


SYSTEM = ("is waiting for your response", "sent you a message about", "you can now rate", "marked as sold",
          "changed the price", "started this chat", "replied to your")


def seller_text(row: InboxRow) -> str | None:
    """The seller's latest message from the inbox preview, or None if the last message is ours or a system note.
    Returns "" when the preview is cut off (the user should read it in Messenger)."""
    snip = row.snippet.strip()
    if not snip or snip.startswith("You:") or snip.startswith("You sent"):
        return None
    if any(p in snip.lower() for p in SYSTEM):
        return None
    first = row.name.split()[0] if row.name else ""
    if first and snip.startswith(first + ":"):
        snip = snip[len(first) + 1:].strip()
    if snip.endswith("…") or snip.endswith("..."):
        return ""
    return snip


async def _open_chat(page: Page, row: InboxRow):  # noqa: ANN202 (playwright Locator)
    """Click the inbox row: Facebook opens a chat popup with a 'Write to <name>' box."""
    await page.get_by_text(row.title).first.click()
    await page.wait_for_timeout(random.randint(5000, 8000))
    check_blocked(await page.evaluate("() => document.body.innerText || ''"), page.url)
    box = page.locator('[role=textbox][contenteditable=true][aria-label^="Write to"]:visible').first
    return box if await box.count() else None


async def send_in_chat(page: Page, row: InboxRow, text: str) -> SendResult:
    """Reply in an existing chat, found through the Marketplace inbox. Verified by re-reading the inbox."""
    box = await _open_chat(page, row)
    if box is None:
        return SendResult("no_box")
    await box.click()
    await box.press_sequentially(text, delay=random.randint(45, 110))
    await page.wait_for_timeout(random.randint(600, 1500))
    await box.press("Enter")
    await pause(4, 7)
    check_blocked(await page.evaluate("() => document.body.innerText || ''"), page.url)
    for r in await read_inbox(page):
        if r.title == row.title and r.name == row.name:
            ok = r.snippet.startswith("You:") and text[:20] in r.snippet
            return SendResult("sent" if ok else "unverified")
    return SendResult("unverified")
