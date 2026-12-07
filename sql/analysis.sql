-- Analysis views over the results tables. Idempotent; loaded after schema.sql on every run.
-- Example queries using them are in sql/examples.sql.
--
-- Conventions
--   * "score": where a couple finished in an event, scaled to 1.0 = won and 0.0 = last,
--     so events of different sizes can be compared or averaged.
--   * "deviation": a judge's mark minus the average of the OTHER judges' marks for the same
--     couple in the same dance. In finals, negative = the judge placed the couple better
--     than the rest of the panel did. In prelims, positive = the judge recalled them more.
--   * security_invoker: the views use the querying user's permissions (Supabase best practice).

drop view if exists judge_person_marks, judge_studio_marks, judge_recall_agreement,
    judge_final_agreement, prelim_marks, final_marks, person_season_summary,
    person_event_results, couple_event_results cascade;


-- One row per couple per event: how far they got and where they finished.
create view couple_event_results with (security_invoker = true) as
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
)
select cr.comp_year_id, cr.event_id, cr.couple_id,
       rr.field_size, rr.rounds_in_event, cr.rounds_danced, cr.prelim_rounds, cr.recalls,
       r.name                                                           as furthest_round,
       (cr.furthest_round_order = rr.last_round_order)                  as made_final,
       case when cr.furthest_round_order = rr.last_round_order then p.place end as final_place,
       -- Couples cut in a prelim share the places below everyone who advanced (midpoint).
       round(case when cr.furthest_round_order = rr.last_round_order then p.place::numeric
            else coalesce(rr.next_round_couples, 0) + (rr.n_couples - coalesce(rr.next_round_couples, 0) + 1) / 2.0
       end, 1)                                                          as approx_place,
       case when rr.field_size > 1 then round(1 - (
            case when cr.furthest_round_order = rr.last_round_order then p.place::numeric
                 else coalesce(rr.next_round_couples, 0) + (rr.n_couples - coalesce(rr.next_round_couples, 0) + 1) / 2.0
            end - 1) / (rr.field_size - 1), 3)
       end                                                              as score
from couple_rounds cr
join rounds_ranked rr
  on rr.comp_year_id = cr.comp_year_id and rr.event_id = cr.event_id and rr.round_order = cr.furthest_round_order
join rounds r
  on r.comp_year_id = rr.comp_year_id and r.event_id = rr.event_id and r.round_id = rr.round_id
left join placements p
  on p.comp_year_id = cr.comp_year_id and p.event_id = cr.event_id
 and p.round_id = rr.round_id and p.couple_id = cr.couple_id;


-- The same, once per dancer (leaders and followers both get a row), with names and dates.
create view person_event_results with (security_invoker = true) as
select v.person_id, me.full_name, me.server_id, v.role, v.partner_id, partner.full_name as partner_name,
       comp.comp_year_id, comp.name as competition, comp.start_date, comp.year,
       e.event_id, e.name as event_name, e.category,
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


-- One row per dancer per year.
create view person_season_summary with (security_invoker = true) as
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


-- How closely each judge's final placements match the rest of the panel.
create view judge_final_agreement with (security_invoker = true) as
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


-- How often each judge's recall marks agree with who actually got recalled.
create view judge_recall_agreement with (security_invoker = true) as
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


-- How each judge marks each dancer compared with the rest of the panel.
create view judge_person_marks with (security_invoker = true) as
with per_mark as (
    select v.person_id, fm.judge_id, 'final' as kind,
           (fm.mark - fm.others_avg) as deviation, fm.comp_year_id
    from final_marks fm
    join couples c on c.comp_year_id = fm.comp_year_id and c.couple_id = fm.couple_id
    cross join lateral (values (c.leader_id), (c.follower_id)) v(person_id)
    where fm.n_judges > 1 and v.person_id is not null
    union all
    select v.person_id, pm.judge_id, 'prelim',
           (pm.mark - pm.others_recall_rate), pm.comp_year_id
    from prelim_marks pm
    join couples c on c.comp_year_id = pm.comp_year_id and c.couple_id = pm.couple_id
    cross join lateral (values (c.leader_id), (c.follower_id)) v(person_id)
    where pm.n_judges > 1 and v.person_id is not null
)
select pm.person_id, p.full_name, pm.judge_id, j.full_name as judge,
       count(distinct pm.comp_year_id)                              as competitions,
       count(*) filter (where kind = 'final')                       as final_marks,
       -- negative = this judge places you better than the other judges do
       round(avg(deviation) filter (where kind = 'final'), 2)       as final_deviation,
       count(*) filter (where kind = 'prelim')                      as prelim_marks,
       -- positive = this judge recalls you more often than the other judges do
       round(avg(deviation) filter (where kind = 'prelim'), 3)      as recall_deviation
from per_mark pm
join people p on p.person_id = pm.person_id
join judges j on j.judge_id = pm.judge_id
group by pm.person_id, p.full_name, pm.judge_id, j.full_name;


-- How each judge marks couples from each studio compared with the rest of the panel.
-- Studio = the leader's studio as entered at that competition (free text, so spellings vary).
create view judge_studio_marks with (security_invoker = true) as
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
