"""Couple ratings: a strength-based leaderboard.

Every event is turned into head-to-head results: a couple "beat" every couple that finished
below it (final placement, or got further before being cut) and "lost to" everyone above it.
Couples cut in the same round weren't ranked against each other, so those pairs are skipped.

From all of a season's head-to-head results within one division (amateur or professional,
style, age group), we fit a
Bradley-Terry model: the rating that best explains who finished ahead of whom. Beating strong
couples raises a rating more than beating weak ones, and results connect across competitions
(if A beats B in Utah and B beats C in Boston, A is likely stronger than C).

Ratings use the Elo scale: 1500 is an average couple, and a couple rated 200 points higher is
expected to finish ahead about 76% of the time (400 points: about 91%). Every couple also gets
two virtual wins and two virtual losses against a 1500 couple, which keeps couples with very
few results near 1500 instead of at extreme values.

Weighting: an event with n couples produces n-1 head-to-heads for each couple. Counting each
as a full game would make one big event outweigh several small ones and make single results
look far more certain than they are, so each head-to-head counts 1/sqrt(n-1) of a game.

The same couple is recognised across competitions when both people match, OR both names match
exactly (ndcapremier sometimes gives a dancer a new Server_ID, which splits them in `people`).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from .divisions import age_group, style

ALL_AGES = "All ages"
PRIOR_GAMES = 2.0          # virtual wins AND virtual losses against a 1500-rated couple
MAX_ITERATIONS = 1000
TOLERANCE = 1e-7

Couple = tuple[int, int]   # (leader person_id, follower person_id)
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


@dataclass
class CoupleStats:
    events: int = 0
    finals: int = 0
    wins: int = 0
    beat: int = 0
    lost_to: int = 0
    last_date: object = None
    rating: float = 1500.0


def _pairs(results: list[Result]):
    """Yield (winner, loser) for every ordered pair within one event."""
    ordered = sorted(results, key=lambda r: r.approx_place)
    for i, a in enumerate(ordered):
        for b in ordered[i + 1:]:
            if b.approx_place > a.approx_place and a.couple != b.couple:
                yield a.couple, b.couple


def fit(wins: dict[tuple[Couple, Couple], float], couples: set[Couple]) -> dict[Couple, float]:
    """Bradley-Terry strengths by minorization-maximization (Hunter 2004), with a prior of
    PRIOR_GAMES virtual wins and losses against a fixed opponent of strength 1.
    Returns Elo-scale ratings (1500 + 400*log10(strength))."""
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

    g = [1.0] * n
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
        if change < TOLERANCE:
            break
    return {c: 1500 + 400 * math.log10(g[i]) for c, i in idx.items()}


@dataclass
class Division:
    year: int
    status: str                # amateur / professional
    style: str
    age_group: str
    stats: dict[Couple, CoupleStats] = field(default_factory=dict)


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


def compute(results: list[Result]) -> list[Division]:
    """Ratings for every (year, status, style, age group), plus each (year, status, style, ALL_AGES)."""
    canon = canonical_couples(results)
    by_event: dict[tuple[int, int], list[Result]] = defaultdict(list)
    for r in results:
        by_event[(r.comp_year_id, r.event_id)].append(r)

    divisions: dict[tuple[int, str, str, str], list[list[Result]]] = defaultdict(list)
    for rs in by_event.values():
        first = rs[0]
        st = style(first.event_name)
        if st == "Other" or len(rs) < 2:
            continue
        age = age_group(first.event_name)
        for status in STATUSES.get(first.category, ()):
            divisions[(first.year, status, st, age)].append(rs)
            divisions[(first.year, status, st, ALL_AGES)].append(rs)

    out = []
    for (year, status, st, age), events in sorted(divisions.items()):
        div = Division(year, status, st, age)
        wins: dict[tuple[Couple, Couple], float] = defaultdict(float)
        for rs in events:
            weight = 1 / math.sqrt(len(rs) - 1)
            for r in rs:
                s = div.stats.setdefault(canon[r.couple], CoupleStats())
                s.events += 1
                s.finals += r.final_place is not None
                s.wins += r.final_place == 1
                if s.last_date is None or (r.start_date and r.start_date > s.last_date):
                    s.last_date = r.start_date
            for w, l in _pairs(rs):
                w, l = canon[w], canon[l]
                if w == l:
                    continue
                wins[(w, l)] += weight
                div.stats[w].beat += 1
                div.stats[l].lost_to += 1
        for c, rating in fit(wins, set(div.stats)).items():
            div.stats[c].rating = rating
        out.append(div)
    return out
