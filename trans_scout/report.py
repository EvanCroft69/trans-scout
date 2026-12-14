"""Tuning report + data checks over the recorded scans. `python -m trans_scout report [runs]`.

Answers: which searches find in-scope listings and real leads, why cards are skipped, how often opened
listings turn out to be failed vehicles (pick precision), and whether the recorded data is complete.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from trans_scout.storage import db


def _runs(conn: sqlite3.Connection, last: int) -> list[int]:
    return [r[0] for r in conn.execute("SELECT id FROM scan_runs ORDER BY id DESC LIMIT ?", (last,))]


def checks(conn: sqlite3.Connection, run_id: int) -> list[str]:
    """Integrity problems in one run's recorded data (empty list = complete and consistent)."""
    problems = []
    run = conn.execute("SELECT * FROM scan_runs WHERE id=?", (run_id,)).fetchone()
    if run is None:
        return [f"run {run_id} missing"]
    stats = json.loads(run["stats"] or "{}")
    n_search = conn.execute("SELECT count(*) FROM search_log WHERE run_id=?", (run_id,)).fetchone()[0]
    if run["status"] == "ok" and n_search == 0:
        problems.append("no searches recorded")
    bad = conn.execute("SELECT count(*) FROM search_log s WHERE run_id=? AND cards != "
                       "(SELECT count(*) FROM search_hits h WHERE h.search_id=s.id)", (run_id,)).fetchone()[0]
    if bad:
        problems.append(f"{bad} searches whose hit rows don't match their card count")
    errs = conn.execute("SELECT count(*) FROM search_log WHERE run_id=? AND error IS NOT NULL", (run_id,)).fetchone()[0]
    if errs:
        problems.append(f"{errs} searches errored")
    empty = conn.execute("SELECT count(*) FROM search_log WHERE run_id=? AND cards=0 AND error IS NULL",
                         (run_id,)).fetchone()[0]
    if empty:
        problems.append(f"{empty} searches returned 0 cards (page changed or nothing listed?)")
    in_scope = conn.execute(
        "SELECT count(DISTINCT h.source_id) FROM search_hits h JOIN search_log s ON s.id=h.search_id "
        "WHERE s.run_id=? AND h.in_scope=1", (run_id,)).fetchone()[0]
    logged = conn.execute("SELECT count(*) FROM card_log WHERE run_id=?", (run_id,)).fetchone()[0]
    if run["status"] == "ok" and logged != in_scope:
        problems.append(f"{in_scope} distinct in-scope cards but {logged} card decisions")
    picked = conn.execute("SELECT count(*) FROM card_log WHERE run_id=? AND picked=1", (run_id,)).fetchone()[0]
    reads = conn.execute("SELECT count(*), sum(ok) FROM read_log WHERE run_id=?", (run_id,)).fetchone()
    if run["status"] == "ok" and stats.get("opened", picked) and reads[0] != picked:
        problems.append(f"{picked} picked but {reads[0]} reads recorded")
    if reads[0] and (reads[1] or 0) < reads[0]:
        problems.append(f"{reads[0] - (reads[1] or 0)} opened listings came back with no description")
    no_value = conn.execute("SELECT count(*) FROM card_log WHERE run_id=? AND fixed_value IS NULL",
                            (run_id,)).fetchone()[0]
    if logged and no_value / logged > 0.2:
        problems.append(f"{no_value}/{logged} cards had no market value")
    return problems


def report(conn: sqlite3.Connection, last: int = 10) -> dict[str, Any]:
    runs = _runs(conn, last)
    if not runs:
        return {"runs": 0}
    q = ",".join("?" * len(runs))
    out: dict[str, Any] = {"runs": len(runs), "run_ids": runs}
    out["scans"] = [dict(r) | {"stats": json.loads(r["stats"] or "{}")} for r in conn.execute(
        f"SELECT id, status, started_at, finished_at, code_rev, stats FROM scan_runs WHERE id IN ({q}) ORDER BY id",
        runs)]
    out["searches"] = [dict(r) for r in conn.execute(
        f"""SELECT s.kind, s.target, s.min_year || '-' || s.max_year AS years, s.max_price,
                   count(*) AS times, round(avg(s.cards),1) AS avg_cards, round(avg(s.in_scope),1) AS avg_in_scope,
                   sum(s.new_listings) AS new_listings, round(avg(s.seconds),1) AS avg_seconds,
                   sum(s.error IS NOT NULL) AS errors,
                   (SELECT count(DISTINCT c.listing_id) FROM card_log c JOIN listings l ON l.id=c.listing_id
                     JOIN search_hits h ON h.source_id=l.source_id JOIN search_log s2 ON s2.id=h.search_id
                     WHERE s2.kind=s.kind AND s2.target=s.target AND s2.min_year IS s.min_year
                       AND s2.run_id IN ({q}) AND c.run_id=s2.run_id AND c.picked=1) AS picked,
                   (SELECT count(DISTINCT l.id) FROM listings l JOIN search_hits h ON h.source_id=l.source_id
                     JOIN search_log s3 ON s3.id=h.search_id
                     WHERE s3.kind=s.kind AND s3.target=s.target AND s3.min_year IS s.min_year
                       AND s3.run_id IN ({q}) AND l.is_target=1) AS leads
            FROM search_log s WHERE s.run_id IN ({q})
            GROUP BY s.kind, s.target, s.min_year, s.max_year, s.max_price ORDER BY s.kind, s.target, s.min_year""",
        runs + runs + runs)]
    buckets: dict[str, int] = {}
    for reason, n in conn.execute(f"SELECT reason, count(*) FROM card_log WHERE run_id IN ({q}) GROUP BY reason", runs):
        b = re.sub(r"\d+", "N", reason.split(" (")[0])
        buckets[b] = buckets.get(b, 0) + n
    out["decisions"] = dict(sorted(buckets.items(), key=lambda kv: -kv[1]))
    reads = conn.execute(
        f"""SELECT count(*) n, sum(ok) ok, sum(is_parts) parts, sum(general_category) general,
                   sum(trans_failure IN ('yes','maybe') OR afm_failure IN ('yes','maybe')) failed,
                   sum(already_fixed) fixed, sum(is_target) leads
            FROM read_log WHERE run_id IN ({q})""", runs).fetchone()
    out["reads"] = dict(reads)
    out["pick_precision"] = round((reads["failed"] or 0) / reads["n"], 2) if reads["n"] else None
    out["read_outcomes"] = [dict(r) for r in conn.execute(
        f"""SELECT r.run_id, l.title, l.price, l.location, c.pick_rank, c.ratio, c.profit_at_ask,
                   r.trans_failure, r.afm_failure, r.is_parts, r.is_target, r.target, r.walk_away, r.summary
            FROM read_log r JOIN listings l ON l.id=r.listing_id
            LEFT JOIN card_log c ON c.run_id=r.run_id AND c.listing_id=r.listing_id
            WHERE r.run_id IN ({q}) ORDER BY r.run_id, c.pick_rank""", runs)]
    out["checks"] = {rid: checks(conn, rid) for rid in runs}
    return out


def print_report(last: int = 10) -> None:
    with db.session() as conn:
        r = report(conn, last)
    if not r["runs"]:
        print("no scans recorded yet")
        return
    for s in r["scans"]:
        st = s["stats"]
        print(f"scan {s['id']} {s['status']} {s['started_at'][:16]}->{(s['finished_at'] or '')[11:16]} "
              f"rev {s['code_rev']}: cards {st.get('cards')} worth-opening {st.get('worth_opening')} "
              f"opened {st.get('opened')} leads {st.get('targets')}")
    print("\nSEARCHES (kind target years <=price: times avg_cards avg_in_scope new picked leads errors avg_s)")
    for s in r["searches"]:
        print(f"  {s['kind']:7} {s['target']:26} {s['years']:9} <=${s['max_price']:<6} x{s['times']} "
              f"{s['avg_cards']:6} {s['avg_in_scope']:6} {s['new_listings'] or 0:4} {s['picked']:3} {s['leads']:3} "
              f"{s['errors']:2} {s['avg_seconds']}s")
    print("\nCARD DECISIONS:", json.dumps(r["decisions"], indent=1))
    print("\nREADS:", r["reads"], "| pick precision (failed / opened):", r["pick_precision"])
    for o in r["read_outcomes"]:
        print(f"  run {o['run_id']} #{o['pick_rank']} ${o['price']} {o['title'][:40]} ({o['location']}) "
              f"ratio {o['ratio'] and round(o['ratio'], 2)} -> trans {o['trans_failure']} afm {o['afm_failure']} "
              f"parts {o['is_parts']} LEAD {o['is_target']} | {(o['summary'] or '')[:70]}")
    print("\nDATA CHECKS:")
    for rid, problems in r["checks"].items():
        print(f"  run {rid}: {'OK' if not problems else '; '.join(problems)}")
