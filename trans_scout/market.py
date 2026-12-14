"""Whole-market snapshot for one source: every in-scope listing grouped by platform and model."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from trans_scout.analysis.fitment import normalize_model, table
from trans_scout.pricing.comps import percentile
from trans_scout.storage import db


def _recent(ts: str | None, since: datetime) -> bool:
    return bool(ts) and datetime.fromisoformat(ts) >= since


def snapshot(conn: sqlite3.Connection, source: str, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    day, week = now - timedelta(days=1), now - timedelta(days=7)
    groups: dict[tuple[str, str], dict[str, Any]] = defaultdict(lambda: {
        "active": 0, "new_24h": 0, "gone_7d": 0, "read": 0, "failed": 0, "leads": 0, "prices": []})
    for r in db.market_rows(conn, source):
        model = normalize_model(r["title"])
        fit = table().lookup(model, r["year"], None) if model else None
        if fit is None:
            continue
        g = groups[(fit.platform, model)]
        if r["active"]:
            g["active"] += 1
            if r["price"]:
                g["prices"].append(r["price"])
            if r["description"]:
                g["read"] += 1
            a = json.loads(r["analysis"] or "{}")
            if a.get("trans_failure") in ("yes", "maybe") or a.get("afm_failure") in ("yes", "maybe"):
                g["failed"] += 1
            g["leads"] += bool(r["is_target"])
        g["new_24h"] += _recent(r["first_seen"], day)
        g["gone_7d"] += (not r["active"]) and _recent(r["removed_at"], week)

    rows = []
    for (platform, model), g in sorted(groups.items()):
        prices = g.pop("prices")
        rows.append({"platform": platform, "model": model, **g,
                     "p10": round(percentile(prices, 10)) if prices else None,
                     "median": round(percentile(prices, 50)) if prices else None})
    totals = {k: sum(r[k] for r in rows) for k in ("active", "new_24h", "gone_7d", "read", "failed", "leads")}
    return {"at": now.isoformat(timespec="seconds"), "source": source, "totals": totals, "rows": rows}
