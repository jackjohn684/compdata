"""Decide which events to keep: only amateur and professional events.

Excluded: pro-am, mixed amateur, formation teams, show-style events (showdance, cabaret,
theatre arts, solos, showcases), and single-dance events (mostly pro-am syllabus heats; the
site marks them Classification "Single").

Two layers:
  1. classify_event_name(): regex rules on the event name, applied BEFORE fetching
     an event (names are all /feed/results/?list=events gives us). This is only
     a request-saver; it's deliberately conservative.
  2. classify_event(): after fetching, uses each dancer's Pro_Am_Status ("P"/"A")
     from their competitor profile. Any amateur+pro couple => pro-am. An amateur
     dancing in 2+ entries of the same round => mixed amateur (amateur teacher).
     Event names on pro-am-heavy comps often give no hint (e.g. "Closed Bronze
     Scholarship C Amer. Rhythm"), so this layer is the authoritative one.
"""

from __future__ import annotations

import re
from collections import defaultdict

_I = re.IGNORECASE

# (category, pattern). First match wins.
NAME_EXCLUDE_RULES: list[tuple[str, re.Pattern]] = [
    ("formation", re.compile(r"formation|\bteam\b", _I)),
    ("show", re.compile(r"show\s*-?\s*dance|showcase|\bshow\b|cabaret|theat(re|er|rical)|"
                        r"\bsolos?\b|exhibition|spotlight|\bcomedy\b", _I)),
    ("mixed_amateur", re.compile(r"\bMAM\b|mixed\s*am|\bmx\.?\s*-?\s*am|\bam\s*/\s*am\b|\bamam\b|mixed\s*proficiency", _I)),
    ("pro_am", re.compile(
        r"pro\s*[-/ ]?\s*am\b|\{PA\}|teacher|student|"
        # comporganizer-style heat codes: L-C1 / G-B2 / L-TB / mL-P1 = lady/gent student
        # (AC- = amateur couple, which we keep)
        r"(^|\s)m?[LG]-[A-Z0-9]{1,3}\b",
        _I)),
]


def classify_event_name(name: str) -> str:
    """Return 'formation', 'show', 'mixed_amateur', 'pro_am', or 'keep'."""
    for category, pattern in NAME_EXCLUDE_RULES:
        if pattern.search(name or ""):
            return category
    return "keep"


def _entries(ev: dict):
    """Yield (round_index, entry_id, (participant ids...)) for every entry."""
    for r_idx, rnd in enumerate(ev.get("Rounds") or []):
        for dance in rnd.get("Dances") or []:
            for c in dance.get("Competitors") or []:
                members = tuple(p["ID"] for p in c.get("Participants") or [] if p.get("ID"))
                yield r_idx, c["ID"], members


def couple_member_ids(ev: dict) -> set[str]:
    """Everyone dancing in a two-person entry (the people whose status we need)."""
    return {m for _, _, members in _entries(ev) if len(members) == 2 for m in members}


def classify_event(ev: dict, status: dict[str, str | None]) -> str:
    """Return a kept category ('amateur', 'professional', 'open', 'team') or an
    exclusion reason ('single_dance', 'pro_am', 'mixed_amateur', 'show').

    status maps competitor_id -> Pro_Am_Status ('A', 'P', or None if unknown).
    """
    if any(rnd.get("Scoring_Method") == "Solos" for rnd in ev.get("Rounds") or []):
        return "show"
    if ev.get("Classification") == "Single":
        return "single_dance"

    kinds: set[str] = set()
    per_round: dict[tuple[int, str], set[str]] = defaultdict(set)
    for r_idx, entry_id, members in _entries(ev):
        if len(members) != 2:
            kinds.add("team")
            continue
        sts = {status.get(m) for m in members}
        if "P" in sts and "A" in sts:
            return "pro_am"
        kinds.add("professional" if sts == {"P"} else "amateur")
        for m in members:
            per_round[(r_idx, m)].add(entry_id)

    # Same amateur in 2+ different couples in one round => amateur teacher (mixed amateur).
    if any(len(entries) >= 2 and status.get(m) != "P" for (_, m), entries in per_round.items()):
        return "mixed_amateur"

    if kinds == {"team"}:
        return "team"
    kinds.discard("team")
    if len(kinds) > 1:
        return "open"  # amateur and professional couples in one event
    return kinds.pop() if kinds else "amateur"


KEEP_CATEGORIES = {"amateur", "professional", "open"}  # 'team' (formation) is excluded
