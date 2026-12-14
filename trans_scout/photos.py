"""Local copies of listing photos. Facebook's image links expire within days, so the first few photos of
every listing the bot reads are saved while the links are fresh, and the app serves the saved copies."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import urlparse

import httpx

from trans_scout.config import DATA_DIR

log = logging.getLogger(__name__)
PHOTO_DIR = DATA_DIR / "photos"
KEEP = 4
# Only image hosts of the sites we scrape: listing data is untrusted, so no arbitrary URLs get fetched.
ALLOWED_HOSTS = ("fbcdn.net", "ksl.com", "kslcdn.com", "copart.com")
MAX_BYTES = 5_000_000


# Facebook puts a generic placeholder (a ring of purple ovals) first on many listings; it isn't the vehicle.
_PLACEHOLDER = re.compile(r"/m1/v/t0\.\d+-\d+/")


def real(urls) -> list[str]:
    """Photo URLs of the vehicle itself, placeholders removed."""
    return [u for u in (urls or []) if isinstance(u, str) and not _PLACEHOLDER.search(u)]


def path(listing_id: int, n: int) -> Path:
    return PHOTO_DIR / f"{int(listing_id)}_{int(n)}.jpg"


def allowed(url: str) -> bool:
    u = urlparse(url)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)


def fetch(url: str) -> bytes | None:
    if not allowed(url):
        return None
    try:
        r = httpx.get(url, timeout=15, follow_redirects=False)
    except httpx.HTTPError as exc:
        log.info("photo fetch failed: %s", exc)
        return None
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) > MAX_BYTES:
        return None
    return r.content


def cache(listing_id: int, urls: list[str] | tuple[str, ...], keep: int = KEEP) -> int:
    """Save the first `keep` photos that aren't saved yet. Returns how many are on disk."""
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    have = 0
    for n, url in enumerate(real(urls)[:keep]):
        p = path(listing_id, n)
        if p.exists():
            have += 1
            continue
        data = fetch(url)
        if data:
            p.write_bytes(data)
            have += 1
    return have


def get(listing_id: int, n: int, urls: list[str]) -> Path | None:
    """Saved copy, fetching it now if the link still works."""
    p = path(listing_id, n)
    if p.exists():
        return p
    urls = real(urls)
    if 0 <= n < min(len(urls), KEEP) and (data := fetch(urls[n])):
        PHOTO_DIR.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p
    return None
