-- Ready-to-run analysis queries. Paste one at a time into the Supabase SQL editor.
-- The views they use are defined in sql/analysis.sql.
--
-- Most examples look at one dancer, by Server_ID (the global id; 21577 = John/Jack Leonard).
-- Find anyone's with:
select person_id, server_id, full_name, studio, last_seen_on
from people where full_name ilike '%leonard%' order by last_seen_on desc;


-- 1. A dancer's results, event by event -----------------------------------------------
--    score: 1.0 = won, 0.0 = last. approx_place: couples cut in a prelim share the
--    places below everyone who advanced (e.g. cut from 23 to 13 -> 18.5).
select start_date, competition, event_name, partner_name, field_size,
       furthest_round, final_place, approx_place, score
from person_event_results
where server_id = 21577
order by start_date, event_name;


-- 2. A dancer's season at a glance ------------------------------------------------------
select year, competitions, events, finals, wins, avg_final_place, avg_score, recall_rate, partners
from person_season_summary
where server_id = 21577
order by year;


-- 3. Leaderboard: most consistent dancers this season (min 5 events) -------------------
select full_name, competitions, events, finals, wins, avg_score, recall_rate
from person_season_summary
where year = 2026 and events >= 5
order by avg_score desc
limit 25;


-- 4. Which judges like you, and which don't ---------------------------------------------
--    recall_deviation: + = this judge recalls you more often than the rest of the panel.
--    final_deviation:  - = this judge places you better than the rest of the panel.
--    Treat anything under ~20 marks as noise.
select judge, competitions, prelim_marks, recall_deviation, final_marks, final_deviation
from judge_person_marks
where person_id = (select person_id from people where server_id = 21577)
  and prelim_marks + final_marks >= 10
order by recall_deviation desc nulls last;


-- 5. Every mark you got in one event, judge by judge -------------------------------------
select round_name, dance, judge, mark
from marks_detail
where comp_year_id = 1488                       -- Utah DanceSport Challenge 2026
  and 21577 in (select server_id from people where full_name in (leader, follower))
  and event_name ilike 'Adult Pre-Championship Smooth%'
order by round_name, dance, judge;


-- 6. Judges ranked by agreement with the rest of the panel ------------------------------
--    Finals: avg_abs_deviation_scaled = how far off the panel, adjusted for final size.
select judge, competitions, finals, marks, avg_abs_deviation, avg_abs_deviation_scaled,
       pct_matches_result, pct_within_one_of_result
from judge_final_agreement
where marks >= 100
order by avg_abs_deviation_scaled;

--    Recalls: how often the judge's recall marks matched who actually advanced.
select judge, competitions, marks, recall_rate, panel_recall_rate,
       pct_agrees_with_result, pct_recalled_but_cut, pct_not_recalled_but_advanced
from judge_recall_agreement
where marks >= 200
order by pct_agrees_with_result desc;


-- 7. Does a judge favour (or mark down) particular studios? -----------------------------
--    Positive recall_deviation / negative final_deviation = kinder than the rest of the panel.
--    Studio names are free text, so the same studio can appear under several spellings.
select judge, studio, competitions, couples, prelim_marks, recall_deviation, final_marks, final_deviation
from judge_studio_marks
where prelim_marks + final_marks >= 50
order by abs(recall_deviation) desc
limit 30;


-- 8. Head to head: every event two dancers were both in, and who finished higher --------
--    Returns nothing if they never danced in the same event.
with a as (select * from person_event_results where server_id = 21577),
     b as (select * from person_event_results where full_name = 'Samuel Lamph')
select a.start_date, a.competition, a.event_name,
       a.approx_place as a_place, b.approx_place as b_place,
       case when a.approx_place < b.approx_place then 'A' when b.approx_place < a.approx_place then 'B' else 'tie' end as higher
from a join b on a.comp_year_id = b.comp_year_id and a.event_id = b.event_id
order by a.start_date;


-- 9. Your partners: how you do with each -------------------------------------------------
select partner_name, count(*) as events, count(distinct comp_year_id) as competitions,
       round(avg(score), 3) as avg_score,
       count(*) filter (where made_final) as finals
from person_event_results
where server_id = 21577
group by partner_name
order by events desc;


-- 10. Judge names that MIGHT be the same person (check by hand) -------------------------
--     Judges have no global id, so a spelling change ("Dan" / "Daniel") splits them.
--     This also lists different people who share a last name (e.g. married couples),
--     so treat it as a list of candidates, not merges.
select a.full_name, b.full_name, a.judge_id, b.judge_id
from judges a join judges b on a.judge_id < b.judge_id
where a.last_name = b.last_name
   or split_part(a.full_name, ' ', 1) = split_part(b.full_name, ' ', 1)
      and (a.last_name ilike '%' || b.last_name || '%' or b.last_name ilike '%' || a.last_name || '%')
order by a.last_name;
