"""Command line: python -m trans_scout <command>

  collect facebook [--cards-only]   one scan (whole-market search, read the best deals, analyze)
  collect copart         one Copart scan (public search, logged out, view only)
  analyze                analyze stored listings that haven't been read yet
  login ksl|facebook     open the bot's browser so you can log in / clear a bot check
  revalue                re-price analyzed leads with current market values (no AI)
  verify [--again]       strict second read of every lead that hasn't had one (--again: redo all)
  report [N]             tuning report + data checks over the last N scans (default 10)
  serve                  start the phone web app
  run                    scheduler: runs everything on the cadence in settings.toml
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys

from trans_scout.config import settings


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not argv:
        print(__doc__)
        return 1
    cmd, args = argv[0], argv[1:]
    cfg = settings()
    if cmd == "collect" and args[:1] == ["copart"]:
        from trans_scout.copart_scan import run_copart
        print(json.dumps(asyncio.run(run_copart(cfg))))
    elif cmd == "collect" and args:
        from trans_scout.collect import run_collector
        print(json.dumps(asyncio.run(run_collector(args[0], cfg, read="--cards-only" not in args))))
    elif cmd == "analyze":
        from trans_scout import pipeline
        from trans_scout.storage import db
        with db.session() as conn:
            print(json.dumps(pipeline.run(conn, cfg, limit=500)))
    elif cmd == "login" and args:
        from trans_scout.login import open_for_login
        asyncio.run(open_for_login(args[0]))
    elif cmd == "revalue":
        from trans_scout import pipeline
        from trans_scout.storage import db
        with db.session() as conn:
            print(json.dumps({"leads": pipeline.revalue(conn, cfg)}))
    elif cmd == "verify":
        from trans_scout import pipeline
        from trans_scout.storage import db
        with db.session() as conn:
            if "--again" in args:
                db.reset_verification(conn)
            print(json.dumps(pipeline.verify_targets(conn, cfg)))
    elif cmd == "report":
        from trans_scout.report import print_report
        print_report(int(args[0]) if args else 10)
    elif cmd == "serve":
        import uvicorn
        uvicorn.run("trans_scout.web.app:app", host=cfg["web"]["host"], port=cfg["web"]["port"])
    elif cmd == "run":
        from trans_scout.scheduler import run_forever
        asyncio.run(run_forever(cfg))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
