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
    # v5: tuning data. Every scan, search, card decision and listing read is kept so the search plan,
    # deal filter and resale model can be optimized from real outcomes later (see trans_scout/report.py).
    """
    CREATE TABLE scan_runs (
        id INTEGER PRIMARY KEY,
        site TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL DEFAULT 'running',     -- running | ok | blocked | error
        code_rev TEXT,
        settings TEXT NOT NULL,                     -- deal_filter + market_value + valuation at scan time
        stats TEXT
    );
    CREATE TABLE search_log (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES scan_runs(id),
        kind TEXT NOT NULL, target TEXT NOT NULL,
        min_year INTEGER, max_year INTEGER, min_price INTEGER, max_price INTEGER, sort TEXT,
        url TEXT NOT NULL, seconds REAL, cards INTEGER NOT NULL, in_scope INTEGER NOT NULL,
        new_listings INTEGER, error TEXT
    );
    CREATE TABLE search_hits (
        search_id INTEGER NOT NULL REFERENCES search_log(id),
        source_id TEXT NOT NULL, position INTEGER NOT NULL, price INTEGER, in_scope INTEGER NOT NULL,
        PRIMARY KEY (search_id, source_id)
    );
    CREATE TABLE card_log (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES scan_runs(id),
        listing_id INTEGER NOT NULL REFERENCES listings(id),
        price INTEGER, year INTEGER, model TEXT, fixed_value INTEGER, comps INTEGER, ratio REAL,
        profit_at_ask INTEGER, road_miles REAL, decision TEXT NOT NULL, reason TEXT NOT NULL,
        picked INTEGER NOT NULL DEFAULT 0, pick_rank INTEGER
    );
    CREATE TABLE read_log (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES scan_runs(id),
        listing_id INTEGER NOT NULL REFERENCES listings(id),
        read_at TEXT NOT NULL, ok INTEGER NOT NULL, desc_chars INTEGER, photos INTEGER,
        general_category INTEGER, trans_failure TEXT, afm_failure TEXT, is_parts INTEGER,
        already_fixed INTEGER, grade TEXT, is_target INTEGER, fast_sale INTEGER, target INTEGER,
        walk_away INTEGER, summary TEXT
    );
    CREATE INDEX card_log_run ON card_log(run_id);
    CREATE INDEX card_log_listing ON card_log(listing_id);
    CREATE INDEX read_log_listing ON read_log(listing_id);
    """,
    # v6: Copart (view + watchlist only)
    """
    CREATE TABLE copart_lots (
        lot INTEGER PRIMARY KEY,
        data TEXT NOT NULL,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
        road_miles REAL, in_scope INTEGER, fitment TEXT,
        watch INTEGER NOT NULL DEFAULT 0, reason TEXT, signal TEXT,
        fast_sale INTEGER, repair INTEGER, transport INTEGER, max_bid INTEGER, profit_at_current INTEGER,
        watchlisted_at TEXT, watch_error TEXT
    );
    CREATE TABLE copart_log (
        run_id INTEGER NOT NULL REFERENCES scan_runs(id), lot INTEGER NOT NULL,
        current_bid INTEGER, sale_status TEXT, watch INTEGER NOT NULL, reason TEXT, max_bid INTEGER,
        PRIMARY KEY (run_id, lot)
    );
    """,
    # v7: messaging / negotiation (one conversation per listing; outbox needs approval in approve_mode)
    """
    CREATE TABLE conversations (
        id INTEGER PRIMARY KEY,
        listing_id INTEGER NOT NULL UNIQUE REFERENCES listings(id),
        source TEXT NOT NULL,
        seller_name TEXT, seller_key TEXT,
        thread_url TEXT, inbox_snippet TEXT,
        status TEXT NOT NULL,
        ladder TEXT NOT NULL,
        last_offer INTEGER NOT NULL,
        counters_used INTEGER NOT NULL DEFAULT 0,
        asking_at_last_msg INTEGER,
        seller_price INTEGER, agreed_price INTEGER,
        followups_sent INTEGER NOT NULL DEFAULT 0,
        stands_sent INTEGER NOT NULL DEFAULT 0, drop_sent INTEGER NOT NULL DEFAULT 0,
        last_out_at TEXT, last_in_at TEXT,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_conv_status ON conversations(status);
    CREATE INDEX idx_conv_seller ON conversations(seller_key);
    CREATE TABLE messages (
        id INTEGER PRIMARY KEY,
        conversation_id INTEGER NOT NULL REFERENCES conversations(id),
        direction TEXT NOT NULL,
        kind TEXT NOT NULL,
        text TEXT NOT NULL,
        price INTEGER, variant INTEGER,
        status TEXT NOT NULL,
        intent TEXT, error TEXT,
        created_at TEXT NOT NULL, approved_at TEXT, sent_at TEXT
    );
    CREATE INDEX idx_msg_status ON messages(status);
    CREATE TABLE msg_page_log (
        id INTEGER PRIMARY KEY,
        site TEXT NOT NULL, kind TEXT NOT NULL, at TEXT NOT NULL, note TEXT
    )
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


def needs_analysis(conn: sqlite3.Connection, version: str | tuple[str, ...], limit: int = 50) -> list[sqlite3.Row]:
    """Listings with a description not yet read by any current reader version."""
    versions = (version,) if isinstance(version, str) else tuple(version)
    marks = ",".join("?" * len(versions))
    return conn.execute(
        "SELECT * FROM listings WHERE active=1 AND description IS NOT NULL AND description != '' "
        f"AND (analysis_version IS NULL OR analysis_version NOT IN ({marks}, 'skipped')) "
        "ORDER BY first_seen DESC LIMIT ?", (*versions, limit)).fetchall()


def set_verification(conn: sqlite3.Connection, listing_id: int, passed: bool, notes: tuple[str, ...]) -> None:
    """Record the strict second read inside the stored analysis."""
    conn.execute("UPDATE listings SET analysis=json_set(analysis, '$.verified', json(?), '$.verify_notes', json(?)) "
                 "WHERE id=?", ("true" if passed else "false", json.dumps(list(notes)), listing_id))


def reset_verification(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE listings SET analysis=json_remove(analysis, '$.verified', '$.verify_notes') "
                 "WHERE is_target=1 AND active=1")


def unverified_targets(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM listings WHERE is_target=1 AND active=1 "
                        "AND json_extract(analysis,'$.verified') IS NULL").fetchall()


def set_model(conn: sqlite3.Connection, listing_id: int, model: str | None) -> None:
    """Store the normalized model name so comps can be matched."""
    conn.execute("UPDATE listings SET model=? WHERE id=?", (model, listing_id))


def save_analysis(conn: sqlite3.Connection, listing_id: int, analysis: Analysis, version: str,
                  fitment: dict | None, is_parts: bool = False) -> None:
    payload = asdict(analysis)
    payload["is_parts"] = is_parts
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
    """Leads ready for a phone alert: only ones the strict second read confirmed. Unconfirmed leads stay in the app."""
    return conn.execute("SELECT * FROM listings WHERE is_target=1 AND active=1 AND notified_at IS NULL "
                        "AND json_extract(analysis, '$.verified') = 1").fetchall()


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
    """Priced listings that represent the running-truck market. Cheapest-first deal searches would bias this
    low (they are mostly broken trucks), so once market searches have been recorded only listings seen in a
    'market' search count. Listings the AI found failed are excluded either way."""
    q = ("SELECT title, model, year, mileage, price, active, "
         "julianday(last_seen) - julianday(first_seen) AS days_seen FROM listings WHERE price > 0 "
         "AND datetime(last_seen) > datetime('now', ?) "
         "AND lower(title) NOT LIKE '%diesel%' AND lower(title) NOT LIKE '%duramax%' "
         "AND coalesce(json_extract(analysis, '$.trans_failure'), 'no') NOT IN ('yes', 'maybe') "
         "AND coalesce(json_extract(analysis, '$.afm_failure'), 'no') NOT IN ('yes', 'maybe') "
         "AND coalesce(json_array_length(json_extract(analysis, '$.failures')), 0) = 0")
    args: list[Any] = [f"-{days} days"]
    if conn.execute("SELECT 1 FROM search_log WHERE kind='market' LIMIT 1").fetchone():
        q += (" AND (source != 'facebook' OR source_id IN (SELECT h.source_id FROM search_hits h "
              "JOIN search_log s ON s.id = h.search_id WHERE s.kind = 'market'))")
    if source:
        q += " AND source=?"
        args.append(source)
    return conn.execute(q, args).fetchall()


# ---------------- tuning data ----------------
def start_run(conn: sqlite3.Connection, site: str, code_rev: str | None, settings_json: str) -> int:
    cur = conn.execute("INSERT INTO scan_runs (site, started_at, code_rev, settings) VALUES (?,?,?,?)",
                       (site, now(), code_rev, settings_json))
    return int(cur.lastrowid)


def finish_run(conn: sqlite3.Connection, run_id: int, status: str, stats: dict) -> None:
    conn.execute("UPDATE scan_runs SET finished_at=?, status=?, stats=? WHERE id=?",
                 (now(), status, json.dumps(stats), run_id))


def log_search(conn: sqlite3.Connection, run_id: int, s: dict, hits: list[tuple[str, int | None, bool]],
               seconds: float, error: str | None) -> int:
    known = {r[0] for r in conn.execute("SELECT source_id FROM listings WHERE source='facebook'")} if hits else set()
    cur = conn.execute(
        "INSERT INTO search_log (run_id, kind, target, min_year, max_year, min_price, max_price, sort, url, seconds,"
        " cards, in_scope, new_listings, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, s["kind"], s["target"], s["min_year"], s["max_year"], s["min_price"], s["max_price"], s["sort"],
         s["url"], round(seconds, 1), len(hits), sum(h[2] for h in hits),
         sum(1 for h in hits if h[2] and h[0] not in known), error))
    sid = int(cur.lastrowid)
    conn.executemany("INSERT OR IGNORE INTO search_hits (search_id, source_id, position, price, in_scope) VALUES (?,?,?,?,?)",
                     [(sid, h[0], i, h[1], int(h[2])) for i, h in enumerate(hits)])
    return sid


def log_card(conn: sqlite3.Connection, run_id: int, listing_id: int, **f: Any) -> int:
    cols = ["run_id", "listing_id", *f]
    cur = conn.execute(f"INSERT INTO card_log ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                       (run_id, listing_id, *f.values()))
    return int(cur.lastrowid)


def problem_search_ids(conn: sqlite3.Connection, run_id: int) -> set[str]:
    """Source ids a general (problem-keyword) search returned during this run."""
    return {r[0] for r in conn.execute(
        "SELECT DISTINCT h.source_id FROM search_hits h JOIN search_log s ON s.id = h.search_id "
        "WHERE s.run_id = ? AND s.kind = 'general'", (run_id,))}


def mark_picked(conn: sqlite3.Connection, card_log_id: int, rank: int) -> None:
    conn.execute("UPDATE card_log SET picked=1, pick_rank=? WHERE id=?", (rank, card_log_id))


def log_read(conn: sqlite3.Connection, run_id: int, listing_id: int) -> None:
    """Snapshot what reading this listing produced (after analysis + valuation)."""
    r = get_listing(conn, listing_id)
    a = json.loads(r["analysis"] or "{}")
    v = json.loads(r["valuation"] or "{}") if r["valuation"] else {}
    desc = r["description"] or ""
    conn.execute(
        "INSERT INTO read_log (run_id, listing_id, read_at, ok, desc_chars, photos, general_category, trans_failure,"
        " afm_failure, is_parts, already_fixed, grade, is_target, fast_sale, target, walk_away, summary)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, listing_id, now(), int(bool(desc)), len(desc), len(json.loads(r["photos"] or "[]")),
         int(desc.startswith("[Posted in Marketplace's general category")), a.get("trans_failure"),
         a.get("afm_failure"), int(r["analysis_version"] == "skipped" or bool(a.get("is_parts"))),
         int(bool(a.get("already_fixed"))), a.get("grade"), r["is_target"], v.get("fast_sale"),
         v.get("target"), v.get("walk_away"), (a.get("summary") or "")[:300]))


# ---------------- copart ----------------
def upsert_copart(conn: sqlite3.Connection, run_id: int, lot: Any, miles: float | None, in_scope: bool,
                  fitment: dict | None, d: Any) -> None:
    ts = now()
    conn.execute(
        """INSERT INTO copart_lots (lot, data, first_seen, last_seen, active, road_miles, in_scope, fitment, watch,
               reason, signal, fast_sale, repair, transport, max_bid, profit_at_current)
           VALUES (?,?,?,?,1,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(lot) DO UPDATE SET data=excluded.data, last_seen=excluded.last_seen, active=1,
               road_miles=excluded.road_miles, in_scope=excluded.in_scope, fitment=excluded.fitment,
               watch=excluded.watch, reason=excluded.reason, signal=excluded.signal, fast_sale=excluded.fast_sale,
               repair=excluded.repair, transport=excluded.transport, max_bid=excluded.max_bid,
               profit_at_current=excluded.profit_at_current""",
        (lot.lot, json.dumps(lot.__dict__), ts, ts, miles, int(in_scope), json.dumps(fitment) if fitment else None,
         int(d.watch), d.reason, d.signal, d.fast_sale, d.repair, d.transport, d.max_bid, d.profit_at_current))
    conn.execute("INSERT OR REPLACE INTO copart_log VALUES (?,?,?,?,?,?,?)",
                 (run_id, lot.lot, lot.current_bid, lot.sale_status, int(d.watch), d.reason, d.max_bid))


def expire_copart(conn: sqlite3.Connection, seen: list[int]) -> None:
    if seen:
        conn.execute(f"UPDATE copart_lots SET active=0 WHERE lot NOT IN ({','.join('?' * len(seen))})", seen)


def copart_unnotified(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Qualifying lots not pushed to the phone yet (watchlisted_at is reused as 'notified at')."""
    return conn.execute("SELECT * FROM copart_lots WHERE active=1 AND watch=1 AND watchlisted_at IS NULL").fetchall()


def mark_copart_notified(conn: sqlite3.Connection, lot: int) -> None:
    conn.execute("UPDATE copart_lots SET watchlisted_at=? WHERE lot=?", (now(), lot))


def copart_lots(conn: sqlite3.Connection, show: str = "watch") -> list[sqlite3.Row]:
    where = {"watch": "active=1 AND watch=1", "scope": "active=1 AND in_scope=1", "all": "active=1"}[show]
    return conn.execute(f"SELECT * FROM copart_lots WHERE {where} ORDER BY watch DESC, "
                        "json_extract(data, '$.auction_ms') IS NULL, json_extract(data, '$.auction_ms')").fetchall()


def hauler_rows(conn: sqlite3.Connection, max_ask: int) -> list[sqlite3.Row]:
    """Active trailer listings asking up to max_ask (Haulers tab). The title filter is refined in Python."""
    return conn.execute("SELECT * FROM listings WHERE active=1 AND price IS NOT NULL AND price <= ? AND "
                        "(lower(title) LIKE '%trailer%' OR lower(title) LIKE '%hauler%' OR lower(title) LIKE "
                        "'%flatbed%' OR lower(title) LIKE '%deckover%' OR lower(title) LIKE '%deck over%') "
                        "ORDER BY price", (max_ask,)).fetchall()


def sprinter_rows(conn: sqlite3.Connection, max_ask: int) -> list[sqlite3.Row]:
    """Active Sprinter van listings asking up to max_ask (Vans tab). The title filter is refined in Python."""
    return conn.execute("SELECT * FROM listings WHERE active=1 AND year IS NOT NULL AND price IS NOT NULL "
                        "AND price <= ? AND lower(title) LIKE '%sprinter%' ORDER BY price", (max_ask,)).fetchall()
