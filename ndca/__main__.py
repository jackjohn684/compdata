"""CLI.

  python -m ndca sync                 # incremental: scrape every comp whose results changed
  python -m ndca sync --min-year 2024 --max-minutes 300
  python -m ndca sync --comp 1488 --force
  python -m ndca preview --comp 1488  # scrape one comp, print a summary, no database
  python -m ndca evaluate --set prior=1 # how well ratings predict unseen results (read-only)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

from . import compmngr
from .client import NdcaClient
from .parse import competition_row
from .pipeline import scrape_competition

log = logging.getLogger("ndca")


def cmd_preview(args) -> int:
    client = NdcaClient(min_interval=args.min_interval)
    for cyi in args.comp:
        t0 = time.monotonic()
        res = scrape_competition(client, cyi, workers=args.workers)
        print(f"\ncyi={cyi}: {res.events_listed} events listed, kept {dict(res.categories)}, "
              f"skipped {dict(res.skipped)}  ({time.monotonic() - t0:.0f}s, "
              f"{client.requests_made} requests so far)")
        pc = res.parsed
        with_sid = sum(1 for a in pc.aliases.values() if a.server_id)
        print(f"  people {len(pc.aliases):,d} ({with_sid:,d} with Server_ID), couples {len(pc.couples):,d}, "
              f"judges {len(pc.judges)}, dances {len(pc.dances)}")
        print(f"  rounds {len(pc.rounds):,d}, marks {len(pc.marks):,d}, placements {len(pc.placements):,d}, "
              f"dance placements {len(pc.dance_placements):,d}")
        for row in sorted(pc.events, key=lambda r: r[1])[: args.show]:
            print(f"    [{row[-1]:12s}] {row[1]}")
    return 0


def cmd_sync(args) -> int:
    from . import db  # imported lazily so `preview` works without psycopg

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        log.error("DATABASE_URL is not set")
        return 2

    deadline = time.monotonic() + args.max_minutes * 60
    client = NdcaClient(min_interval=args.min_interval)
    conn = db.connect(dsn)
    db.init_schema(conn)

    comp_years = client.comp_years()
    rows = [competition_row(cy) for cy in comp_years if cy.get("Publish_Results")]
    log.info("%d competitions with published results on ndcapremier.com", len(rows))
    # Competitions scored with CompMngr instead (e.g. Ohio Star Ball): listed in ndca/compmngr.py,
    # "published" when their scoresheet file appears or changes.
    cm_client = compmngr.CompMngrClient()
    for c in compmngr.COMPETITIONS:
        try:
            published = cm_client.published_at(c)
        except Exception:
            log.exception("%s: couldn't check comp-mngr.com", c.slug)
            continue
        log.info("%s: scoresheets %s", c.slug, f"published {published}" if published else "not published yet")
        rows.append(compmngr.competition_row(c, published))
    db.upsert_competitions(conn, rows)

    if args.force and args.comp:
        by_id = {r["comp_year_id"]: r["results_published_at"] for r in rows}
        pending = [(c, by_id.get(c)) for c in args.comp]
    else:
        pending = db.pending_competitions(conn)
        if args.comp:
            pending = [p for p in pending if p[0] in set(args.comp)]
    if args.min_year and not args.comp:  # explicit --comp overrides the year filter
        years = {r["comp_year_id"]: r["year"] for r in rows}
        pending = [p for p in pending if (years.get(p[0]) or 0) >= args.min_year]
    if args.limit:
        pending = pending[: args.limit]
    log.info("%d competitions to scrape", len(pending))

    done = failed = 0
    for cyi, published_at in pending:
        if time.monotonic() > deadline:
            log.info("time budget reached; %d competitions left for the next run", len(pending) - done - failed)
            break
        if args.max_db_mb and (size := db.database_size_mb(conn)) > args.max_db_mb:
            log.warning("database is %.0f MB (limit %s MB); stopping. Raise --max-db-mb or MIN_YEAR.",
                        size, args.max_db_mb)
            break
        try:
            if cyi in compmngr.BY_ID:
                parsed, kept, skipped = compmngr.scrape(cm_client, compmngr.BY_ID[cyi])
                db.replace_competition_results(conn, parsed, published_at,
                                               len(parsed.events) + sum(skipped.values()), dict(skipped))
                db.delete_unused_placeholder_judges(conn)
                done += 1
                log.info("cyi=%s (comp-mngr) stored: kept %s, skipped %s", cyi, dict(kept), dict(skipped))
                continue
            res = scrape_competition(client, cyi, workers=args.workers)
            db.replace_competition_results(conn, res.parsed, published_at,
                                           res.events_listed, dict(res.skipped))
            done += 1
            log.info("cyi=%s stored: kept %s, skipped %s", cyi, dict(res.categories), dict(res.skipped))
        except Exception as e:  # keep going; the comp stays pending and is retried next run
            failed += 1
            log.exception("cyi=%s failed", cyi)
            db.record_error(conn, cyi, repr(e))

    if done:
        try:
            t0 = time.monotonic()
            db.refresh_analysis(conn)
            log.info("analysis views refreshed (%.0fs)", time.monotonic() - t0)
        except Exception:
            log.exception("refreshing analysis views failed (results are stored; next run retries)")

    try:  # parsing rules can change, so re-check every event's style / level / age group
        n = db.update_event_divisions(conn)
        if n:
            log.info("event style/level/age updated for %d events", n)
    except Exception:
        log.exception("updating event divisions failed (next run retries)")

    try:  # cheap enough to rebuild every run (analysis.sql recreates its inputs each run anyway)
        from .ratings import compute
        t0 = time.monotonic()
        n = db.replace_couple_ratings(conn, compute(db.load_rating_inputs(conn)))
        log.info("couple ratings rebuilt: %d rows (%.0fs)", n, time.monotonic() - t0)
    except Exception:
        log.exception("couple ratings failed (results are unaffected; next run retries)")

    try:
        n = db.update_ndca_numbers(conn, client.leaderboard_people())
        log.info("NDCA numbers updated for %d people", n)
    except Exception:
        log.exception("NDCA number update failed (results are unaffected)")

    log.info("done: %d stored, %d failed, %d HTTP requests", done, failed, client.requests_made)
    conn.close()
    return 1 if failed and not done else 0


def cmd_evaluate(args) -> int:
    from . import db, evaluate
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        log.error("DATABASE_URL is not set")
        return 2
    try:
        variants = [evaluate.parse_setting(s) for s in args.set or []]
    except ValueError as e:
        log.error("%s", e)
        return 2
    with db.connect(dsn) as conn:
        results = db.load_rating_inputs(conn)
    log.info("loaded %d results", len(results))
    reports = []
    for label, settings in [(f"current ({evaluate.current_settings()})", {}),
                            *[(", ".join(f"{k}={v:g}" for k, v in v.items()), v) for v in variants]]:
        r = evaluate.evaluate(results, label, settings, year=args.year, status=args.status)
        log.info("%s: %.0fs", label, r.seconds)
        reports.append(r)
    text = evaluate.format_reports(reports)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write("## Rating accuracy (leave one competition out)\n" + text + "\n")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ndca", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--comp", type=int, nargs="+", help="comp_year_id(s) (the cyi URL parameter)")
        p.add_argument("--workers", type=int, default=6, help="parallel HTTP requests")
        p.add_argument("--min-interval", type=float, default=0.1,
                       help="minimum seconds between requests (politeness throttle)")

    p = sub.add_parser("sync", help="scrape new/updated competitions into Postgres")
    common(p)
    p.add_argument("--force", action="store_true", help="re-scrape --comp even if unchanged")
    p.add_argument("--min-year", type=int, help="only competitions from this year onward")
    p.add_argument("--limit", type=int, help="max competitions this run")
    p.add_argument("--max-minutes", type=float, default=330,
                   help="stop starting new competitions after this long (GitHub Actions caps jobs at 6h)")
    p.add_argument("--max-db-mb", type=float, default=450,
                   help="stop starting new competitions once the database is this big "
                        "(Supabase free tier is 500 MB); 0 disables")
    p.set_defaults(fn=cmd_sync)

    p = sub.add_parser("preview", help="scrape competitions and print a summary (no database)")
    common(p)
    p.add_argument("--show", type=int, default=15, help="how many kept event names to print")
    p.set_defaults(fn=cmd_preview)

    p = sub.add_parser("evaluate", help="check how well the ratings predict unseen competitions")
    p.add_argument("--set", action="append", metavar="K=V[,K=V]",
                   help="a variant to compare: prior, recall, nationals, size, final, margin (repeatable)")
    p.add_argument("--year", type=int, help="only score this season")
    p.add_argument("--status", choices=("amateur", "professional"), help="only score this status")
    p.set_defaults(fn=cmd_evaluate)

    args = ap.parse_args(argv)
    if args.cmd == "preview" and not args.comp:
        ap.error("preview needs --comp")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
