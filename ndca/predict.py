"""Simulate an event to estimate each couple's chances (win, make the final, each place).

Each simulation runs the event round by round, the way it is judged:

  * every judge, in every dance, sees each couple as
        strength + form on the day + that judge's view + this dance + noise
    where strength comes from the couple rating, and the four random parts have sizes measured
    from real judges' marks (NOISE, see `estimate` in scripts/ and the README);
  * in a preliminary round each judge marks as many couples as will be recalled, and the
    couples with the most marks advance;
  * in the final each judge places the couples in each dance, and the result comes from the
    skating system (ndca/skating.py).

Repeating this a few thousand times gives probabilities. Everything is in "z units": the spread
of a judge's placements in one dance is about 1.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .skating import skate_final


@dataclass(frozen=True)
class Noise:
    """Sizes (standard deviations, z units) of the random parts, and how ratings map to z."""
    day: float = 0.43        # a couple's form at this event (shared by all judges and rounds)
    judge: float = 0.47      # one judge's view of one couple (shared across dances)
    dance: float = 0.08      # a couple's dance-to-dance variation (shared by judges)
    noise: float = 0.33      # everything else
    per_point: float = 0.002     # z units per rating point (calibrated on 717 past events)
    new_rating: float = 1500.0   # rating used for couples with no other results
    new_sd: float = 0.35         # extra uncertainty (z) for those couples


NOISE = Noise()


@dataclass(frozen=True)
class Round:
    recall: int | None    # couples recalled to the next round; None for the final
    judges: int = 7
    dances: int = 5


def default_rounds(n: int, judges: int = 7, dances: int = 5) -> list[Round]:
    """Typical round structure: a final of 6 (up to 8 if that's everyone), and before it
    rounds that recall 6, 12, 24, 48 ... couples."""
    if n <= 8:
        return [Round(None, judges, dances)]
    sizes = [6]
    while sizes[-1] * 2 < n:
        sizes.append(sizes[-1] * 2)
    return [Round(k, judges, dances) for k in reversed(sizes)] + [Round(None, judges, dances)]


@dataclass
class Prediction:
    couples: list[object]
    sims: int
    win: np.ndarray            # P(1st)
    final: np.ndarray          # P(make the final)
    places: np.ndarray         # places[c, p-1] = P(finishing exactly p-th), finalists only
    expected: np.ndarray       # expected final place, given they make the final
    rounds_reached: np.ndarray # rounds_reached[c, r] = P(dancing in round r)

    def table(self) -> list[dict]:
        order = np.argsort(-self.win - 1e-3 * self.final)
        return [{"couple": self.couples[i], "win": float(self.win[i]), "final": float(self.final[i]),
                 "expected_place": float(self.expected[i]) if self.final[i] > 0 else None}
                for i in order]


def strengths(ratings: list[float | None], noise: Noise = NOISE) -> tuple[np.ndarray, np.ndarray]:
    """Mean strength (z) and extra uncertainty per couple."""
    mean = np.array([(r if r is not None else noise.new_rating) * noise.per_point for r in ratings])
    extra = np.array([0.0 if r is not None else noise.new_sd for r in ratings])
    return mean - mean.mean(), extra


def simulate(couples: list[object], ratings: list[float | None], rounds: list[Round],
             sims: int = 2000, noise: Noise = NOISE, leans: dict | None = None,
             seed: int | None = None) -> Prediction:
    """Run the event `sims` times. `ratings` are couple ratings (None = unknown couple).
    `leans` (optional): {(judge_index, couple_index): z} added to that judge's view."""
    rng = np.random.default_rng(seed)
    C = len(couples)
    mu, extra = strengths(ratings, noise)
    level = mu + rng.normal(0, 1, (sims, C)) * np.sqrt(noise.day ** 2 + extra ** 2)   # (S, C)
    max_j = max(r.judges for r in rounds)
    view = rng.normal(0, noise.judge, (sims, max_j, C))                                # (S, J, C)
    if leans:
        for (j, c), z in leans.items():
            if j < max_j:
                view[:, j, c] += z
    active = np.ones((sims, C), dtype=bool)
    reached = np.zeros((C, len(rounds)))
    places = np.zeros((C, C))
    for r_i, rnd in enumerate(rounds):
        reached[:, r_i] = active.mean(axis=0)
        J, D = rnd.judges, rnd.dances
        seen = (level[:, None, None, :] + view[:, None, :J, :]
                + rng.normal(0, noise.dance, (sims, D, 1, C))
                + rng.normal(0, noise.noise, (sims, D, J, C)))                          # (S, D, J, C)
        seen = np.where(active[:, None, None, :], seen, -np.inf)
        n_active = active.sum(axis=1)
        if rnd.recall is not None:
            if rnd.recall >= n_active.min():
                continue          # everyone is recalled
            k = rnd.recall
            # each judge marks their top k in each dance; most marks advance (ties: random)
            top = np.argsort(-seen, axis=-1)[..., :k]
            marks = np.zeros((sims, C))
            np.add.at(marks, (np.arange(sims)[:, None, None, None], top), 1)
            marks += rng.uniform(0, 0.01, marks.shape)
            marks = np.where(active, marks, -1)
            keep = np.argsort(-marks, axis=1)[:, :k]
            active = np.zeros_like(active)
            active[np.arange(sims)[:, None], keep] = True
            continue
        # final: skating system on each judge's placements
        for s in range(sims):
            idx = np.flatnonzero(active[s])
            sub = seen[s][:, :, idx]                                                   # (D, J, n)
            ranks = np.argsort(np.argsort(-sub, axis=-1), axis=-1) + 1                 # 1 = best
            marks = [[[int(ranks[d, j, c]) for j in range(J)] for c in range(len(idx))] for d in range(D)]
            for c, p in zip(idx, skate_final(marks)):
                lo, hi = math.floor(p), math.ceil(p)      # shared places split between the two
                if lo == hi:
                    places[c, lo - 1] += 1
                else:
                    places[c, lo - 1] += 0.5
                    places[c, hi - 1] += 0.5
        break
    places /= sims
    made = places.sum(axis=1)
    expected = np.where(made > 0, (places * np.arange(1, C + 1)).sum(axis=1) / np.maximum(made, 1e-12), np.nan)
    return Prediction(list(couples), sims, places[:, 0], made, places, expected, reached)
