-- NDCA Premier results schema (amateur + professional couple events only).
-- Idempotent: safe to run at the start of every pipeline run.
--
-- People: ndcapremier's competitor IDs ("A863") are local to one competition's
-- scoring database. Their profiles carry a global Server_ID, which identifies a
-- person across competitions even when the entered name differs (e.g. "John" vs
-- "Jack"). people is keyed on that; person_aliases maps each (competition, local id).

create table if not exists competitions (
    comp_year_id          integer primary key,      -- the "cyi" URL parameter
    competition_id        integer not null,          -- same across years of one competition
    name                  text not null,
    year                  integer,
    start_date            date,
    end_date              date,
    city                  text,
    state                 text,
    organizers            text,
    website               text,
    results_published_at  timestamp,                 -- as reported by the site
    scraped_published_at  timestamp,                 -- publish date of the version we stored
    last_scraped_at       timestamptz,
    events_listed         integer,                   -- every event the site lists
    events_kept           integer,                   -- amateur/professional events stored
    events_skipped        jsonb,                     -- {"pro_am": n, "show": n, ...}
    scrape_error          text
);

create table if not exists people (
    person_id      bigint generated always as identity primary key,
    server_id      bigint unique,                    -- ndcapremier global person id (null for ~20%)
    ndca_number    integer,                          -- from the Premier leaderboard, when ranked
    first_name     text,                             -- as entered at their most recent competition
    last_name      text,
    full_name      text,
    name_key       text,                             -- normalized; used only when server_id is null
    gender         text,
    pro_am_status  text,                             -- 'A' / 'P' at most recent competition
    studio         text,
    last_seen_on   date
);
create index if not exists people_name_key_idx on people (name_key);
-- Name as listed on the Premier leaderboard (e.g. "Jack S Leonard"), which can differ from entry names.
alter table people add column if not exists ndca_name text;

create table if not exists person_aliases (
    comp_year_id   integer not null references competitions on delete cascade,
    competitor_id  text not null,                    -- local id, e.g. 'A863'
    person_id      bigint not null references people,
    first_name     text,                             -- name as entered at this competition
    last_name      text,
    pro_am_status  text,
    studio         text,                             -- "Keywords" at this competition
    primary key (comp_year_id, competitor_id)
);
create index if not exists person_aliases_person_idx on person_aliases (person_id);

create table if not exists judges (
    judge_id   integer generated always as identity primary key,
    name_key   text not null unique,                 -- judges have no global id; matched by name
    first_name text,
    last_name  text,
    full_name  text
);

-- Which judges sat on each competition's panel, with their letter there.
create table if not exists competition_judges (
    comp_year_id   integer not null references competitions on delete cascade,
    judge_id       integer not null references judges,
    judge_letter   text,
    primary key (comp_year_id, judge_id)
);

create table if not exists dances (
    dance_id      integer generated always as identity primary key,
    name          text not null unique,              -- "Amer. Cha Cha", "Waltz", ...
    abbreviation  text
);

create table if not exists events (
    comp_year_id    integer not null references competitions on delete cascade,
    event_id        integer not null,
    name            text,
    heat            text,
    classification  text,                            -- Single / Multi (dance)
    floor           text,
    entries         integer,
    category        text,                            -- amateur / professional / open (both)
    primary key (comp_year_id, event_id)
);
-- Parsed from the event name by ndca/divisions.py (refreshed by the scraper every run).
alter table events add column if not exists style text;       -- Latin / Standard / Smooth / Rhythm / Multi-style / Other
alter table events add column if not exists level text;       -- Championship / Pre-Championship / Novice / Rising Star / Syllabus
alter table events add column if not exists age_group text;   -- Adult / Collegiate / Youth / Junior / Pre-teen / Senior I-IV

create table if not exists rounds (
    comp_year_id    integer not null,
    event_id        integer not null,
    round_id        integer not null,
    round_order     integer not null,                -- 0 = first round
    name            text,                            -- Round 1 / Quarter-Final / Semi-Final / Final
    starts_at       timestamp,
    scoring_method  text,                            -- Prelims (recall marks) / Skated (placements)
    primary key (comp_year_id, event_id, round_id),
    foreign key (comp_year_id, event_id) references events on delete cascade
);

-- A couple entry at one competition (stable across that competition's events).
create table if not exists couples (
    comp_year_id   integer not null references competitions on delete cascade,
    couple_id      text not null,                    -- local id, e.g. 'C4'
    leader_id      bigint references people,         -- first listed partner
    follower_id    bigint references people,         -- second listed partner
    bib            text,
    primary key (comp_year_id, couple_id)
);
create index if not exists couples_leader_idx on couples (leader_id);
create index if not exists couples_follower_idx on couples (follower_id);

-- One judge's mark for one couple in one dance of one round.
--   Prelims: 1 = recalled, 0 = not.   Skated (finals): placement 1..n.
create table if not exists marks (
    comp_year_id   integer not null,
    event_id       integer not null,
    round_id       integer not null,
    dance_id       integer not null references dances,
    judge_id       integer not null references judges,
    couple_id      text not null,
    mark           smallint not null,
    primary key (comp_year_id, event_id, round_id, dance_id, couple_id, judge_id),
    foreign key (comp_year_id, event_id, round_id) references rounds on delete cascade,
    foreign key (comp_year_id, couple_id) references couples on delete cascade
);
create index if not exists marks_judge_idx on marks (judge_id);

-- A couple's outcome in a round.
create table if not exists placements (
    comp_year_id   integer not null,
    event_id       integer not null,
    round_id       integer not null,
    couple_id      text not null,
    place          integer,                          -- final placement (Skated rounds)
    recalled       boolean,                          -- Prelims rounds
    total_marks    integer,                          -- Prelims: total recall marks
    tie_break      text,                             -- e.g. 'TIE' when placed by Rule 10/11
    primary key (comp_year_id, event_id, round_id, couple_id),
    foreign key (comp_year_id, event_id, round_id) references rounds on delete cascade,
    foreign key (comp_year_id, couple_id) references couples on delete cascade
);

-- A couple's placement in each individual dance of a final (skating system per dance).
create table if not exists dance_placements (
    comp_year_id   integer not null,
    event_id       integer not null,
    round_id       integer not null,
    dance_id       integer not null references dances,
    couple_id      text not null,
    place          integer,
    primary key (comp_year_id, event_id, round_id, dance_id, couple_id),
    foreign key (comp_year_id, event_id, round_id) references rounds on delete cascade,
    foreign key (comp_year_id, couple_id) references couples on delete cascade
);

create table if not exists penalties (
    comp_year_id   integer not null,
    event_id       integer not null,
    round_id       integer not null,
    dance_id       integer references dances,
    couple_id      text,
    adjustment     numeric,
    reason         text,
    foreign key (comp_year_id, event_id, round_id) references rounds on delete cascade
);

-- Every round each person danced, with partner and outcome.
create or replace view person_results as
select p.person_id, p.full_name, p.server_id, p.ndca_number,
       partner.full_name as partner_name,
       comp.comp_year_id, comp.name as competition, comp.start_date,
       e.event_id, e.name as event_name, e.category, e.entries,
       r.name as round_name, r.round_order, r.scoring_method,
       pl.place, pl.recalled, pl.total_marks, cp.couple_id, cp.bib
from people p
join couples cp on p.person_id in (cp.leader_id, cp.follower_id)
left join people partner on partner.person_id =
     case when cp.leader_id = p.person_id then cp.follower_id else cp.leader_id end
join placements pl on pl.comp_year_id = cp.comp_year_id and pl.couple_id = cp.couple_id
join rounds r on r.comp_year_id = pl.comp_year_id and r.event_id = pl.event_id and r.round_id = pl.round_id
join events e on e.comp_year_id = pl.comp_year_id and e.event_id = pl.event_id
join competitions comp on comp.comp_year_id = pl.comp_year_id;

-- Marks with readable names attached.
create or replace view marks_detail as
select m.comp_year_id, comp.name as competition, comp.start_date,
       e.name as event_name, e.category, r.name as round_name, r.scoring_method,
       d.name as dance, j.full_name as judge, m.couple_id, cp.bib,
       l.full_name as leader, f.full_name as follower, m.mark,
       m.event_id, m.round_id
from marks m
join competitions comp on comp.comp_year_id = m.comp_year_id
join events e on e.comp_year_id = m.comp_year_id and e.event_id = m.event_id
join rounds r on r.comp_year_id = m.comp_year_id and r.event_id = m.event_id and r.round_id = m.round_id
join dances d on d.dance_id = m.dance_id
join judges j on j.judge_id = m.judge_id
join couples cp on cp.comp_year_id = m.comp_year_id and cp.couple_id = m.couple_id
left join people l on l.person_id = cp.leader_id
left join people f on f.person_id = cp.follower_id;

-- Single-dance events are no longer kept (mostly pro-am syllabus heats). Remove any stored
-- before that rule; rounds, marks and placements go with them (on delete cascade).
-- A no-op once they're gone. The first run deletes a lot of marks, so lift the statement
-- timeout for this transaction (outside a transaction, e.g. the SQL editor, it's just a warning).
set local statement_timeout = 0;
with gone as (
    delete from events where classification = 'Single' returning comp_year_id
)
update competitions c
set events_kept = (select count(*) from events e where e.comp_year_id = c.comp_year_id)
where c.comp_year_id in (select distinct comp_year_id from gone);

-- Couple ratings for the leaderboard (ndca/ratings.py), rebuilt by the scraper on every run.
create table if not exists couple_ratings (
    year           integer not null,
    status         text not null,                    -- amateur / professional
    style          text not null,                    -- Standard / Latin / Smooth / Rhythm / Multi-style
    age_group      text not null,                    -- Adult, Youth, Senior I, ... or 'All ages'
    leader_id      bigint not null references people,
    follower_id    bigint not null references people,
    leader_name    text,
    follower_name  text,
    rating         numeric(6,1) not null,            -- Elo scale: 1500 = average
    rank           integer not null,                 -- within (year, status, style, age_group, board)
    events         integer not null,
    finals         integer not null,
    wins           integer not null,
    beat           integer not null,                 -- head-to-heads: couples finished ahead of
    lost_to        integer not null,                 -- couples finished behind
    last_competed  date,
    primary key (year, status, style, age_group, leader_id, follower_id)
);
-- board: which leaderboard the row is listed on (Championship / Pre-Champ & Novice).
alter table couple_ratings add column if not exists board text not null default 'Championship';
alter table couple_ratings drop constraint if exists couple_ratings_pkey;
alter table couple_ratings add primary key (year, status, style, age_group, board, leader_id, follower_id);
alter table couple_ratings add column if not exists competitions integer not null default 0;
create index if not exists couple_ratings_leader_idx on couple_ratings (leader_id);
create index if not exists couple_ratings_follower_idx on couple_ratings (follower_id);

-- Every rated couple per division (not only those listed on a leaderboard), for predictions.
create table if not exists couple_strengths (
    year           integer not null,
    status         text not null,
    style          text not null,
    age_group      text not null,
    leader_id      bigint not null references people,
    follower_id    bigint not null references people,
    leader_name    text,
    follower_name  text,
    rating         numeric(6,1) not null,
    competitions   integer not null,
    last_competed  date,
    primary key (year, status, style, age_group, leader_id, follower_id)
);
