"""The skating system: how judges' placements in a final become a result.

Single dance (Rules 5-8): a couple gets place p when a majority of judges placed them p or
better. If several couples have that majority, the larger majority wins; then the lower sum
of those marks; then the next column (p+1 or better). Couples tied all the way share places.

Multi-dance final (Rules 9-11): add up each couple's places in the dances; lowest total wins.
Ties for a place p go to the couple with more dances placed p or better, then the lower sum of
those places (Rule 10), then to the couple with a majority of ALL judges' marks in all dances,
treated as one dance (Rule 11).

Places are floats: couples who share places get the average (e.g. two tied for 2nd get 2.5).
"""

from __future__ import annotations


def _column(marks: list[int], p: float) -> tuple[int, int]:
    """(how many marks are p or better, their sum)."""
    better = [m for m in marks if m <= p]
    return len(better), sum(better)


def _order(cands: list[int], marks: list[list[int]], col: int, n: int, majority: int) -> list[list[int]]:
    """Order couples that all have a majority at column `col` (Rules 6-8): larger majority,
    then lower sum, then the next columns. Returns groups; couples in one group are tied."""
    def key(c):
        return tuple(x for k in range(col, n + 1) for x in (-_column(marks[c], k)[0], _column(marks[c], k)[1]))
    keyed = sorted(cands, key=key)
    groups: list[list[int]] = []
    for c in keyed:
        if groups and key(groups[-1][0]) == key(c):
            groups[-1].append(c)
        else:
            groups.append([c])
    return groups


def skate_dance(marks: list[list[int]]) -> list[float]:
    """marks[c][j]: judge j's placement of couple c in one dance (1 = best). Returns places."""
    n = len(marks)
    if n == 0:
        return []
    majority = len(marks[0]) // 2 + 1
    places: list[float | None] = [None] * n
    place = 1
    remaining = set(range(n))
    while remaining:
        col = place
        while True:
            cands = [c for c in remaining if _column(marks[c], col)[0] >= majority]
            if cands or col >= n:
                break
            col += 1
        if not cands:  # can't happen with complete rankings; guard anyway
            cands = sorted(remaining)
        for group in _order(cands, marks, col, n, majority):
            shared = place + (len(group) - 1) / 2
            for c in group:
                places[c] = shared
                remaining.discard(c)
            place += len(group)
    return places  # type: ignore[return-value]


def skate_final(marks: list[list[list[int]]]) -> list[float]:
    """marks[d][c][j]: judge j's placement of couple c in dance d. Returns final places."""
    dance_places = [skate_dance(m) for m in marks]
    n = len(marks[0])
    if len(marks) == 1:
        return dance_places[0]
    totals = [sum(dp[c] for dp in dance_places) for c in range(n)]
    all_marks = [[m for d in marks for m in d[c]] for c in range(n)]   # Rule 11: one big dance
    majority11 = len(all_marks[0]) // 2 + 1
    places: list[float | None] = [None] * n
    place = 1
    remaining = sorted(range(n), key=lambda c: totals[c])
    while remaining:
        best = totals[remaining[0]]
        tied = [c for c in remaining if totals[c] == best]
        while tied:
            if len(tied) == 1:
                places[tied[0]] = place
                place += 1
                remaining.remove(tied[0])
                break
            # Rule 10: more dances placed `place` or better, then lower sum of those places
            def r10(c):
                better = [dp[c] for dp in dance_places if dp[c] <= place]
                return (-len(better), sum(better))
            first = min(r10(c) for c in tied)
            top = [c for c in tied if r10(c) == first]
            if len(top) > 1:
                # Rule 11: all marks as one dance, for the place being decided
                col = place
                while True:
                    have = [c for c in top if _column(all_marks[c], col)[0] >= majority11]
                    if have or col >= n:
                        break
                    col += 1
                have = have or top
                groups = _order(have, all_marks, col, n, majority11)
                top = groups[0]
            shared = place + (len(top) - 1) / 2
            for c in top:
                places[c] = shared
                remaining.remove(c)
                tied.remove(c)
            place += len(top)
    return places  # type: ignore[return-value]
