# Work log

What was done on this project, when, and why. Newest entries at the bottom; open items at the end.
Commit hashes link each entry to the code.

---

## 2026-12-07: Pipeline, database and website

**Goal:** collect amateur and professional ballroom results from ndcapremier.com into a database
that can be analyzed, and publish a website to explore them.

- **Scraper** (`a872d8a`): a Python package (`ndca/`) that reads ndcapremier.com's results feeds
  and stores competitions, events, rounds, couples, judges and every judge's mark in Supabase
  Postgres. Scope is amateur and professional events only; pro-am, show, mixed amateur and
  formation events are skipped. It runs daily on GitHub Actions and only re-scrapes competitions
  whose results changed.
- **Faster loading** (`18dd63e`): people, judges and dances are now looked up in one batch per
  competition, cutting a competition's save from ~580 queries to ~10.
- **Analysis views** (`d51fc47`): couple and dancer results with a 0–1 score comparable across event
  sizes, season summaries, and how each judge's marks compare with the rest of the panel.
- **Website** (`55e81dc`, `50fa528`, `afeb3cc`): a static GitHub Pages site
  (<https://jackjohn684.github.io/compdata/>) with dancer results, "judges & me", head to head,
  event marks grids, a leaderboard and judge agreement. It reads the database directly with the
  public (publishable) key.
- **Security:** the database is read-only for the public key (row-level security plus no write
  grants, re-applied on every run). Verified with a write attempt that is refused.
- **People are matched across competitions** by ndcapremier's person ID, so name variants
  (e.g. "John" and "Jack" Leonard) are the same dancer.

## 2026-12-07: A real leaderboard

**Problem:** the first leaderboard ranked by number of wins, which rewards entering many small
events rather than being the best couple, and it couldn't be filtered.

- **Strength rating** (`6c47629`): couples are ranked by a Bradley-Terry rating (Elo scale, 1500 =
  average) fitted to every head-to-head in a season. Beating strong couples counts more than
  winning a small field, and results connect across competitions.
- **Filters:** season, amateur/professional, style (Latin, Standard, Smooth, Rhythm, Multi-style)
  and age group, parsed from event names (`ndca/divisions.py`).
- **Single-dance events dropped:** at many competitions these are mostly pro-am syllabus heats.
- **Duplicate couples fixed:** some dancers have more than one ndcapremier ID, so couples are also
  matched when both names match exactly.

## 2026-12-10: Rating refinements

Feedback from reviewing the rankings against known results:

- **Recall marks** (`3c961c9`): couples cut in the same round are ordered by how many recall
  marks they received, at half weight (a weaker signal than placing).
- **One result per competition:** if two couples met in several events at one competition
  (e.g. pre-champ and championship), a placement or round reached outranks a recall difference,
  and a split counts as a split.
- **Nationals:** head-to-heads between finalists of championship events at the U.S. National
  Amateur Championships count 3×.

## 2026-12-10: Leaderboard boards and Ohio Star Ball

- **Two boards per division** (`4ee3f33`): *Championship* and *Pre-Champ & Novice*, so couples who
  only dance restricted levels don't crowd the main leaderboard. Pre-champ, Under 21 and Youth
  results still count toward a couple's Adult rating.
- **Age-group parsing fixes:** "Senior 4-Dance" is not Senior IV, "Over 35" is Senior I,
  "AC-YA" is Youth.
- **Ohio Star Ball:** a major competition that is scored with CompMngr instead of NDCA Premier.
  Added a second scraper (`ndca/compmngr.py`) that reads CompMngr's published scoresheet file
  (51 amateur events and ~52,000 marks). Its professional events aren't published.

## 2026-12-10: Measuring rating accuracy

**Problem:** rating settings were being tuned by eye ("does the top 10 look right?").

- **Accuracy check** (`9606984`): `python -m ndca evaluate` (or the *Check rating accuracy*
  GitHub Action) hides each competition in turn, computes ratings from all other results, and
  checks how often the higher-rated couple actually finished ahead. It reports the share correct
  and the log loss (which penalizes confident wrong predictions), for all pairs, championship
  events and championship finals.
- **First results on live data (~47,000 pairs):** current settings 84.3% correct. A weaker
  "starting assumption" (prior 1) scored 85.6%, and giving big events slightly more weight
  scored 85.5%. The recall weight barely mattered. The nationals weight can't be judged by this
  test: hiding nationals to predict it also removes its weight.

## 2026-12-10: Leaderboard eligibility

- **Minimum competitions** (`6dd156b`): the leaderboard shows couples with results at 2+
  competitions by default (adjustable), since one competition can't show how a couple compares
  across the season.
- **Not-listed dancers:** dancers who aren't eligible (e.g. not from the US; the feed doesn't
  record nationality) are listed by hand in `ndca/ratings.py`. They're still rated, so results
  against them count, but they don't appear on the leaderboard. Started with Marco Sirocchi.

## 2026-12-10: Judge names, one board per couple, dancer filters

- **Ohio Star Ball judges named** (`d4d631c`): CompMngr numbers judges on the scoresheets; the
  "List of Judges" on its person page gives the names. All 77 judges are now named and linked to
  the same judges at NDCA Premier competitions (74 exact matches, 9 spelling fixes, 4 new).
- **One board per couple:** a couple who danced any championship event was also appearing on the
  Pre-Champ & Novice board because of a single pre-champ or rising star entry. Now each couple
  is on one board.
- **Dancer page filters:** events can be filtered by season, style, level (championship,
  pre-champ, rising star, novice, syllabus) and age group. Clicking a couple on the leaderboard
  opens each dancer's page already filtered to that board.

## 2026-12-11: Tuning the rating settings

Tested combinations of the two settings that helped, using the accuracy check (local copy of the
data, ~39,000 pairs):

| Settings | All pairs | Championship finals | Log loss |
|---|---|---|---|
| Current (prior 2, size 0.5) | 86.2% | 86.9% | 0.360 |
| prior 0.5, size 0.35 | 88.8% | 89.4% | 0.269 |
| **prior 0.25, size 0.35** | **89.3%** | **89.8%** | **0.263** |
| prior 0.1, size 0.35 | 89.6% | 90.1% | 0.277 |

prior 0.25 with size 0.35 is the best overall: about 3 points more accurate than the current
settings with fewer confident mistakes. Smaller priors are right slightly more often but
overconfident.

## 2026-12-11: New rating settings live; finals count double

- **Switched to prior 0.25, size 0.35** (`4ad145d`). On live data the accuracy check went from
  84.3% to **87.5%** of pairs predicted correctly.
- **Finals count 2×:** tested the idea that results between finalists should matter more.
  Championship-finals accuracy went from 89.8% to 90.3%, with no loss elsewhere, so it's on.
- **Recall margin** (counting a 15–14 recall-mark edge less than 15–6) was slightly worse, so it
  stays off: even narrow recall differences carry information.

## 2026-12-11: Does the judging panel matter?

Before building a prediction model, tested whether knowing who is judging improves predictions,
hiding each competition in turn:

| Model | Each judge's ordering of two finalists | Who finishes ahead |
|---|---|---|
| Ratings only | 75.1% | 74.2% |
| + each judge's lean toward each couple | 75.9% | 74.5% |
| + each judge's lean toward each studio | 75.5% | 74.6% |
| + both | 75.9% | 74.8% |

Judges' personal leans are real but small, and across a panel of 7–15 judges they mostly cancel
out. **Results are decided overwhelmingly by the couples, not by who is judging.** Studio leans
add nothing beyond per-couple leans.

## 2026-12-11: Event simulator

- **Skating system** (`ndca/skating.py`): Rules 5–11; reproduces 2,616 of 2,620 official finals
  from the judges' marks (the 4 differences look like data or scoring-software quirks).
- **Randomness measured from real marks** (927 finals): a judge's own view of a couple (0.47)
  and the couple's form on the day (0.43) are the biggest sources; dance-to-dance variation is
  tiny (0.08). Couples who dance one dance well usually dance them all well.
- **Simulator** (`ndca/predict.py`): runs an event round by round thousands of times and
  reports each couple's chance to win, make the final and finish in each place. Calibrated on 717
  past events using ratings from other competitions only:

  | Said | Won | | Said | Made final |
  |---|---|---|---|---|
  | 15% | 13% | | 15% | 12% |
  | 55% | 56% | | 55% | 55% |
  | 97% | 97% | | 85% | 84% |

- **Example:** Ohio Star Ball amateur Latin, predicted without its own results: the top four were
  predicted in exactly the order they finished, and the six most likely finalists were the six
  finalists.

## 2026-12-11: Predict page

- **Predict** on the website: choose a division, then load an event's entry list and real round
  structure, or build a field (search couples, "top 6/12/24 rated", unrated couples). It runs
  2,000 simulated events in the browser and shows each couple's chance to win, finish top 3 and
  make the final.
- The simulator was ported to JavaScript (`docs/sim.js`) and checked against the Python version:
  identical skating results on all 2,624 finals, same probabilities within random variation.
- New database objects: `couple_strengths` (every rated couple, for predictions) and
  `event_rounds` (couples, judges and dances in each round of an event).

---

## Open items

- [x] Switch the rating settings to prior 0.25, size 0.35 and confirm on live data.
- [x] Prediction model: tested the panel effect (small) and built a calibrated event simulator.
- [x] Predict page on the website: pick an event or build a field and see each couple's chances.
- [ ] Forecasts for upcoming competitions once entry lists are published.
- [ ] Junior I / Junior II aren't separated in age groups yet.
- [ ] Add more competitions that don't use NDCA Premier, if any.
