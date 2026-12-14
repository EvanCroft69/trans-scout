"""SQLite storage. Repository functions only; callers never write SQL."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from trans_scout.config import DATA_DIR
from trans_scout.models import Analysis, Listing, Valuation

DB_PATH = DATA_DIR / "scout.db"

STAGES = ("lead", "offered", "negotiating", "bought", "repairing", "listed", "sold",
          "passed", "lost", "cold")

_MIGRATIONS = [
    # v1
    """
    CREATE TABLE listings (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL,
        source_id TEXT NOT NULL,
        url TEXT NOT NULL,
        title TEXT NOT NULL,
        price INTEGER,
        year INTEGER, make TEXT, model TEXT, trim TEXT, mileage INTEGER,
        location TEXT, lat REAL, lon REAL,
        description TEXT, photos TEXT, seller_type TEXT, title_status TEXT, engine TEXT,
        posted_at TEXT,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        price_history TEXT NOT NULL DEFAULT '[]',
        active INTEGER NOT NULL DEFAULT 1,
        removed_at TEXT,
        fitment TEXT,
        analysis TEXT, analysis_version TEXT, analyzed_at TEXT,
        valuation TEXT,
        road_miles REAL,
        is_target INTEGER NOT NULL DEFAULT 0,
        UNIQUE(source, source_id)
    );
    CREATE INDEX idx_listings_model_year ON listings(model, year);
    CREATE INDEX idx_listings_target ON listings(is_target, active);

    CREATE TABLE deals (
        listing_id INTEGER PRIMARY KEY REFERENCES listings(id),
        stage TEXT NOT NULL DEFAULT 'lead',
        notes TEXT NOT NULL DEFAULT '',
        buy_price INTEGER, repair_actual INTEGER, other_costs INTEGER,
        list_price INTEGER, sale_price INTEGER,
        stage_history TEXT NOT NULL DEFAULT '[]',
        updated_at TEXT NOT NULL
    );
    """,
    # v2
    """
    CREATE TABLE geocache (
        place TEXT PRIMARY KEY,
        lat REAL, lon REAL,
        looked_up TEXT NOT NULL
    );
    """,
    # v3
    """
    ALTER TABLE listings ADD COLUMN notified_at TEXT;
    """,
    # v4
    """
    CREATE TABLE scans (
        id INTEGER PRIMARY KEY,
        site TEXT NOT NULL,
        finished_at TEXT NOT NULL,
        run_stats TEXT NOT NULL,
        market TEXT NOT NULL
    );
    """,
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Each migration and its version bump commit together; BEGIN IMMEDIATE serializes concurrent starts."""
    if conn.execute("PRAGMA user_version").fetchone()[0] >= len(_MIGRATIONS):
        return
    conn.commit()
    old_level = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(_MIGRATIONS[version:], start=version + 1):
            for stmt in (x.strip() for x in sql.split(";")):
                if stmt:
                    conn.execute(stmt)
            conn.execute(f"PRAGMA user_version={int(i)}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.isolation_level = old_level


@contextmanager
def session(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---------------- listings ----------------
def upsert_listing(conn: sqlite3.Connection, listing: Listing) -> tuple[int, bool]:
    """Insert or refresh a listing. Returns (id, is_new). Tracks price changes."""
    ts = now()
    row = conn.execute("SELECT id, price, price_history FROM listings WHERE source=? AND source_id=?",
                       (listing.source.value, listing.source_id)).fetchone()
    data = asdict(listing)
    data["source"] = listing.source.value
    data["photos"] = json.dumps(list(listing.photos))
    if row is None:
        cols = [k for k in data]
        conn.execute(
            f"INSERT INTO listings ({','.join(cols)}, first_seen, last_seen, price_history) "
            f"VALUES ({','.join('?' * len(cols))}, ?, ?, ?)",
            [data[c] for c in cols] + [ts, ts, json.dumps([[ts, listing.price]])],
        )
        return conn.execute("SELECT last_insert_rowid()").fetchone()[0], True

    history = json.loads(row["price_history"])
    price_changed = listing.price is not None and listing.price != row["price"]
    if price_changed:
        history = history + [[ts, listing.price]]
    # Keep richer data from earlier detail fetches when the search card has less.
    updates = {k: v for k, v in data.items() if v not in (None, "", "[]") and k not in ("source", "source_id")}
    sets = ", ".join(f"{k}=?" for k in updates)
    conn.execute(
        f"UPDATE listings SET {sets}, last_seen=?, active=1, removed_at=NULL, price_history=? WHERE id=?",
        [*updates.values(), ts, json.dumps(history), row["id"]],
    )
    if price_changed:  # a price drop can turn a lead hot; allow a new alert
        conn.execute("UPDATE listings SET notified_at=NULL WHERE id=?", (row["id"],))
    return row["id"], False


def mark_removed(conn: sqlite3.Connection, source: str, seen_ids: set[str], *, scope_ids: set[str]) -> int:
    """Listings in scope that were not seen this run are marked removed (a stand-in for 'sold')."""
    missing = scope_ids - seen_ids
    for sid in missing:
        conn.execute("UPDATE listings SET active=0, removed_at=? WHERE source=? AND source_id=? AND active=1",
                     (now(), source, sid))
    return len(missing)


def known_price(conn: sqlite3.Connection, source: str, source_id: str) -> int | None:
    """Stored price for a listing, or None if never seen. A stored listing without a price returns -1."""
    row = conn.execute("SELECT price, description FROM listings WHERE source=? AND source_id=?",
                       (source, source_id)).fetchone()
    if row is None or not row["description"]:
        return None  # never seen, or detail page not read yet: fetch it
    return row["price"] if row["price"] is not None else -1


def expire_stale(conn: sqlite3.Connection, source: str, days: int = 7) -> int:
    """Listings not seen for `days` are treated as gone (sold or removed)."""
    cur = conn.execute(
        "UPDATE listings SET active=0, removed_at=? WHERE source=? AND active=1 "
        "AND datetime(last_seen) < datetime('now', ?)", (now(), source, f"-{days} days"))
    return cur.rowcount


def needs_analysis(conn: sqlite3.Connection, version: str, limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM listings WHERE active=1 AND description IS NOT NULL AND description != '' "
        "AND (analysis_version IS NULL OR "
        "(analysis_version != ? AND analysis_version != 'skipped')) "
        "ORDER BY first_seen DESC LIMIT ?", (version, limit)).fetchall()


def set_model(conn: sqlite3.Connection, listing_id: int, model: str | None) -> None:
    """Store the normalized model name so comps can be matched."""
    conn.execute("UPDATE listings SET model=? WHERE id=?", (model, listing_id))


def save_analysis(conn: sqlite3.Connection, listing_id: int, analysis: Analysis, version: str,
                  fitment: dict | None) -> None:
    payload = asdict(analysis)
    payload["trans_failure"] = analysis.trans_failure.value
    payload["afm_failure"] = analysis.afm_failure.value
    conn.execute("UPDATE listings SET analysis=?, analysis_version=?, analyzed_at=?, fitment=? WHERE id=?",
                 (json.dumps(payload), version, now(), json.dumps(fitment) if fitment else None, listing_id))


def save_valuation(conn: sqlite3.Connection, listing_id: int, valuation: Valuation | None,
                   road_miles: float | None, is_target: bool) -> None:
    payload = None
    if valuation is not None:
        payload = asdict(valuation)
        payload["viable"] = valuation.viable
    conn.execute("UPDATE listings SET valuation=?, road_miles=?, is_target=? WHERE id=?",
                 (json.dumps(payload) if payload else None, road_miles, int(is_target), listing_id))
    if is_target:
        conn.execute("INSERT OR IGNORE INTO deals (listing_id, stage, stage_history, updated_at) "
                     "VALUES (?, 'lead', ?, ?)", (listing_id, json.dumps([["lead", now()]]), now()))


def running_comps(conn: sqlite3.Connection, model: str) -> list[dict[str, Any]]:
    """Private-party listings of this model that the AI found NOT failed."""
    rows = conn.execute(
        "SELECT year, model, mileage, price FROM listings WHERE model=? AND price > 1000 "
        "AND description IS NOT NULL AND description != '' "
        "AND datetime(last_seen) > datetime('now', '-60 days') "
        "AND (seller_type IS NULL OR seller_type != 'dealer') AND analysis IS NOT NULL "
        "AND json_extract(analysis,'$.trans_failure')='no' AND json_extract(analysis,'$.afm_failure')='no' "
        "AND json_extract(analysis,'$.engine_damage')=0",
        (model,)).fetchall()
    return [dict(r) for r in rows]


# ---------------- deals ----------------
def set_stage(conn: sqlite3.Connection, listing_id: int, stage: str, **fields: Any) -> None:
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    allowed = {"notes", "buy_price", "repair_actual", "other_costs", "list_price", "sale_price"}
    bad = set(fields) - allowed
    if bad:
        raise ValueError(f"unknown fields {bad}")
    row = conn.execute("SELECT stage_history FROM deals WHERE listing_id=?", (listing_id,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO deals (listing_id, stage, stage_history, updated_at) VALUES (?,?,?,?)",
                     (listing_id, stage, json.dumps([[stage, now()]]), now()))
    else:
        history = json.loads(row["stage_history"])
        if not history or history[-1][0] != stage:
            history = history + [[stage, now()]]
        conn.execute("UPDATE deals SET stage=?, stage_history=?, updated_at=? WHERE listing_id=?",
                     (stage, json.dumps(history), now(), listing_id))
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE deals SET {sets} WHERE listing_id=?", [*fields.values(), listing_id])


def leads(conn: sqlite3.Connection, *, stages: tuple[str, ...] = ("lead", "offered", "negotiating"),
          source: str | None = None) -> list[sqlite3.Row]:
    q = ("SELECT l.*, d.stage, d.notes, d.buy_price, d.sale_price FROM listings l JOIN deals d ON d.listing_id=l.id "
         f"WHERE d.stage IN ({','.join('?' * len(stages))})")
    args: list[Any] = list(stages)
    if source:
        q += " AND l.source=?"
        args.append(source)
    return conn.execute(q, args).fetchall()


def get_listing(conn: sqlite3.Connection, listing_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT l.*, d.stage, d.notes, d.buy_price, d.repair_actual, d.other_costs, d.list_price, "
                        "d.sale_price, d.stage_history FROM listings l LEFT JOIN deals d ON d.listing_id=l.id "
                        "WHERE l.id=?", (listing_id,)).fetchone()


# ---------------- geocache ----------------
def geocache_get(conn: sqlite3.Connection, place: str) -> tuple[float | None, float | None] | None:
    row = conn.execute("SELECT lat, lon FROM geocache WHERE place=?", (place.lower(),)).fetchone()
    return (row["lat"], row["lon"]) if row else None


def geocache_put(conn: sqlite3.Connection, place: str, lat: float | None, lon: float | None) -> None:
    conn.execute("INSERT OR REPLACE INTO geocache (place, lat, lon, looked_up) VALUES (?,?,?,?)",
                 (place.lower(), lat, lon, now()))


def set_coords(conn: sqlite3.Connection, listing_id: int, lat: float, lon: float) -> None:
    conn.execute("UPDATE listings SET lat=?, lon=? WHERE id=?", (lat, lon, listing_id))


# ---------------- goals ----------------
def goal_stats(conn: sqlite3.Connection, month: str) -> dict[str, Any]:
    """Profit and funnel numbers for a month ('YYYY-MM'). Profit counts deals sold in that month."""
    sold = conn.execute(
        "SELECT d.sale_price, d.buy_price, d.repair_actual, d.other_costs, d.stage_history FROM deals d "
        "WHERE d.stage='sold'").fetchall()
    profit, flips, days = 0, 0, []
    for r in sold:
        hist = json.loads(r["stage_history"])
        sold_at = next((t for s, t in reversed(hist) if s == "sold"), "")
        if not sold_at.startswith(month):
            continue
        flips += 1
        profit += (r["sale_price"] or 0) - (r["buy_price"] or 0) - (r["repair_actual"] or 0) - (r["other_costs"] or 0)
        bought_at = next((t for s, t in hist if s == "bought"), None)
        if bought_at:
            days.append((datetime.fromisoformat(sold_at) - datetime.fromisoformat(bought_at)).days)
    owned = conn.execute("SELECT COALESCE(SUM(buy_price),0) + COALESCE(SUM(repair_actual),0) AS cash, COUNT(*) AS n "
                         "FROM deals WHERE stage IN ('bought','repairing','listed')").fetchone()
    funnel = {s: conn.execute("SELECT COUNT(*) FROM deals WHERE stage=?", (s,)).fetchone()[0] for s in STAGES}
    found = conn.execute("SELECT COUNT(*) FROM listings WHERE first_seen LIKE ?", (f"{month}%",)).fetchone()[0]
    return {"profit": profit, "flips": flips, "avg_days": round(sum(days) / len(days)) if days else None,
            "in_progress": owned["n"], "cash_tied": owned["cash"], "funnel": funnel, "found": found}


def unnotified_targets(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM listings WHERE is_target=1 AND active=1 AND notified_at IS NULL").fetchall()


def mark_notified(conn: sqlite3.Connection, listing_id: int) -> None:
    conn.execute("UPDATE listings SET notified_at=? WHERE id=?", (now(), listing_id))


# ---------------- scans / market ----------------
def market_rows(conn: sqlite3.Connection, source: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, title, year, price, mileage, active, first_seen, last_seen, removed_at, description, "
        "analysis, is_target, road_miles FROM listings WHERE source=?", (source,)).fetchall()


def save_scan(conn: sqlite3.Connection, site: str, run_stats: dict, market: dict) -> None:
    conn.execute("INSERT INTO scans (site, finished_at, run_stats, market) VALUES (?,?,?,?)",
                 (site, now(), json.dumps(run_stats), json.dumps(market)))


def recent_scans(conn: sqlite3.Connection, limit: int = 30) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM scans ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def market_comp_rows(conn: sqlite3.Connection, source: str | None = None, days: int = 60) -> list[sqlite3.Row]:
    """Every priced listing seen recently: the raw material for realistic market values."""
    q = ("SELECT title, model, year, mileage, price FROM listings WHERE price > 0 "
         "AND datetime(last_seen) > datetime('now', ?)")
    args: list[Any] = [f"-{days} days"]
    if source:
        q += " AND source=?"
        args.append(source)
    return conn.execute(q, args).fetchall()
