-- Analysis views and functions over the results tables. Loaded after schema.sql on every run;
-- sql/security.sql runs after this to make everything read-only for the public website.
-- Example queries using them are in sql/examples.sql.
--
-- Conventions
--   * "score": where a couple finished in an event, scaled to 1.0 = won and 0.0 = last,
--     so events of different sizes can be compared or averaged.
--   * "deviation": a judge's mark minus the average of the OTHER judges' marks for the same
--     couple in the same dance. In finals, negative = the judge placed the couple better
--     than the rest of the panel did. In prelims, positive = the judge recalled them more.
--   * Materialized views are precomputed (Supabase stops public API queries after ~3s);
--     the scraper calls refresh_analysis() after loading new results.
--   * security_invoker: plain views use the querying user's permissions (Supabase best practice).

-- Drop everything this file creates (views or materialized views, whichever they are now).
do $$
declare r record;
begin
    for r in
        select c.relname, c.relkind
        from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = 'public'
          and c.relname in ('couple_event_results', 'person_event_results', 'person_season_summary',
                            'final_marks', 'prelim_marks', 'judge_final_agreement',
                            'judge_recall_agreement', 'judge_person_marks', 'judge_studio_marks',
                            'event_rounds')
    loop
        if r.relkind = 'm' then
            execute format('drop materialized view if exists public.%I cascade', r.relname);
        elsif r.relkind = 'v' then
            execute format('drop view if exists public.%I cascade', r.relname);
        end if;
    end loop;
end $$;
drop function if exists judge_person_marks(bigint), head_to_head(bigint, bigint),
    search_people(text, integer), refresh_analysis();


-- One row per couple per event: how far they got and where they finished.  [precomputed]
create materialized view couple_event_results as
with round_sizes as (
    select r.comp_year_id, r.event_id, r.round_id, r.round_order, r.scoring_method,
           count(p.couple_id) as n_couples
    from rounds r
    left join placements p
      on p.comp_year_id = r.comp_year_id and p.event_id = r.event_id and p.round_id = r.round_id
    group by r.comp_year_id, r.event_id, r.round_id, r.round_order, r.scoring_method
), rounds_ranked as (
    select rs.*,
           lead(n_couples) over w                 as next_round_couples,
           max(round_order) over w2               as last_round_order,
           first_value(n_couples) over w          as field_size,
           count(*) over w2                       as rounds_in_event
    from round_sizes rs
    window w  as (partition by comp_year_id, event_id order by round_order),
           w2 as (partition by comp_year_id, event_id)
), couple_rounds as (
    select p.comp_year_id, p.event_id, p.couple_id,
           max(r.round_order)                                           as furthest_round_order,
           count(*)                                                     as rounds_danced,
           count(*) filter (where r.scoring_method = 'Prelims')         as prelim_rounds,
           count(*) filter (where p.recalled)                           as recalls
    from placements p
    join rounds r on r.comp_year_id = p.comp_year_id and r.event_id = p.event_id and r.round_id = p.round_id
    group by p.comp_year_id, p.event_id, p.couple_id
), placed as (
    select cr.*, rr.field_size, rr.rounds_in_event, r.name as furthest_round,
           (cr.furthest_round_order = rr.last_round_order) as made_final,
           p.place,
           -- Couples cut in a prelim share the places below everyone who advanced (midpoint).
           case when cr.furthest_round_order = rr.last_round_order then p.place::numeric
                else coalesce(rr.next_round_couples, 0) + (rr.n_couples - coalesce(rr.next_round_couples, 0) + 1) / 2.0
           end as approx_place_exact
    from couple_rounds cr
    join rounds_ranked rr
      on rr.comp_year_id = cr.comp_year_id and rr.event_id = cr.event_id and rr.round_order = cr.furthest_round_order
    join rounds r
      on r.comp_year_id = rr.comp_year_id and r.event_id = rr.event_id and r.round_id = rr.round_id
    left join placements p
      on p.comp_year_id = cr.comp_year_id and p.event_id = cr.event_id
     and p.round_id = rr.round_id and p.couple_id = cr.couple_id
)
select comp_year_id, event_id, couple_id, field_size, rounds_in_event, rounds_danced,
       prelim_rounds, recalls, furthest_round, made_final,
       case when made_final then place end                              as final_place,
       round(approx_place_exact, 1)                                     as approx_place,
       case when field_size > 1 then round(1 - (approx_place_exact - 1) / (field_size - 1), 3) end as score
from placed;
create unique index on couple_event_results (comp_year_id, event_id, couple_id);
create index on couple_event_results (comp_year_id, couple_id);


-- Each round of an event: how many couples danced it, and how many judges and dances it had
-- (the Predict page uses an event's real structure).
create view event_rounds with (security_invoker = true) as
select r.comp_year_id, r.event_id, r.round_id, r.round_order, r.name as round_name, r.scoring_method,
       (select count(*) from placements p
         where p.comp_year_id = r.comp_year_id and p.event_id = r.event_id and p.round_id = r.round_id) as couples,
       (select count(distinct m.judge_id) from marks m
         where m.comp_year_id = r.comp_year_id and m.event_id = r.event_id and m.round_id = r.round_id) as judges,
       (select count(distinct m.dance_id) from marks m
         where m.comp_year_id = r.comp_year_id and m.event_id = r.event_id and m.round_id = r.round_id) as dances
from rounds r;


-- The same, once per dancer (leaders and followers both get a row), with names and dates.
create view person_event_results with (security_invoker = true) as
select v.person_id, me.full_name, me.server_id, v.role, v.partner_id, partner.full_name as partner_name,
       comp.comp_year_id, comp.name as competition, comp.start_date, comp.year,
       e.event_id, e.name as event_name, e.category, e.style, e.level, e.age_group,
       cer.couple_id, cer.field_size, cer.furthest_round, cer.made_final, cer.final_place,
       cer.approx_place, cer.score, cer.prelim_rounds, cer.recalls
from couple_event_results cer
join couples c on c.comp_year_id = cer.comp_year_id and c.couple_id = cer.couple_id
cross join lateral (values (c.leader_id, c.follower_id, 'leader'),
                           (c.follower_id, c.leader_id, 'follower')) as v(person_id, partner_id, role)
join people me on me.person_id = v.person_id
left join people partner on partner.person_id = v.partner_id
join competitions comp on comp.comp_year_id = cer.comp_year_id
join events e on e.comp_year_id = cer.comp_year_id and e.event_id = cer.event_id;


-- One row per dancer per year.  [precomputed]
create materialized view person_season_summary as
select person_id, full_name, server_id, year,
       count(distinct comp_year_id)                                 as competitions,
       count(*)                                                     as events,
       count(*) filter (where made_final)                           as finals,
       count(*) filter (where final_place = 1)                      as wins,
       round(avg(final_place) filter (where made_final), 2)         as avg_final_place,
       round(avg(score), 3)                                         as avg_score,
       round(sum(recalls)::numeric / nullif(sum(prelim_rounds), 0), 3) as recall_rate,
       count(distinct partner_id)                                   as partners
from person_event_results
group by person_id, full_name, server_id, year;
create unique index on person_season_summary (person_id, year);
create index on person_season_summary (year, avg_score desc);


-- Every final mark with the rest of the panel's view of the same couple in the same dance.
create view final_marks with (security_invoker = true) as
select m.comp_year_id, m.event_id, m.round_id, m.dance_id, m.couple_id, m.judge_id, m.mark,
       dp.place                                                     as dance_place,
       count(*) over couple_w                                       as n_judges,
       count(*) over judge_w                                        as n_couples,
       round((sum(m.mark) over couple_w - m.mark)::numeric
             / nullif(count(*) over couple_w - 1, 0), 3)            as others_avg
from marks m
join rounds r on r.comp_year_id = m.comp_year_id and r.event_id = m.event_id
             and r.round_id = m.round_id and r.scoring_method = 'Skated'
left join dance_placements dp
  on dp.comp_year_id = m.comp_year_id and dp.event_id = m.event_id and dp.round_id = m.round_id
 and dp.dance_id = m.dance_id and dp.couple_id = m.couple_id
window couple_w as (partition by m.comp_year_id, m.event_id, m.round_id, m.dance_id, m.couple_id),
       judge_w  as (partition by m.comp_year_id, m.event_id, m.round_id, m.dance_id, m.judge_id);


-- Every prelim (recall) mark with the panel's recall rate for that couple in that dance.
create view prelim_marks with (security_invoker = true) as
select m.comp_year_id, m.event_id, m.round_id, m.dance_id, m.couple_id, m.judge_id, m.mark,
       p.recalled,
       count(*) over couple_w                                       as n_judges,
       round((sum(m.mark) over couple_w - m.mark)::numeric
             / nullif(count(*) over couple_w - 1, 0), 3)            as others_recall_rate
from marks m
join rounds r on r.comp_year_id = m.comp_year_id and r.event_id = m.event_id
             and r.round_id = m.round_id and r.scoring_method = 'Prelims'
left join placements p
  on p.comp_year_id = m.comp_year_id and p.event_id = m.event_id
 and p.round_id = m.round_id and p.couple_id = m.couple_id
window couple_w as (partition by m.comp_year_id, m.event_id, m.round_id, m.dance_id, m.couple_id);


-- How closely each judge's final placements match the rest of the panel.  [precomputed]
create materialized view judge_final_agreement as
select j.judge_id, j.full_name as judge,
       count(distinct fm.comp_year_id)                              as competitions,
       count(distinct (fm.comp_year_id, fm.event_id, fm.round_id))  as finals,
       count(*)                                                     as marks,
       round(avg(abs(fm.mark - fm.others_avg)), 2)                  as avg_abs_deviation,
       -- scaled by final size, so a 1-place miss in a 3-couple final counts more than in an 8-couple one
       round(avg(abs(fm.mark - fm.others_avg) / nullif(fm.n_couples - 1, 0)), 3) as avg_abs_deviation_scaled,
       round(avg((fm.mark = fm.dance_place)::int), 3)               as pct_matches_result,
       round(avg((abs(fm.mark - fm.dance_place) <= 1)::int), 3)     as pct_within_one_of_result
from final_marks fm
join judges j on j.judge_id = fm.judge_id
where fm.n_judges > 1
group by j.judge_id, j.full_name;
create unique index on judge_final_agreement (judge_id);


-- How often each judge's recall marks agree with who actually got recalled.  [precomputed]
create materialized view judge_recall_agreement as
select j.judge_id, j.full_name as judge,
       count(distinct pm.comp_year_id)                              as competitions,
       count(*)                                                     as marks,
       round(avg(pm.mark), 3)                                       as recall_rate,
       round(avg(pm.others_recall_rate), 3)                         as panel_recall_rate,
       round(avg(((pm.mark = 1) = pm.recalled)::int), 3)            as pct_agrees_with_result,
       round(avg((pm.mark = 1 and not pm.recalled)::int), 3)        as pct_recalled_but_cut,
       round(avg((pm.mark = 0 and pm.recalled)::int), 3)            as pct_not_recalled_but_advanced
from prelim_marks pm
join judges j on j.judge_id = pm.judge_id
where pm.recalled is not null and pm.n_judges > 1
group by j.judge_id, j.full_name;
create unique index on judge_recall_agreement (judge_id);


-- How each judge marks couples from each studio compared with the rest of the panel.  [precomputed]
-- Studio = the leader's studio as entered at that competition (free text, so spellings vary).
create materialized view judge_studio_marks as
with per_mark as (
    select fm.judge_id, fm.comp_year_id, 'final' as kind, (fm.mark - fm.others_avg) as deviation,
           fm.couple_id
    from final_marks fm where fm.n_judges > 1
    union all
    select pm.judge_id, pm.comp_year_id, 'prelim', (pm.mark - pm.others_recall_rate), pm.couple_id
    from prelim_marks pm where pm.n_judges > 1
)
select pm.judge_id, j.full_name as judge, s.studio,
       count(distinct pm.comp_year_id)                              as competitions,
       count(distinct (pm.comp_year_id, pm.couple_id))              as couples,
       count(*) filter (where kind = 'final')                       as final_marks,
       round(avg(deviation) filter (where kind = 'final'), 2)       as final_deviation,
       count(*) filter (where kind = 'prelim')                      as prelim_marks,
       round(avg(deviation) filter (where kind = 'prelim'), 3)      as recall_deviation
from per_mark pm
join couples c on c.comp_year_id = pm.comp_year_id and c.couple_id = pm.couple_id
join lateral (
    select pa.studio from person_aliases pa
    where pa.comp_year_id = c.comp_year_id and pa.person_id = c.leader_id
    limit 1
) s on s.studio is not null
join judges j on j.judge_id = pm.judge_id
group by pm.judge_id, j.full_name, s.studio;
create unique index on judge_studio_marks (judge_id, studio);


-- How each judge marks one dancer compared with the rest of the panel.
-- Only reads that dancer's own rounds, so it stays fast however much data there is.
--   select * from judge_person_marks(248);   (or via the API: rpc('judge_person_marks', {p_person_id: 248}))
create function judge_person_marks(p_person_id bigint)
returns table (judge_id integer, judge text, competitions bigint,
               final_marks bigint, final_deviation numeric,
               prelim_marks bigint, recall_deviation numeric)
language sql stable security invoker as $$
    with my_rounds as (
        select distinct p.comp_year_id, p.event_id, p.round_id, p.couple_id
        from couples c
        join placements p on p.comp_year_id = c.comp_year_id and p.couple_id = c.couple_id
        where p_person_id in (c.leader_id, c.follower_id)
    ), scored as (
        select mk.comp_year_id, mk.judge_id, mk.mark, r.scoring_method,
               count(*) over w                                                   as n_judges,
               (sum(mk.mark) over w - mk.mark)::numeric / nullif(count(*) over w - 1, 0) as others_avg
        from my_rounds mr
        join marks mk on mk.comp_year_id = mr.comp_year_id and mk.event_id = mr.event_id
                     and mk.round_id = mr.round_id and mk.couple_id = mr.couple_id
        join rounds r on r.comp_year_id = mk.comp_year_id and r.event_id = mk.event_id and r.round_id = mk.round_id
        window w as (partition by mk.comp_year_id, mk.event_id, mk.round_id, mk.dance_id, mk.couple_id)
    )
    select j.judge_id, j.full_name, count(distinct s.comp_year_id),
           count(*) filter (where s.scoring_method = 'Skated'),
           round(avg(s.mark - s.others_avg) filter (where s.scoring_method = 'Skated'), 2),
           count(*) filter (where s.scoring_method = 'Prelims'),
           round(avg(s.mark - s.others_avg) filter (where s.scoring_method = 'Prelims'), 3)
    from scored s
    join judges j on j.judge_id = s.judge_id
    where s.n_judges > 1
    group by j.judge_id, j.full_name
$$;


-- Every event two dancers both danced in, and who finished higher.
create function head_to_head(p_a bigint, p_b bigint)
returns table (comp_year_id integer, competition text, start_date date, event_id integer,
               event_name text, a_partner text, a_place numeric, a_round text,
               b_partner text, b_place numeric, b_round text, higher text)
language sql stable security invoker as $$
    select a.comp_year_id, a.competition, a.start_date, a.event_id, a.event_name,
           a.partner_name, a.approx_place, a.furthest_round,
           b.partner_name, b.approx_place, b.furthest_round,
           case when a.couple_id = b.couple_id then 'partners'
                when a.approx_place < b.approx_place then 'a'
                when b.approx_place < a.approx_place then 'b' else 'tie' end
    from person_event_results a
    join person_event_results b on b.comp_year_id = a.comp_year_id and b.event_id = a.event_id
    where a.person_id = p_a and b.person_id = p_b
    order by a.start_date, a.event_name
$$;


-- Find people by any name they've competed under, or their leaderboard name
-- (e.g. "Jack Leonard" finds John Leonard, listed on the leaderboard as "Jack S Leonard").
create function search_people(q text, max_results integer default 20)
returns table (person_id bigint, full_name text, server_id bigint, studio text,
               last_seen_on date, other_names text, competitions bigint)
-- other_names: other names entered at competitions, plus the leaderboard name if different
language sql stable security invoker as $$
    with pattern as (
        select '%' || regexp_replace(trim(q), '\s+', '%', 'g') || '%' as pat
    ), hits as (
        select p.person_id from people p, pattern
        where p.full_name ilike pattern.pat or p.ndca_name ilike pattern.pat
        union
        select pa.person_id from person_aliases pa, pattern
        where concat_ws(' ', pa.first_name, pa.last_name) ilike pattern.pat
    )
    select p.person_id, p.full_name, p.server_id, p.studio, p.last_seen_on,
           (select string_agg(distinct n, ', ')
              from (select concat_ws(' ', pa.first_name, pa.last_name) as n
                      from person_aliases pa where pa.person_id = p.person_id
                    union all select p.ndca_name) names
             where n is not null and n <> p.full_name),
           (select count(distinct pa.comp_year_id) from person_aliases pa where pa.person_id = p.person_id)
    from hits h join people p on p.person_id = h.person_id
    where length(trim(q)) >= 2
    order by p.last_seen_on desc nulls last, p.full_name
    limit least(greatest(max_results, 1), 50)
$$;


-- Recompute the precomputed views. Called by the scraper after loading new results.
create function refresh_analysis() returns void language plpgsql as $$
begin
    refresh materialized view couple_event_results;      -- first: person_season_summary reads it
    refresh materialized view person_season_summary;
    refresh materialized view judge_final_agreement;
    refresh materialized view judge_recall_agreement;
    refresh materialized view judge_studio_marks;
end $$;
