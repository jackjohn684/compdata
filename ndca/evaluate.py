"""Accuracy check for the couple ratings: how well do they predict results they haven't seen?

For every competition in turn, the competition is hidden, ratings are fitted from all the
other results in the division, and each pair of couples that met at the hidden competition
is "predicted": the higher-rated couple should finish ahead. The score is the share of
correct predictions, plus log loss (how confident the predictions were when right or wrong;
lower is better), so a setting can be judged by a number instead of by eye.

  python -m ndca evaluate                       # current settings
  python -m ndca evaluate --set prior=1 --set nationals=5,recall=0.25
  python -m ndca evaluate --year 2026 --status amateur

Settings: prior (PRIOR_GAMES), recall (RECALL_WEIGHT), nationals (NATIONALS_FINAL_WEIGHT),
final (FINAL_WEIGHT), margin (RECALL_MARGIN: 1 = on),
size (SIZE_EXPONENT). Each --set is one variant, compared against the current settings.

Only pairs where both couples have results elsewhere in the division are scored (a couple
with no other results is rated 1500 and the prediction is a coin flip), and split results
are skipped. Each pair is scored in its own division only: an open event counts toward the
amateur and professional ratings, but it is scored once, and a Youth event is not scored a
second time in Adult.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from dataclasses import dataclass, field

from . import ratings
from .divisions import age_group, level
from .ratings import ALL_AGES, canonical_couples, division_events, fit, meetings, pair_wins, resolve

SETTINGS = {"prior": "PRIOR_GAMES", "recall": "RECALL_WEIGHT",
            "nationals": "NATIONALS_FINAL_WEIGHT", "size": "SIZE_EXPONENT",
            "final": "FINAL_WEIGHT", "margin": "RECALL_MARGIN"}
TOLERANCE = 1e-5   # looser than the leaderboard's: ratings agree to ~0.001 points
GROUPS = ("All pairs", "Championship events", "Championship finals")


@dataclass
class Score:
    pairs: int = 0
    correct: float = 0.0
    log_loss: float = 0.0

    def add(self, p_a: float, a_share: float) -> None:
        """p_a: predicted chance a finishes ahead; a_share: 1 if a did, 0 if b did."""
        self.pairs += 1
        if abs(p_a - 0.5) < 1e-9:
            self.correct += 0.5
        else:
            self.correct += (p_a > 0.5) == (a_share > 0.5)
        p = min(max(p_a if a_share > 0.5 else 1 - p_a, 1e-9), 1.0)
        self.log_loss -= math.log(p)

    def row(self) -> tuple[str, str, str]:
        if not self.pairs:
            return "-", "-", "0"
        return (f"{100 * self.correct / self.pairs:.1f}%", f"{self.log_loss / self.pairs:.3f}",
                f"{self.pairs:,d}")


@dataclass
class Report:
    label: str
    scores: dict[str, Score] = field(default_factory=lambda: {g: Score() for g in GROUPS})
    seconds: float = 0.0


def parse_setting(text: str) -> dict[str, float]:
    out = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        key, _, value = part.partition("=")
        if key not in SETTINGS or not value:
            raise ValueError(f"unknown setting {part!r}; use {', '.join(f'{k}=N' for k in SETTINGS)}")
        out[key] = float(value)
    return out


def _scored_keys(events, division):
    """Pairs to score in this division: (comp, a, b) -> groups it belongs to. Built from the
    division's own events (own age group and category), using raw couple ids (canonicalized
    by the caller)."""
    year, status, _, age = division
    native = [rs for rs in events if age_group(rs[0].event_name) == age and rs[0].category == status]
    groups: dict[tuple[int, object, object], set[str]] = defaultdict(set)
    for rs in native:
        champ = level(rs[0].event_name) == "Championship"
        for w, l, _, _ in ratings._outcomes(rs):
            g = groups[(rs[0].comp_year_id, w, l)]
            g.add("All pairs")
            if champ:
                g.add("Championship events")
                fw = next(r.final_place for r in rs if r.couple == w)
                fl = next(r.final_place for r in rs if r.couple == l)
                if fw is not None and fl is not None:
                    g.add("Championship finals")
    return groups


def evaluate(results, label: str, settings: dict[str, float] | None = None,
             year: int | None = None, status: str | None = None) -> Report:
    saved = {k: getattr(ratings, v) for k, v in SETTINGS.items()}
    for k, v in (settings or {}).items():
        setattr(ratings, SETTINGS[k], v)
    report = Report(label)
    t0 = time.monotonic()
    try:
        canon = canonical_couples(results)
        divisions, _ = division_events(results, canon)
        for division, events in sorted(divisions.items()):
            d_year, d_status, _, d_age = division
            if d_age == ALL_AGES or (year and d_year != year) or (status and d_status != status):
                continue
            keys: dict[tuple[int, object, object], set[str]] = defaultdict(set)
            for (comp, w, l), g in _scored_keys(events, division).items():
                w, l = canon[w], canon[l]
                if w != l:
                    keys[(comp, min(w, l), max(w, l))] |= g
            if not keys:
                continue
            met = meetings(events, canon)
            couples = {canon[r.couple] for rs in events for r in rs}
            full = fit(pair_wins(met), couples, tolerance=TOLERANCE)
            # where else each couple competed in this division
            comps_of: dict[object, set[int]] = defaultdict(set)
            for rs in events:
                for r in rs:
                    comps_of[canon[r.couple]].add(r.comp_year_id)
            by_comp: dict[int, list] = defaultdict(list)
            for key, g in keys.items():
                by_comp[key[0]].append((key, g))
            for comp, pairs in by_comp.items():
                pairs = [(k, g) for k, g in pairs
                         if comps_of[k[1]] - {comp} and comps_of[k[2]] - {comp} and k in met]
                if not pairs:
                    continue
                held_out = fit(pair_wins(met, skip_comp=comp), couples, start=full, tolerance=TOLERANCE)
                for (_, a, b), groups in pairs:
                    _, a_share, b_share = resolve(met[(comp, a, b)], a)
                    if a_share == b_share:
                        continue
                    p_a = 1 / (1 + 10 ** ((held_out[b] - held_out[a]) / 400))
                    for g in groups:
                        report.scores[g].add(p_a, a_share)
    finally:
        for k, v in saved.items():
            setattr(ratings, SETTINGS[k], v)
    report.seconds = time.monotonic() - t0
    return report


def format_reports(reports: list[Report]) -> str:
    lines = []
    for g in GROUPS:
        lines += [f"\n**{g}**\n", "| Settings | Correct | Log loss | Pairs |", "|---|---|---|---|"]
        for r in reports:
            acc, ll, n = r.scores[g].row()
            lines.append(f"| {r.label} | {acc} | {ll} | {n} |")
    lines.append("\nCorrect: share of pairs where the higher-rated couple finished ahead (higher is "
                 "better). Log loss: penalizes confident wrong predictions (lower is better).")
    return "\n".join(lines)


def current_settings() -> str:
    return ", ".join(f"{k}={getattr(ratings, v):g}" for k, v in SETTINGS.items())
