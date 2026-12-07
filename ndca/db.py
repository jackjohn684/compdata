"""Postgres (Supabase) loading, including global person / judge / dance resolution."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from .parse import ParsedCompetition, name_key

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"

COMPETITION_COLS = ("comp_year_id", "competition_id", "name", "year", "start_date", "end_date",
                    "city", "state", "organizers", "website", "results_published_at")

# Competition-scoped tables, children first (delete order).
COMP_TABLES = ("penalties", "dance_placements", "placements", "marks", "rounds", "events",
               "couples", "person_aliases", "competition_judges")


def connect(dsn: str) -> psycopg.Connection:
    # prepare_threshold=None keeps this compatible with Supabase's transaction pooler.
    # autocommit=True + explicit `with conn.transaction()` blocks for every write.
    return psycopg.connect(dsn, prepare_threshold=None, autocommit=True)


def init_schema(conn: psycopg.Connection) -> None:
    with conn.transaction():
        conn.execute(SCHEMA_PATH.read_text())


def upsert_competitions(conn: psycopg.Connection, rows: list[dict]) -> None:
    cols = ", ".join(COMPETITION_COLS)
    vals = ", ".join(f"%({c})s" for c in COMPETITION_COLS)
    updates = ", ".join(f"{c} = excluded.{c}" for c in COMPETITION_COLS if c != "comp_year_id")
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            f"insert into competitions ({cols}) values ({vals}) "
            f"on conflict (comp_year_id) do update set {updates}",
            rows,
        )


def pending_competitions(conn: psycopg.Connection) -> list[tuple[int, datetime | None]]:
    """Competitions whose published results are newer than what we stored."""
    return conn.execute(
        """
        select comp_year_id, results_published_at
        from competitions
        where results_published_at is not null
          and (scraped_published_at is null or scraped_published_at < results_published_at)
        order by results_published_at desc
        """
    ).fetchall()


def _copy(cur, table: str, cols: tuple[str, ...], rows) -> None:
    rows = list(rows)
    if rows:
        with cur.copy(f"copy {table} ({', '.join(cols)}) from stdin") as copy:
            for row in rows:
                copy.write_row(row)


# --- global entity resolution ------------------------------------------------

_PERSON_UPDATE = """
    first_name    = case when excluded.last_seen_on >= coalesce(people.last_seen_on, '-infinity') then excluded.first_name    else people.first_name end,
    last_name     = case when excluded.last_seen_on >= coalesce(people.last_seen_on, '-infinity') then excluded.last_name     else people.last_name end,
    full_name     = case when excluded.last_seen_on >= coalesce(people.last_seen_on, '-infinity') then excluded.full_name     else people.full_name end,
    name_key      = case when excluded.last_seen_on >= coalesce(people.last_seen_on, '-infinity') then excluded.name_key      else people.name_key end,
    gender        = coalesce(case when excluded.last_seen_on >= coalesce(people.last_seen_on, '-infinity') then excluded.gender end, people.gender),
    pro_am_status = coalesce(case when excluded.last_seen_on >= coalesce(people.last_seen_on, '-infinity') then excluded.pro_am_status end, people.pro_am_status),
    studio        = coalesce(case when excluded.last_seen_on >= coalesce(people.last_seen_on, '-infinity') then excluded.studio end, people.studio),
    last_seen_on  = greatest(excluded.last_seen_on, people.last_seen_on)
"""


def _resolve_people(cur, comp: ParsedCompetition, seen_on: date | None,
                    previous: dict[str, int]) -> dict[str, int]:
    """Map each local competitor id to a global person_id.

    1. Has Server_ID -> upsert on server_id (the reliable path; merges "John"/"Jack").
    2. No Server_ID  -> reuse this competition's previous mapping if re-scraping,
                        else a person with the same normalized name if exactly one
                        exists, otherwise create a new person.
    """
    out: dict[str, int] = {}
    with_id = [a for a in comp.aliases.values() if a.server_id]
    without = [a for a in comp.aliases.values() if not a.server_id]

    for a in with_id:
        cur.execute(
            f"""insert into people (server_id, first_name, last_name, full_name, name_key,
                                    gender, pro_am_status, studio, last_seen_on)
                values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                on conflict (server_id) do update set {_PERSON_UPDATE}
                returning person_id""",
            (a.server_id, a.first_name, a.last_name, a.full_name, name_key(a.full_name),
             a.gender, a.pro_am_status, a.studio, seen_on),
        )
        out[a.competitor_id] = cur.fetchone()[0]

    if without:
        keys = list({name_key(a.full_name) for a in without})
        cur.execute("select name_key, array_agg(person_id) from people where name_key = any(%s) group by name_key",
                    (keys,))
        existing = {k: ids for k, ids in cur.fetchall()}
        for a in without:
            if a.competitor_id in previous:
                out[a.competitor_id] = previous[a.competitor_id]
                continue
            ids = existing.get(name_key(a.full_name)) or []
            if len(ids) == 1:
                out[a.competitor_id] = ids[0]
                continue
            cur.execute(
                """insert into people (first_name, last_name, full_name, name_key,
                                       gender, pro_am_status, studio, last_seen_on)
                   values (%s, %s, %s, %s, %s, %s, %s, %s) returning person_id""",
                (a.first_name, a.last_name, a.full_name, name_key(a.full_name),
                 a.gender, a.pro_am_status, a.studio, seen_on),
            )
            out[a.competitor_id] = cur.fetchone()[0]
            if not ids:
                existing[name_key(a.full_name)] = [out[a.competitor_id]]
    return out


def _resolve_judges(cur, comp: ParsedCompetition) -> dict[int, int]:
    out = {}
    for local_id, (_letter, first, last, full) in comp.judges.items():
        cur.execute(
            """insert into judges (name_key, first_name, last_name, full_name) values (%s, %s, %s, %s)
               on conflict (name_key) do update set full_name = excluded.full_name
               returning judge_id""",
            (name_key(full), first, last, full),
        )
        out[local_id] = cur.fetchone()[0]
    return out


def _resolve_dances(cur, comp: ParsedCompetition) -> dict[str, int]:
    out = {}
    for name, abbrev in comp.dances.items():
        cur.execute(
            """insert into dances (name, abbreviation) values (%s, %s)
               on conflict (name) do update set abbreviation = coalesce(dances.abbreviation, excluded.abbreviation)
               returning dance_id""",
            (name, abbrev),
        )
        out[name] = cur.fetchone()[0]
    return out


# --- load one competition ----------------------------------------------------

def replace_competition_results(conn: psycopg.Connection, comp: ParsedCompetition,
                                published_at: datetime | None,
                                events_listed: int, events_skipped: dict) -> None:
    """Atomically swap all stored results for one competition."""
    cyi = comp.comp_year_id
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("select competitor_id, person_id from person_aliases where comp_year_id = %s", (cyi,))
        previous = dict(cur.fetchall())
        for t in COMP_TABLES:
            cur.execute(f"delete from {t} where comp_year_id = %s", (cyi,))

        cur.execute("select start_date from competitions where comp_year_id = %s", (cyi,))
        row = cur.fetchone()
        seen_on = row[0] if row else None

        person = _resolve_people(cur, comp, seen_on, previous)
        judge = _resolve_judges(cur, comp)
        dance = _resolve_dances(cur, comp)

        _copy(cur, "competition_judges", ("comp_year_id", "judge_id", "judge_letter"),
              {judge[j]: (cyi, judge[j], v[0]) for j, v in comp.judges.items()}.values())
        _copy(cur, "person_aliases",
              ("comp_year_id", "competitor_id", "person_id", "first_name", "last_name", "pro_am_status", "studio"),
              ((cyi, a.competitor_id, person[a.competitor_id], a.first_name, a.last_name,
                a.pro_am_status, a.studio) for a in comp.aliases.values()))
        _copy(cur, "couples", ("comp_year_id", "couple_id", "leader_id", "follower_id", "bib"),
              ((cyi, cid, person.get(l), person.get(f), bib) for cid, (bib, l, f) in comp.couples.items()))
        _copy(cur, "events",
              ("comp_year_id", "event_id", "name", "heat", "classification", "floor", "entries", "category"),
              ((cyi, *e) for e in comp.events))
        _copy(cur, "rounds",
              ("comp_year_id", "event_id", "round_id", "round_order", "name", "starts_at", "scoring_method"),
              ((cyi, *r) for r in comp.rounds))
        _copy(cur, "marks", ("comp_year_id", "event_id", "round_id", "dance_id", "judge_id", "couple_id", "mark"),
              ((cyi, e, r, dance[d], judge[j], c, m) for e, r, d, j, c, m in comp.marks))
        _copy(cur, "placements",
              ("comp_year_id", "event_id", "round_id", "couple_id", "place", "recalled", "total_marks", "tie_break"),
              ((cyi, *p) for p in comp.placements))
        _copy(cur, "dance_placements", ("comp_year_id", "event_id", "round_id", "dance_id", "couple_id", "place"),
              ((cyi, e, r, dance[d], c, p) for e, r, d, c, p in comp.dance_placements))
        _copy(cur, "penalties",
              ("comp_year_id", "event_id", "round_id", "dance_id", "couple_id", "adjustment", "reason"),
              ((cyi, e, r, dance[d], c, adj, why) for e, r, d, c, adj, why in comp.penalties))

        cur.execute(
            """update competitions
               set scraped_published_at = %s, last_scraped_at = %s, events_listed = %s,
                   events_kept = %s, events_skipped = %s, scrape_error = null
               where comp_year_id = %s""",
            (published_at, datetime.now(timezone.utc), events_listed, len(comp.events),
             Jsonb(events_skipped), cyi),
        )


def record_error(conn: psycopg.Connection, cyi: int, message: str) -> None:
    conn.execute(
        "update competitions set scrape_error = %s, last_scraped_at = now() where comp_year_id = %s",
        (message[:2000], cyi),
    )


def update_ndca_numbers(conn: psycopg.Connection, numbers: dict[int, int]) -> int:
    """numbers: server_id -> NDCA number (from the Premier leaderboard)."""
    if not numbers:
        return 0
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """update people p set ndca_number = v.ndca
               from unnest(%s::bigint[], %s::int[]) as v(server_id, ndca)
               where p.server_id = v.server_id and p.ndca_number is distinct from v.ndca""",
            (list(numbers), list(numbers.values())),
        )
        return cur.rowcount


def database_size_mb(conn: psycopg.Connection) -> float:
    return conn.execute("select pg_database_size(current_database()) / 1048576.0").fetchone()[0]
