# compdata: NDCA Premier results pipeline

Scrapes ballroom competition results from [ndcapremier.com](https://ndcapremier.com) into
Postgres (Supabase) on a daily GitHub Actions schedule. Only **amateur and professional couple
events** are stored. Pro-am, mixed amateur, formation teams, and show events (showdance,
cabaret, theatre arts, solos, showcases) are skipped.

## Data model

| Table | One row per |
|---|---|
| `competitions` | competition-year (`comp_year_id` = the site's `cyi`) |
| `people` | dancer, global across competitions (keyed by the site's `Server_ID`) |
| `person_aliases` | dancer at one competition: local id (`A863`), name and studio as entered there |
| `judges` / `competition_judges` | judge (global, by name) / judge on a competition's panel |
| `dances` | dance ("Amer. Cha Cha", "Waltz", ...) |
| `events` → `rounds` | event, and its rounds (Round 1 … Final) |
| `couples` | couple entry at a competition: leader, follower, bib |
| **`marks`** | one judge's mark for one couple in one dance of one round |
| `placements` | couple's outcome in a round: final place, or recalled yes/no |
| `dance_placements` | couple's place in each dance of a final |

Mark values: in `Prelims` rounds 1 = recalled, 0 = not; in `Skated` rounds (finals) the
judge's placement. Views `person_results` and `marks_detail` add readable names.

```sql
-- Everything one person has danced, whatever name they entered under
select competition, start_date, event_name, round_name, place, recalled, partner_name
from person_results where server_id = 21577 order by start_date;

-- How each judge placed a couple across a final
select dance, judge, mark from marks_detail
where comp_year_id = 1488 and couple_id = 'C4' and round_name = 'Final';
```

### Analysis views ([sql/analysis.sql](sql/analysis.sql))

Ready-to-paste queries using these are in [sql/examples.sql](sql/examples.sql).

| View or function | One row per | Answers |
|---|---|---|
| `couple_event_results` ⚡ | couple × event | how far they got, final place, `approx_place`, `score` |
| `person_event_results` | dancer × event | the same, per dancer, with partner, competition and date |
| `person_season_summary` ⚡ | dancer × year | events, finals, wins, average score, recall rate, partners |
| `final_marks` / `prelim_marks` | judge's mark | the mark next to the other judges' average for the same couple |
| `judge_final_agreement` ⚡ | judge | how closely their final placements match the rest of the panel |
| `judge_recall_agreement` ⚡ | judge | how often their recalls match who actually advanced |
| `judge_studio_marks` ⚡ | judge × studio | whether a judge marks a studio's couples better or worse than the panel |
| `judge_person_marks(person_id)` | judge | the same for one dancer |
| `head_to_head(a, b)` | event | every event two dancers both danced, and who finished higher |
| `search_people(q)` | person | find someone by any name they've used, including their leaderboard name |
| `couple_ratings` (table) | couple × year × division | strength rating and rank for the leaderboard (below) |

⚡ = precomputed (materialized), because Supabase stops public API queries after a few seconds.
The scraper refreshes them after loading new results (`refresh_analysis()`).

- **`score`** puts every event on one scale: 1.0 = won, 0.0 = last. Couples cut in a prelim
  share the places below everyone who advanced. For example, cut from 23 to 13 means
  `approx_place` 18.5.
- **Deviation** compares a judge with the *other* judges on the same couple in the same dance.
  For finals, negative = the judge placed them better than the panel did. For recalls,
  positive = the judge recalled them more often.
- **Caveats:**
  - Judges are matched by name, so spelling variants ("Dan" / "Daniel Messenger") count
    as separate judges (example 10 lists candidates).
  - Studios are free text ("Island Style Dance" vs "… Studio").
  - Per-judge-per-dancer numbers from only a few marks are mostly noise.
- The views are dropped and rebuilt on every pipeline run. Save your own views in a separate
  file rather than building them on top of these, or a rebuild will drop them.

### Couple ratings ([ndca/ratings.py](ndca/ratings.py))

The website's leaderboard ranks **couples** within a division: amateur or professional, style
(Standard, Latin, Smooth, Rhythm, Multi-style), and age group (Adult, Youth, Senior I, …, or
All ages). The scraper rebuilds the `couple_ratings` table at the end of every run.

- Every event becomes head-to-heads: a couple beat everyone who finished below them and lost
  to everyone above. Couples cut in the same round are ordered by recall marks, at half weight.
- Two couples get one result per competition. If they met in several events (pre-champ and
  championship), a placement or round reached outranks a recall-mark difference; a split counts
  as a split.
- Head-to-heads between finalists of championship-level events at the U.S. National Amateur
  Championships count 3×.
- The rating is a Bradley-Terry fit of a whole season's head-to-heads, on the Elo scale: 1500
  is average, +200 means finishing ahead about 76% of the time. Beating strong couples counts
  more than winning a small field, and results connect across competitions.
- Each head-to-head counts (n−1)^−0.35 of a game in an n-couple event (so a big event counts
  more in total, but less than its number of head-to-heads), and every couple gets 0.25 virtual
  wins and losses against a 1500 couple so ratings stay defined. Both settings were chosen with
  the accuracy check below.
- Two leaderboards per division: **Championship** lists couples who danced a championship-level
  event in that age group; **Pre-Champ & Novice** lists couples who danced only pre-champ, novice
  or rising star there. Each couple is on one board. All of a couple's results count toward the rating either way, and Youth and
  Under 21 events also count toward the Adult rating.
- The website lists couples with results at 2+ competitions by default (adjustable). Dancers in
  `NOT_LISTED` in [ndca/ratings.py](ndca/ratings.py) (e.g. not from the US) are left off the
  leaderboards; their results still count toward everyone else's ratings.
- Style, age group and level are parsed from event names ([ndca/divisions.py](ndca/divisions.py)).
  Events without an age marker count as Adult. "Open" events (amateur and professional couples)
  count in both leaderboards.
- A couple is the same across competitions when both people match **or** both names match
  exactly, because ndcapremier sometimes gives a dancer a new `Server_ID`.

#### Checking rating accuracy ([ndca/evaluate.py](ndca/evaluate.py))

To judge a change to the rating settings by a number instead of by eye, the accuracy check
hides each competition in turn, fits ratings from everything else, and counts how often the
higher-rated couple actually finished ahead at the hidden competition. It reports the share
correct and the log loss (lower is better; it punishes confident wrong predictions), for all
pairs, championship-level events, and championship finals. It only reads the database.

Run it from GitHub: **Actions → Check rating accuracy → Run workflow**, optionally listing
variants to compare against the current settings, e.g. `prior=1 nationals=5,recall=0.25`
(settings: `prior`, `recall`, `nationals`, `size`, `final`, `margin`). The table is on the run's summary page.
Locally: `python -m ndca evaluate --set prior=1 --set nationals=5` with `DATABASE_URL` set.

### Predicting events ([ndca/predict.py](ndca/predict.py), [ndca/skating.py](ndca/skating.py))

The simulator runs an event a few thousand times to estimate each couple's chance to win, make
the final, and finish in each place. In every simulation, each judge in each dance sees a
couple as *strength (from the rating) + form on the day + that judge's view + this dance +
noise*; the sizes of those random parts were measured from real judges' marks in 927 finals.
Preliminary rounds recall the couples with the most marks; the final is scored with the
skating system (Rules 5–11), which reproduces 2,616 of 2,620 official finals in the data.
The rating-to-strength scale was calibrated on 717 past events using ratings from other
competitions only: when it says 55% to win, that happened 56% of the time.

Judges' individual leans toward couples (or studios) were tested and add only about half a
point of accuracy, so they're supported (`leans`) but off by default.

The website's **Predict** page runs the same simulator in the browser ([docs/sim.js](docs/sim.js),
a port tested against the Python version: identical skating results on all 2,624 finals, and the
same probabilities within random variation). Pick a division, then load an event's entry list
and real round structure (from the `event_rounds` view) or build a field from `couple_strengths`
(every rated couple, not only those listed on a leaderboard). Keep `NOISE` in sim.js in step with
ndca/predict.py.

### Website ([docs/](docs/))

A static page on GitHub Pages that reads the database directly from the browser using
Supabase's **publishable** key ([docs/config.js](docs/config.js)), which is public by design.
[sql/security.sql](sql/security.sql) runs at the end of every pipeline startup and makes everything
read-only for that key: row-level security with a select-only policy on every table, and no
insert/update/delete on any table or view. The scraper connects as the tables' owner, so it's
unaffected. Every page is a fixed query; visitors only pick people, events and filters.

A dancer's page can filter their events by season, style, level and age group (stored on
`events` by the scraper from the event name, with the same rules as the leaderboard), e.g.
`#/dancer/248/2026/Latin/Championship/Adult`. Names on the leaderboard link to that filtered view.

To publish: Settings → Pages → *Deploy from a branch* → `main`, folder `/docs`.

### Identifying people

The site's competitor IDs (`A863`) are local to one competition's scoring database: `A863` is
Aiden Aagard at Utah DanceSport but someone else at US Nationals. Each competitor profile also
carries a **`Server_ID`** that usually stays the same across competitions, organizers, and the
name someone entered under. For example, John Leonard and Jack Leonard are both 21577. That's
the key for `people`. It isn't perfect: some dancers have been given a second `Server_ID`
(Iakob Kupunia has two), and they currently appear as two people.

- About 80% of dancers have a `Server_ID`. The rest are matched by normalized name: an existing
  person is reused only when exactly one person has that name, otherwise a new one is created.
- `ndca_number` is filled from the Premier leaderboard feed (`/feed/circuit/season/`), which
  lists everyone ranked in any season with their NDCA number. Unranked dancers have none.
- Judges have no global ID, so they're matched by name.

## Competitions scored with CompMngr ([ndca/compmngr.py](ndca/compmngr.py))

Some big competitions don't use NDCA Premier. Ohio Star Ball publishes its scoresheets on
comp-mngr.com: `<slug>_ScoresheetsByPerson.htm` (person list with full names and leaders' bib
numbers) and `<slug>_scoresheetsbyperson.dat` (every heat's scoresheet: judges' recall marks
and final placements). The scraper checks the data file every run and loads it when it appears
or changes (its `Last-Modified` date is the "published" date).

- To add a competition, add a line to `COMPETITIONS` in [ndca/compmngr.py](ndca/compmngr.py)
  with a new id from 900001 up (ids must never change once loaded).
- Only multi-dance amateur (`AC-`) and professional events are kept; pro-am (`L-`/`G-`),
  scholarship series and solos are skipped.
- CompMngr has no global dancer id, so people are matched by name (see below). Judges are
  numbered in the scoresheets and named in the person page's "List of Judges"; they're matched
  by name to the same judges at NDCA Premier competitions. `JUDGE_SPELLING` in
  [ndca/compmngr.py](ndca/compmngr.py) fixes spellings that differ (e.g. "Ilya Iframov" →
  "Ilya Ifraimov").
- Ohio Star Ball 2026's professional events aren't in the published scoresheets.

## How the site's API works (undocumented, reverse-engineered from `/results/results.js`)

| Request | Returns |
|---|---|
| `/feed/compyears/` | every competition-year (~2,400); `Publish_Results`, `Publish_Dates.Results` |
| `/feed/results/?cyi=1488&list=events` | `[{ID, Name}]` for every event in a competition |
| `/feed/results/?cyi=1488&event=70` | one event: rounds → dances → judges + every couple's marks |
| `/feed/results/?cyi=1488&id=A863` | one competitor: `Server_ID`, `Pro_Am_Status` (A/P), gender, studio |
| `/feed/circuit/season/?season=43` | leaderboard: participants with `ID` (= `Server_ID`) and `NDCA_Number` |

## How events are filtered ([ndca/classify.py](ndca/classify.py))

**Single-dance events are excluded** (the event feed marks them `Classification: "Single"`):
they're mostly pro-am syllabus heats. Only multi-dance events are kept.

Otherwise an event is kept only if **every couple in it is two amateurs or two professionals**, based on
each dancer's `Pro_Am_Status` from their profile. Mixed amateur is the exception, since it's
also two amateurs: it's caught by name (`MAM`, `MxAm`, …) or by one amateur dancing with 2+
partners in the same round.

Before fetching, a name pre-filter skips obvious pro-am, show, mixed amateur and formation
events to save requests (Emerald Ball 2026 lists 4,410 events, mostly pro-am). A name allowlist
on "Amateur" wouldn't work, because most amateur events don't say it: only 4 of Utah
DanceSport's 45 do, for example. `competitions.events_skipped` records what was dropped and why.

## Setup

1. **Supabase**: create a project. Under *Connect*, copy the **Session pooler** connection string.
   GitHub runners are IPv4-only and Supabase's direct connection is IPv6-only, so the direct
   connection string won't work from Actions.
2. **GitHub**: push this repo, then add the secret `DATABASE_URL` (Settings → Secrets → Actions).
   Optional repo *variables*: `MIN_YEAR` (default `2026`) and `MAX_DB_MB` (default `450`).
3. Run the workflow once by hand (Actions → *Scrape NDCA Premier results* → Run workflow).
   The schema is created automatically. After that it runs daily and only re-scrapes
   competitions whose results were published or republished since the last run.

The first backfill takes several runs. Each run stops starting new competitions after
`--max-minutes` (default 330, under GitHub's 6-hour cap), or once the database reaches
`--max-db-mb`. Each competition is written in one transaction, so an interrupted run never
leaves partial data.

## Running locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m ndca preview --comp 1488          # no DB: prints what would be stored
export DATABASE_URL='postgresql://...'
.venv/bin/python -m ndca sync --min-year 2026 --limit 3
.venv/bin/python -m ndca sync --comp 1488 --force     # re-scrape one competition
.venv/bin/python -m ndca evaluate --set prior=1       # rating accuracy, current vs. a variant
```

## Cost and size

- About 1 request per event that passes the name filter, plus 1 per dancer. Utah DanceSport
  2026 takes ~585 requests (~1.5 min), Emerald Ball 2026 ~2,000 (~9 min).
- About 5 MB per large amateur competition, mostly `marks`. Pro-am-heavy competitions store
  much less, since most of their events are skipped. 2026 has 111 competitions with results.
- Not covered: ~1,000 older competitions that publish results only through the "program"
  feed (`Publish_Program_Results`), which has a different format.
