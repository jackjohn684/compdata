"""Style and age group of a (multi-dance) event, parsed from its name.

Event names are free text and differ between organizers, e.g.
    "Adult Amateur Open Scholarship A Int'l Latin #NR (CC,S,R,PD,J)"
    "Amateur Pre Champ SR2 Int'l Ballroom (W,F,Q)"
    "American 9 Dance Open B Championship (W,T,F,VW,CC,R,SW,B,M)"
so this is best-effort. Events with no age marker are treated as Adult (open and professional
events rarely name an age group).
"""

from __future__ import annotations

import re

STYLES = ("Standard", "Latin", "Smooth", "Rhythm", "Multi-style", "Other")
AGE_GROUPS = ("Adult", "Collegiate", "Youth", "Junior", "Pre-teen", "Senior I", "Senior II",
              "Senior III", "Senior IV")

_I = re.IGNORECASE

# Dance abbreviations used in the "(W,T,F,VW)" lists.
_STANDARD_ONLY = {"Q"}
_LATIN_ONLY = {"S", "PD", "J"}
_RHYTHM_ONLY = {"SW", "B", "M", "ECS", "WCS"}
_SWAY = {"W", "T", "F", "VW"}


def _dance_codes(name: str) -> set[str]:
    codes: set[str] = set()
    for group in re.findall(r"\(([A-Z*, ]+)\)", name or ""):
        codes |= {c.strip(" *") for c in group.split(",") if c.strip(" *")}
    return codes


def style(name: str) -> str:
    n = name or ""
    if re.search(r"\b(6|8|9|10)[- ]?dance\b|all[- ]?around|\bten dance\b|nine dance", n, _I):
        return "Multi-style"
    found = []
    if re.search(r"smooth", n, _I):
        found.append("Smooth")
    if re.search(r"rhythm", n, _I):
        found.append("Rhythm")
    if re.search(r"latin", n, _I):
        found.append("Latin")
    if re.search(r"ballroom|standard", n, _I):
        found.append("Standard")
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        return "Multi-style"
    codes = _dance_codes(n)
    if not codes:
        return "Other"
    kinds = set()
    if codes & _STANDARD_ONLY:
        kinds.add("Standard")
    if codes & _LATIN_ONLY:
        kinds.add("Latin")
    if codes & _RHYTHM_ONLY:
        kinds.add("Rhythm")
    if codes & _SWAY and not codes & _STANDARD_ONLY:
        kinds.add("Smooth" if re.search(r"amer", n, _I) else "Standard")
    if codes & {"CC", "R"} and not kinds & {"Latin", "Rhythm"}:
        kinds.add("Rhythm" if re.search(r"amer", n, _I) else "Latin")
    if len(kinds) == 1:
        return kinds.pop()
    return "Multi-style" if len(kinds) > 1 else "Other"


# Age markers. Names often start with an organizer's session label listing several ages
# ("PT, JR, YTH Open Champ ... YH M/F Int'l Latin"), and the event's own age code comes last,
# just before the style. So the LAST marker in the name wins.
_AGE_RULES: list[tuple[str, re.Pattern]] = [
    # "Senior 4-Dance" is a senior event with four dances, not Senior IV.
    ("Senior IV", re.compile(r"senior\s*(iv|4)\b(?!\s*-?\s*dance)|\b(SR|S)\s*-?\s*4\b(?!\s*-?\s*dance)|over\s*6[05]\b", _I)),
    ("Senior III", re.compile(r"senior\s*(iii|3)\b(?!\s*-?\s*dance)|\b(SR|S)\s*-?\s*3\b(?!\s*-?\s*dance)|\bD\d?\b|over\s*5[05]\b", _I)),
    ("Senior II", re.compile(r"senior\s*(ii|2)\b(?!\s*-?\s*dance)|\b(SR|S)\s*-?\s*2\b(?!\s*-?\s*dance)|\bC\d?\b|over\s*4[05]\b", _I)),
    ("Senior I", re.compile(r"senior(\s*(i|1)\b(?!\s*-?\s*dance))?|\b(SR|S)\s*-?\s*1?\b(?!\s*-?\s*dance)|\bB\d?\b|over\s*3[05]\b", _I)),
    ("Pre-teen", re.compile(r"pre-?\s*teen|juvenile|\bkids?\b|\bPT\s*-?\d?\b|\bTB\d?\b|\bP\d\b", _I)),
    ("Junior", re.compile(r"junior|\bJR\s*-?\d?\b|\bJ\d?\b", _I)),
    ("Youth", re.compile(r"youth|\bYTH\b|\bYH\b|\bYA?\b|high\s*school", _I)),
    ("Collegiate", re.compile(r"collegiate|college|university|\bCOL\b|under\s*21|\bU-?21\b", _I)),
    ("Adult", re.compile(r"adult|\bA\d?\b", _I)),
]

# The dance list "(W,T,F)" and tags like "#NR" or "M/F" contain letters that look like age codes.
_STRIP = re.compile(r"\([^)]*\)|#\w+|\bM/F\b", _I)


def age_group(name: str) -> str:
    n = _STRIP.sub(" ", name or "")
    best: tuple[int, str] | None = None
    for group, pattern in _AGE_RULES:
        for m in pattern.finditer(n):
            if best is None or m.start() > best[0]:
                best = (m.start(), group)
    return best[1] if best else "Adult"


LEVELS = ("Championship", "Rising Star", "Pre-Championship", "Novice", "Syllabus")


def level(name: str) -> str:
    """Restricted levels first: "Closed Bronze ... Championship" is a syllabus event."""
    n = name or ""
    if re.search(r"pre-?\s*champ", n, _I):
        return "Pre-Championship"
    if re.search(r"novice", n, _I):
        return "Novice"
    if re.search(r"rising\s*star", n, _I):
        return "Rising Star"
    if re.search(r"bronze|silver|gold|newcomer|syllabus|beginner|\bclosed\b|\bcl\.", n, _I):
        return "Syllabus"
    return "Championship"
