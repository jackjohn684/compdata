"""Couple ratings: a strength-based leaderboard.

Every event is turned into head-to-head results: a couple "beat" every couple that finished
below it (final placement, or got further before being cut) and "lost to" everyone above it.
Couples cut in the same round are ordered by their recall marks in that round, which counts
for less (RECALL_WEIGHT) because it's a weaker signal than placing or advancing.

Two couples get ONE result per competition (per division). When they met more than once, e.g.
in pre-champ and championship, a placement or round reached decides it over a recall-mark
difference; if both events gave a clear result and they split, it counts as a split. So a couple
who beats the pre-champ winner in the championship simply beat them at that competition.

From all of a season's head-to-head results within one division (amateur or professional,
style, age group), we fit a
Bradley-Terry model: the rating that best explains who finished ahead of whom. Beating strong
couples raises a rating more than beating weak ones, and results connect across competitions
(if A beats B in Utah and B beats C in Boston, A is likely stronger than C).

Ratings use the Elo scale: 1500 is an average couple, and a couple rated 200 points higher is
expected to finish ahead about 76% of the time (400 points: about 91%). Every couple also gets
PRIOR_GAMES virtual wins and losses against a 1500 couple, which keeps couples with very few
results from extreme values (and keeps the fit defined for couples who never lost).

Weighting: an event with n couples produces n-1 head-to-heads for each couple. Counting each
as a full game would make one big event outweigh several small ones and make single results
look far more certain than they are, so each head-to-head counts (n-1)**-SIZE_EXPONENT of a
game: a bigger event still counts more in total, but less than its number of head-to-heads.
Head-to-heads between two finalists of a championship-level event at the U.S. National Amateur
Championships count NATIONALS_FINAL_WEIGHT times as much: a national title means more than a
win elsewhere, but one result at nationals can still be outweighed by a season of others.

Leaderboards ("boards"): every division's ratings use all of its events, but a couple is LISTED
on the Championship board if they danced a championship-level event in that age group, and
otherwise on the Pre-Champ & Novice board if they danced a pre-champ, novice or rising star event.
Each couple is on one board only.
Youth and Under-21 events also count toward the Adult rating (FEEDS), so a couple's results
there matter, but they appear on the Adult boards only through their own adult events.

The same couple is recognised across competitions when both people match, OR both names match
exactly (ndcapremier sometimes gives a dancer a new Server_ID, which splits them in `people`).
Couples with a dancer in NOT_LISTED are rated but not listed.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field

from .divisions import age_group, level, style
from .parse import name_key

ALL_AGES = "All ages"
# PRIOR_GAMES and SIZE_EXPONENT were tuned with the accuracy check (ndca/evaluate.py, Dec 2026):
# 0.25 / 0.35 predicted unseen competitions ~3 points better than 2 / 0.5.
PRIOR_GAMES = 0.25         # virtual wins AND virtual losses against a 1500-rated couple
MAX_ITERATIONS = 1000
TOLERANCE = 1e-7
RECALL_WEIGHT = 0.5        # cut in the same round, ordered by recall marks
SIZE_EXPONENT = 0.35       # each head-to-head in an n-couple event counts (n-1)**-SIZE_EXPONENT
NATIONALS_FINAL_WEIGHT = 3.0
FINAL_WEIGHT = 2.0         # head-to-heads between two finalists (any event) count double:
                           # +0.5 points on championship finals in the accuracy check (Dec 2026)
RECALL_MARGIN = 0.0        # 1 = scale recall-mark results by the margin ((a - b) / a); 0 = off
NATIONALS = re.compile(r"\bU\.?\s*S\.?\s+National\s+Amateur", re.IGNORECASE)

Couple = tuple[int, int]   # (leader person_id, follower person_id)
CHAMPIONSHIP = "Championship"
RESTRICTED = "Pre-Champ & Novice"
BOARD_LEVELS = {"Championship": CHAMPIONSHIP, "Pre-Championship": RESTRICTED,
                "Novice": RESTRICTED, "Rising Star": RESTRICTED}   # Syllabus: no board
# Age groups whose events also count toward another age group's ratings.
FEEDS = {"Adult": ("Adult", "Collegiate", "Youth")}
# Dancers left off the leaderboards (e.g. not from the US). Their results still count, so
# beating them still helps a couple's rating; any couple they're part of just isn't listed.
NOT_LISTED = {name_key(n) for n in (
    "Marco Sirocchi",
)}
STATUSES = {"amateur": ("amateur",), "professional": ("professional",),
            "open": ("amateur", "professional")}   # event category -> leaderboards it counts for


@dataclass
class Result:
    """One couple's finish in one event."""
    year: int
    comp_year_id: int
    event_id: int
    event_name: str
    category: str              # amateur / professional / open
    start_date: object
    couple: Couple
    names: tuple[str, str]     # normalized (leader, follower) names
    approx_place: float        # lower is better; equal for couples cut in the same round
    final_place: int | None
    competition: str = ""
    recall_marks: int | None = None   # total recall marks in the last round they danced (if cut)


@dataclass
class CoupleStats:
    events: int = 0
    competitions: int = 0
    finals: int = 0
    wins: int = 0
    beat: int = 0
    lost_to: int = 0
    last_date: object = None
    rating: float = 1500.0


def _outcomes(results: list[Result]):
    """Yield (winner, loser, kind, weight) for every decided pair within one event.
    kind is 'place' (better placement or got further) or 'recall' (cut in the same round,
    more recall marks)."""
    first = results[0]
    base = (len(results) - 1) ** -SIZE_EXPONENT
    boost_final = (NATIONALS.search(first.competition or "") is not None
                   and level(first.event_name) == "Championship")
    ordered = sorted(results, key=lambda r: (r.approx_place, -(r.recall_marks or 0)))
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:
            if a.couple == b.couple:
                continue
            if b.approx_place > a.approx_place:
                both_final = a.final_place is not None and b.final_place is not None
                w = base * (FINAL_WEIGHT if both_final else 1)
                yield a.couple, b.couple, "place", w * (NATIONALS_FINAL_WEIGHT if boost_final and both_final else 1)
            elif (a.final_place is None and a.recall_marks is not None and b.recall_marks is not None
                  and a.recall_marks > b.recall_marks):
                margin = (a.recall_marks - b.recall_marks) / a.recall_marks
                yield a.couple, b.couple, "recall", base * RECALL_WEIGHT * (margin if RECALL_MARGIN else 1)


def fit(wins: dict[tuple[Couple, Couple], float], couples: set[Couple],
        start: dict[Couple, float] | None = None, tolerance: float = TOLERANCE) -> dict[Couple, float]:
    """Bradley-Terry strengths by minorization-maximization (Hunter 2004), with a prior of
    PRIOR_GAMES virtual wins and losses against a fixed opponent of strength 1.
    Returns Elo-scale ratings (1500 + 400*log10(strength)). `start` (Elo ratings) only
    speeds up convergence; the answer is the same."""
    idx = {c: i for i, c in enumerate(sorted(couples))}
    n = len(idx)
    won = [PRIOR_GAMES] * n
    games: dict[tuple[int, int], float] = defaultdict(float)  # (i, j) i<j -> games played
    for (w, l), k in wins.items():
        i, j = idx[w], idx[l]
        won[i] += k
        games[(min(i, j), max(i, j))] += k
    nbrs: list[list[tuple[int, float]]] = [[] for _ in range(n)]
    for (i, j), k in games.items():
        nbrs[i].append((j, k))
        nbrs[j].append((i, k))

    g = [10 ** (((start or {}).get(c, 1500.0) - 1500) / 400) for c in sorted(couples)]
    for _ in range(MAX_ITERATIONS):
        new = []
        for i in range(n):
            gi = g[i]
            denom = 2 * PRIOR_GAMES / (gi + 1.0)
            for j, k in nbrs[i]:
                denom += k / (gi + g[j])
            new.append(won[i] / denom)
        change = max(abs(math.log(a / b)) for a, b in zip(new, g)) if n else 0
        g = new
        if change < tolerance:
            break
    return {c: 1500 + 400 * math.log10(g[i]) for c, i in idx.items()}


@dataclass
class Division:
    year: int
    status: str                # amateur / professional
    style: str
    age_group: str
    stats: dict[Couple, CoupleStats] = field(default_factory=dict)
    boards: dict[str, set[Couple]] = field(default_factory=lambda: defaultdict(set))


def canonical_couples(results: list[Result]) -> dict[Couple, Couple]:
    """Map every couple id to one representative: entries are the same couple when both
    person ids match or both names match. The representative is the most recent entry."""
    parent: dict[object, object] = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in results:
        a, b = find(("id", r.couple)), find(("name", r.names))
        if a != b:
            parent[a] = b
    latest: dict[object, Result] = {}
    for r in results:
        root = find(("id", r.couple))
        if root not in latest or (r.start_date or "") > (latest[root].start_date or ""):
            latest[root] = r
    return {r.couple: latest[find(("id", r.couple))].couple for r in results}


def division_events(results: list[Result], canon: dict[Couple, Couple]):
    """Group events into divisions. Returns ({(year, status, style, age): [event results]},
    {division: {board: listed couples}})."""
    by_event: dict[tuple[int, int], list[Result]] = defaultdict(list)
    for r in results:
        by_event[(r.comp_year_id, r.event_id)].append(r)

    pools: dict[str, list[str]] = defaultdict(list)   # event age group -> divisions it counts in
    for target, sources in FEEDS.items():
        for src in sources:
            pools[src].append(target)

    divisions: dict[tuple[int, str, str, str], list[list[Result]]] = defaultdict(list)
    listed: dict[tuple[int, str, str, str], dict[str, set[Couple]]] = defaultdict(lambda: defaultdict(set))
    for rs in by_event.values():
        first = rs[0]
        st = style(first.event_name)
        if st == "Other" or len(rs) < 2:
            continue
        age = age_group(first.event_name)
        board = BOARD_LEVELS.get(level(first.event_name))
        for status in STATUSES.get(first.category, ()):
            for target in {age, ALL_AGES, *pools.get(age, [])}:
                divisions[(first.year, status, st, target)].append(rs)
            if board:
                for target in (age, ALL_AGES):
                    listed[(first.year, status, st, target)][board].update(canon[r.couple] for r in rs)
    # One board per couple: anyone who danced a championship event is a championship couple,
    # even if they also entered a pre-champ or rising star event.
    for boards in listed.values():
        boards[RESTRICTED] -= boards[CHAMPIONSHIP]
    return divisions, listed


Meetings = dict[tuple[int, Couple, Couple], list[tuple[Couple, str, float]]]


def meetings(events: list[list[Result]], canon: dict[Couple, Couple]) -> Meetings:
    """(competition, couple a, couple b) -> every outcome between them there (a < b)."""
    met: Meetings = defaultdict(list)
    for rs in events:
        for w, l, kind, weight in _outcomes(rs):
            w, l = canon[w], canon[l]
            if w != l:
                met[(rs[0].comp_year_id, min(w, l), max(w, l))].append((w, kind, weight))
    return met


def resolve(outcomes: list[tuple[Couple, str, float]], a: Couple):
    """One result for a pair at one competition: (weight, share a won, share b won).
    A placement or round reached decides it over recall marks; a split counts as a split."""
    decisive = [o for o in outcomes if o[1] == "place"] or outcomes
    weight = max(o[2] for o in decisive)
    a_won = sum(1 for o in decisive if o[0] == a)
    return weight, a_won / len(decisive), (len(decisive) - a_won) / len(decisive)


def pair_wins(met: Meetings, skip_comp: int | None = None) -> dict[tuple[Couple, Couple], float]:
    """Weighted wins between couples, for fit(); optionally leaving one competition out."""
    wins: dict[tuple[Couple, Couple], float] = defaultdict(float)
    for (comp, a, b), outcomes in met.items():
        if comp == skip_comp:
            continue
        weight, a_share, b_share = resolve(outcomes, a)
        wins[(a, b)] += weight * a_share
        wins[(b, a)] += weight * b_share
    return {k: v for k, v in wins.items() if v > 0}


def compute(results: list[Result]) -> list[Division]:
    """Ratings for every (year, status, style, age group), plus each (year, status, style, ALL_AGES)."""
    canon = canonical_couples(results)
    divisions, listed = division_events(results, canon)
    hidden = {canon[r.couple] for r in results if NOT_LISTED & set(r.names)}

    out = []
    for (year, status, st, age), events in sorted(divisions.items()):
        div = Division(year, status, st, age)
        div.boards = {b: members - hidden for b, members in listed[(year, status, st, age)].items()}
        comps: dict[Couple, set[int]] = defaultdict(set)
        for rs in events:
            for r in rs:
                s = div.stats.setdefault(canon[r.couple], CoupleStats())
                comps[canon[r.couple]].add(r.comp_year_id)
                s.competitions = len(comps[canon[r.couple]])
                s.events += 1
                s.finals += r.final_place is not None
                s.wins += r.final_place == 1
                if s.last_date is None or (r.start_date and r.start_date > s.last_date):
                    s.last_date = r.start_date
        met = meetings(events, canon)
        for (_, a, b), outcomes in met.items():
            _, a_share, b_share = resolve(outcomes, a)
            if a_share != b_share:
                winner, loser = (a, b) if a_share > b_share else (b, a)
                div.stats[winner].beat += 1
                div.stats[loser].lost_to += 1
        for c, rating in fit(pair_wins(met), set(div.stats)).items():
            div.stats[c].rating = rating
        out.append(div)
    return out
