"""City, ST -> coordinates via OpenStreetMap Nominatim, cached forever in SQLite.

Only place names (e.g. "Lindon, UT") are sent. Nominatim policy: max 1 request/second,
an identifying User-Agent, and caching, which is why every lookup is stored.
"""
from __future__ import annotations

import logging
import sqlite3
import time

import httpx

from trans_scout.storage import db

log = logging.getLogger(__name__)
URL = "https://nominatim.openstreetmap.org/search"
HEADERS = {"User-Agent": "trans-scout/0.1 (personal vehicle search tool)"}
_last_call = 0.0


def coords(conn: sqlite3.Connection, place: str | None) -> tuple[float, float] | None:
    if not place:
        return None
    cached = db.geocache_get(conn, place)
    if cached is not None:
        return cached if cached[0] is not None else None
    global _last_call
    wait = 1.1 - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.monotonic()
    try:
        r = httpx.get(URL, params={"q": f"{place}, USA", "format": "json", "limit": 1},
                      headers=HEADERS, timeout=15)
        r.raise_for_status()
        hits = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("geocode failed for %r: %s", place, exc)
        return None          # not cached: retried next run
    lat, lon = (float(hits[0]["lat"]), float(hits[0]["lon"])) if hits else (None, None)
    db.geocache_put(conn, place, lat, lon)
    return (lat, lon) if lat is not None else None
