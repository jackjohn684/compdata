"""Postgres (Supabase) loading, including global person / judge / dance resolution."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from .parse import ParsedCompetition, name_key

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"
SCHEMA_PATH = SQL_DIR / "schema.sql"
ANALYSIS_PATH = SQL_DIR / "analysis.sql"   # views/functions; rebuilt every run
SECURITY_PATH = SQL_DIR / "security.sql"   # read-only public API access; must run last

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
        conn.execute(ANALYSIS_PATH.read_text())
        conn.execute(SECURITY_PATH.read_text())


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
    """Map each local competitor id to a global person_id (a few statements per competition).

    1. Has Server_ID -> upsert on server_id (the reliable path; merges "John"/"Jack").
    2. No Server_ID  -> reuse this competition's previous mapping if re-scraping,
                        else a person with the same normalized name if exactly one
                        exists, otherwise create a new person.
    """
    out: dict[str, int] = {}
    with_id = [a for a in comp.aliases.values() if a.server_id]
    without = [a for a in comp.aliases.values() if not a.server_id]

    if with_id:
        # One row per server_id: an upsert can't touch the same row twice in one statement.
        by_sid = {}
        for a in with_id:
            by_sid.setdefault(a.server_id, a)
        rows = list(by_sid.values())
        cur.execute(
            f"""insert into people (server_id, first_name, last_name, full_name, name_key,
                                    gender, pro_am_status, studio, last_seen_on)
                select t.*, %s::date
                from unnest(%s::bigint[], %s::text[], %s::text[], %s::text[], %s::text[],
                            %s::text[], %s::text[], %s::text[])
                     as t(server_id, first_name, last_name, full_name, name_key,
                          gender, pro_am_status, studio)
                on conflict (server_id) do update set {_PERSON_UPDATE}
                returning server_id, person_id""",
            (seen_on,
             [a.server_id for a in rows], [a.first_name for a in rows], [a.last_name for a in rows],
             [a.full_name for a in rows], [name_key(a.full_name) for a in rows],
             [a.gender for a in rows], [a.pro_am_status for a in rows], [a.studio for a in rows]),
        )
        pid_by_sid = dict(cur.fetchall())
        for a in with_id:
            out[a.competitor_id] = pid_by_sid[a.server_id]

    if without:
        keys = list({name_key(a.full_name) for a in without})
        cur.execute("select name_key, array_agg(person_id) from people where name_key = any(%s) group by name_key",
                    (keys,))
        existing = {k: list(ids) for k, ids in cur.fetchall()}

        new: list = []          # aliases that need a brand-new person
        first_new: dict = {}    # name_key -> first new alias with that name in this competition
        for a in without:
            if a.competitor_id in previous:
                out[a.competitor_id] = previous[a.competitor_id]
                continue
            k = name_key(a.full_name)
            ids = existing.get(k) or []
            if len(ids) == 1:
                out[a.competitor_id] = ids[0]
            elif ids:                  # ambiguous name: never guess, make a new person
                new.append(a)
            elif k in first_new:       # same new name twice here: share the first one's person
                continue
            else:
                new.append(a)
                first_new[k] = a

        if new:
            # Reserve ids first: rows returned by a multi-row insert have no guaranteed order.
            cur.execute("select nextval(pg_get_serial_sequence('people', 'person_id')) "
                        "from generate_series(1, %s)", (len(new),))
            new_ids = [r[0] for r in cur.fetchall()]
            for a, pid in zip(new, new_ids):
                out[a.competitor_id] = pid
            cur.execute(
                """insert into people (person_id, first_name, last_name, full_name, name_key,
                                       gender, pro_am_status, studio, last_seen_on)
                   overriding system value
                   select t.*, %s::date
                   from unnest(%s::bigint[], %s::text[], %s::text[], %s::text[], %s::text[],
                               %s::text[], %s::text[], %s::text[])
                        as t(person_id, first_name, last_name, full_name, name_key,
                             gender, pro_am_status, studio)""",
                (seen_on, new_ids,
                 [a.first_name for a in new], [a.last_name for a in new], [a.full_name for a in new],
                 [name_key(a.full_name) for a in new], [a.gender for a in new],
                 [a.pro_am_status for a in new], [a.studio for a in new]),
            )
            # Same-name aliases without a Server_ID in this competition share the first one's person.
            for a in without:
                if a.competitor_id not in out:
                    out[a.competitor_id] = out[first_new[name_key(a.full_name)].competitor_id]
    return out


def _resolve_judges(cur, comp: ParsedCompetition) -> dict[int, int]:
    if not comp.judges:
        return {}
    by_key = {}
    for _letter, first, last, full in comp.judges.values():
        by_key.setdefault(name_key(full), (first, last, full))
    keys = list(by_key)
    cur.execute(
        """insert into judges (name_key, first_name, last_name, full_name)
           select * from unnest(%s::text[], %s::text[], %s::text[], %s::text[])
           on conflict (name_key) do update set full_name = excluded.full_name
           returning name_key, judge_id""",
        (keys, [by_key[k][0] for k in keys], [by_key[k][1] for k in keys], [by_key[k][2] for k in keys]),
    )
    id_by_key = dict(cur.fetchall())
    return {local_id: id_by_key[name_key(v[3])] for local_id, v in comp.judges.items()}


def update_event_divisions(conn: psycopg.Connection) -> int:
    """Store each event's style, level and age group (parsed from its name) so the website can
    filter by them with the same rules as the leaderboard. Only changed rows are written."""
    from .divisions import age_group, level, style
    rows = conn.execute("select comp_year_id, event_id, name, style, level, age_group from events").fetchall()
    changed = []
    for cyi, eid, name, st, lv, age in rows:
        new = (style(name), level(name), age_group(name))
        if new != (st, lv, age):
            changed.append((cyi, eid, *new))
    if changed:
        with conn.transaction(), conn.cursor() as cur:
            cur.execute("create temp table event_divisions (comp_year_id integer, event_id integer, "
                        "style text, level text, age_group text) on commit drop")
            _copy(cur, "event_divisions", ("comp_year_id", "event_id", "style", "level", "age_group"), changed)
            cur.execute("""update events e set style = d.style, level = d.level, age_group = d.age_group
                           from event_divisions d
                           where e.comp_year_id = d.comp_year_id and e.event_id = d.event_id""")
    return len(changed)


def delete_unused_placeholder_judges(conn: psycopg.Connection) -> int:
    """Remove "<competition> <year> judge NN" judges (CompMngr judges without a name) that no
    competition uses any more, e.g. after the judge list let us name them."""
    with conn.transaction():
        return conn.execute(
            """delete from judges j where j.full_name ~ ' judge [0-9]+$'
               and not exists (select 1 from competition_judges cj where cj.judge_id = j.judge_id)
               and not exists (select 1 from marks m where m.judge_id = j.judge_id)""").rowcount


def _resolve_dances(cur, comp: ParsedCompetition) -> dict[str, int]:
    if not comp.dances:
        return {}
    names = list(comp.dances)
    cur.execute(
        """insert into dances (name, abbreviation)
           select * from unnest(%s::text[], %s::text[])
           on conflict (name) do update set abbreviation = coalesce(dances.abbreviation, excluded.abbreviation)
           returning name, dance_id""",
        (names, [comp.dances[n] for n in names]),
    )
    return dict(cur.fetchall())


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


def update_ndca_numbers(conn: psycopg.Connection, people: dict[int, tuple[int, str | None]]) -> int:
    """people: server_id -> (NDCA number, leaderboard name), from the Premier leaderboard."""
    if not people:
        return 0
    ids = list(people)
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """update people p set ndca_number = v.ndca, ndca_name = v.name
               from unnest(%s::bigint[], %s::int[], %s::text[]) as v(server_id, ndca, name)
               where p.server_id = v.server_id
                 and (p.ndca_number is distinct from v.ndca or p.ndca_name is distinct from v.name)""",
            (ids, [people[i][0] for i in ids], [people[i][1] for i in ids]),
        )
        return cur.rowcount


def database_size_mb(conn: psycopg.Connection) -> float:
    return conn.execute("select pg_database_size(current_database()) / 1048576.0").fetchone()[0]


def refresh_analysis(conn: psycopg.Connection) -> None:
    """Recompute the precomputed (materialized) analysis views."""
    with conn.transaction():
        conn.execute("select refresh_analysis()")


def load_rating_inputs(conn: psycopg.Connection) -> list:
    """Every couple's finish in every stored event, for ndca.ratings."""
    from .parse import name_key
    from .ratings import Result
    rows = conn.execute("""
        select comp.year, comp.comp_year_id, e.event_id, e.name, e.category, comp.start_date,
               c.leader_id, c.follower_id, l.full_name, f.full_name, cer.approx_place, cer.final_place,
               comp.name,
               -- recall marks in the last round danced, for couples cut before the final
               case when cer.final_place is null then (
                   select p.total_marks from placements p
                   join rounds r on r.comp_year_id = p.comp_year_id and r.event_id = p.event_id
                                and r.round_id = p.round_id
                   where p.comp_year_id = cer.comp_year_id and p.event_id = cer.event_id
                     and p.couple_id = cer.couple_id
                   order by r.round_order desc limit 1) end
        from couple_event_results cer
        join couples c on c.comp_year_id = cer.comp_year_id and c.couple_id = cer.couple_id
        join people l on l.person_id = c.leader_id
        join people f on f.person_id = c.follower_id
        join events e on e.comp_year_id = cer.comp_year_id and e.event_id = cer.event_id
        join competitions comp on comp.comp_year_id = cer.comp_year_id
        where comp.year is not null and cer.approx_place is not null
          and e.classification is distinct from 'Single'
    """).fetchall()
    return [Result(year, cyi, eid, name, cat, start, (lid, fid), (name_key(ln), name_key(fn)),
                   float(place), final, comp_name, marks)
            for year, cyi, eid, name, cat, start, lid, fid, ln, fn, place, final, comp_name, marks in rows]


def replace_couple_ratings(conn: psycopg.Connection, divisions: list) -> int:
    """Replace the couple_ratings table with freshly computed divisions."""
    ids = {c for d in divisions for couple in d.stats for c in couple}
    with conn.transaction(), conn.cursor() as cur:
        names = dict(cur.execute("select person_id, full_name from people where person_id = any(%s)",
                                 (list(ids),)).fetchall())
        rows = []
        for d in divisions:
            for board, members in d.boards.items():
                ranked = sorted(((c, d.stats[c]) for c in members), key=lambda kv: -kv[1].rating)
                for rank, ((lid, fid), s) in enumerate(ranked, 1):
                    rows.append((d.year, d.status, d.style, d.age_group, board, lid, fid,
                                 names.get(lid), names.get(fid), round(s.rating, 1), rank, s.competitions, s.events,
                                 s.finals, s.wins, s.beat, s.lost_to, s.last_date))
        strengths = [(d.year, d.status, d.style, d.age_group, lid, fid, names.get(lid), names.get(fid),
                      round(s.rating, 1), s.competitions, s.last_date)
                     for d in divisions for (lid, fid), s in d.stats.items()]
        cur.execute("delete from couple_strengths")
        _copy(cur, "couple_strengths", ("year", "status", "style", "age_group", "leader_id", "follower_id",
                                        "leader_name", "follower_name", "rating", "competitions",
                                        "last_competed"), strengths)
        cur.execute("delete from couple_ratings")
        _copy(cur, "couple_ratings",
              ("year", "status", "style", "age_group", "board", "leader_id", "follower_id", "leader_name",
               "follower_name", "rating", "rank", "competitions", "events", "finals", "wins", "beat", "lost_to",
               "last_competed"), rows)
    return len(rows)
