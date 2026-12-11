"""Competitions scored with CompMngr (comp-mngr.com) instead of NDCA Premier.

CompMngr publishes, per competition, a person list (`<slug>_ScoresheetsByPerson.htm`) and one
data file with every scoresheet (`<slug>_scoresheetsbyperson.dat`). The "Retrieve scoresheets"
button on the person page just filters that file, so we read the whole file once.

The data file is a series of blocks:

    <19859,19860,2233,...              person ids of everyone in the heat
    =Heat 837: AC- Amateur Intl Latin 5-Dance Champ (C/S/R/PD/J) Final
    Cha Cha
    |No.|01|09|10|...||1|1-2|...|Result|       judge numbers, then skating columns (finals)
    |556 Brovarskyi/Spektor|4|6|6|...|5|       bib + last names, then marks
    ...
    Final summary
    |No.|C|S|R|P|J|Total|Result|
    >

"=Heat" blocks are multi-dance events; single-dance heats start with "Heat" and are skipped
(as for NDCA Premier). Prelim marks are "R" (recalled) or blank. Couples are listed by bib and
last names; the person list gives full names and each leader's bib, and the block's person ids
identify the follower.

Judges are numbered in the scoresheets; the person page's "List of Judges" ("01 Rita Algarra")
gives their names, so they match the same judges at NDCA Premier competitions. A judge missing
from that list is stored as "<competition> <year> judge 01".

What CompMngr doesn't give us: global person ids (people are matched by name) and
amateur/professional status (taken from the event name). Only "AC-" (amateur couple) and "Professional" events are kept.
"""

from __future__ import annotations

import html
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from email.utils import parsedate_to_datetime

import requests

from .classify import classify_event_name
from .divisions import style
from .parse import Alias, ParsedCompetition, clean_name, split_result

log = logging.getLogger(__name__)

BASE_URL = "https://www.comp-mngr.com"
USER_AGENT = "compdata-results-scraper/1.0"


@dataclass(frozen=True)
class CompMngrCompetition:
    comp_year_id: int          # our id; 900000+ so it can't collide with NDCA Premier ids
    competition_id: int        # same for every year of one competition
    slug: str                  # comp-mngr.com/<slug>/<slug>_...
    name: str
    year: int
    start_date: date
    end_date: date
    city: str | None = None
    state: str | None = None
    website: str | None = None
    organizers: str | None = None


# Add a competition here to scrape it. Ids must never change once loaded.
COMPETITIONS: list[CompMngrCompetition] = [
    CompMngrCompetition(900001, 900000, "ohiostar2026", "Ohio Star Ball", 2026,
                        date(2026, 11, 17), date(2026, 11, 22), "Columbus", "OH",
                        "https://ohiostarball.com/"),
]
BY_ID = {c.comp_year_id: c for c in COMPETITIONS}

ROUND_RANK = {"first round": 1, "second round": 2, "third round": 3, "fourth round": 4,
              "1/16-final": 5, "1/8-final": 6, "quarter-final": 7, "semi-final": 8, "final": 9}
ROUND_RE = re.compile(r"\s+(First Round|Second Round|Third Round|Fourth Round|1/16-final|1/8-final|"
                      r"Quarter-final|Semi-final|Final)\s*$", re.IGNORECASE)

# Dance headings -> names already used by NDCA Premier data (prefix by style).
_DANCE_ABBR = {"Waltz": "W", "Tango": "T", "Foxtrot": "F", "Viennese Waltz": "VW", "Quickstep": "Q",
               "Cha Cha": "CC", "Samba": "S", "Rumba": "R", "Paso Doble": "PD", "Jive": "J",
               "Swing": "SW", "Bolero": "B", "Mambo": "M"}


def competition_row(c: CompMngrCompetition, published_at: datetime | None) -> dict:
    return {"comp_year_id": c.comp_year_id, "competition_id": c.competition_id, "name": c.name,
            "year": c.year, "start_date": c.start_date, "end_date": c.end_date, "city": c.city,
            "state": c.state, "organizers": c.organizers, "website": c.website,
            "results_published_at": published_at}


class CompMngrClient:
    def __init__(self, timeout: float = 120):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.timeout = timeout
        self.requests_made = 0

    def _get(self, url: str) -> requests.Response:
        resp = self.session.get(url, timeout=self.timeout)
        self.requests_made += 1
        resp.raise_for_status()
        return resp

    def published_at(self, c: CompMngrCompetition) -> datetime | None:
        """Last-Modified of the scoresheet file, or None if it isn't published (yet)."""
        resp = self.session.head(f"{BASE_URL}/{c.slug}/{c.slug}_scoresheetsbyperson.dat",
                                 timeout=self.timeout, allow_redirects=True)
        self.requests_made += 1
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        modified = resp.headers.get("Last-Modified")
        return parsedate_to_datetime(modified).replace(tzinfo=None) if modified else None

    def fetch(self, c: CompMngrCompetition) -> tuple[str, str]:
        people = self._get(f"{BASE_URL}/{c.slug}/{c.slug}_ScoresheetsByPerson.htm")
        data = self._get(f"{BASE_URL}/{c.slug}/{c.slug}_scoresheetsbyperson.dat")
        return people.content.decode("latin-1"), data.content.decode("latin-1")


# --- parsing -------------------------------------------------------------------------------

@dataclass
class Person:
    pid: str
    first: str | None
    last: str
    bib: str | None

    @property
    def full(self) -> str:
        return f"{self.first} {self.last}" if self.first else self.last


# CompMngr spelling -> the spelling NDCA Premier uses for the same judge, so both link up.
JUDGE_SPELLING = {
    "Olga Ginzberg": "Olga Ginzburg",
    "Ilya Iframov": "Ilya Ifraimov",
    "Sarway Kaluby": "Sarwat Kaluby",
    "Stephan Kraul": "Stephan Krauel",
    "Michelle Mason": "Michele Mason",
    "Diana McDoanld-LaPana": "Diana McDonald-LaPana",
    "Dan Rutherford": "Daniel Rutherford",
    "Anna Shahbayzn": "Anna Shahbazyan",
    "Bree Watson": "M Bree Watson",
}


def parse_judges(page: str) -> dict[str, str]:
    """'List of Judges' section: '01 Rita Algarra<br>' -> {'01': 'Rita Algarra'}."""
    i = page.find("List of Judges")
    if i < 0:
        return {}
    out = {}
    for num, name in re.findall(r"^\s*(\d+)\s+([^<\n]+?)\s*<br>", page[i:], re.M):
        name = html.unescape(name).strip()
        out[num] = JUDGE_SPELLING.get(name, name)
    return out


def parse_people(page: str) -> dict[str, Person]:
    """<option value='19904=Affonso, Christopher (820)'> -> Person."""
    people = {}
    for pid, label in re.findall(r"<option value='(\d+)=([^']*)'", page):
        label = html.unescape(label).strip()
        m = re.match(r"^(.*?)\s*\((\d+)\)\s*$", label)
        bib = m.group(2) if m else None
        name = m.group(1) if m else label
        last, _, first = name.partition(",")
        people[pid] = Person(pid, first.strip() or None, last.strip(), bib)
    return people


@dataclass
class _Round:
    name: str
    ids: list[str]
    sections: list[tuple[str, list[list[str]]]] = field(default_factory=list)  # (title, table rows)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _code_split(name: str) -> tuple[str, str]:
    """'AC-Y Amateur Intl Latin ...' -> ('AC-Y', 'Amateur Intl Latin ...')."""
    m = re.match(r"^(\S*-\S*)\s+(.*)$", name)
    return (m.group(1), m.group(2)) if m else ("", name)


def parse_blocks(data: str) -> list[tuple[str, str, list[_Round]]]:
    """Multi-dance ('=Heat') blocks grouped into events: [(heat, event name, rounds)].

    One heat can hold several events danced together (age divisions, or an amateur event
    alongside pro-am ones), so blocks are grouped by heat AND title. The exception: an event
    whose later rounds combine divisions changes its code (quarter-final "AC-Y ...", then
    semi-final "AC- ..."); groups in one heat with the same title apart from the code, where
    one code is the bare "AC-", and no round in common are one event."""
    groups: dict[tuple[str, str], list[_Round]] = {}
    for block in data.split("\n>"):
        lines = [ln.rstrip("\r") for ln in block.strip().lstrip("<").split("\n")]
        if len(lines) < 3 or not lines[1].startswith("=Heat "):
            continue
        m = re.match(r"^=Heat ([^:]+):\s*(.*)$", lines[1])
        heat, title = m.group(1).strip(), m.group(2).strip()
        rm = ROUND_RE.search(title)
        round_name = rm.group(1) if rm else "Final"
        name = re.sub(r"\s*-\s*$", "", ROUND_RE.sub("", title)).strip()
        rnd = _Round(round_name, [x for x in lines[0].split(",") if x.strip()])
        for ln in lines[2:]:
            if ln.startswith("|"):
                if rnd.sections:
                    rnd.sections[-1][1].append(_cells(ln))
            elif ln.strip():
                rnd.sections.append((ln.strip(), []))
        groups.setdefault((heat, name), []).append(rnd)

    keys = list(groups)
    for (heat, name) in keys:
        code, rest = _code_split(name)
        if code != "AC-" or (heat, name) not in groups:
            continue
        mine = {r.name.lower() for r in groups[(heat, name)]}
        for other in keys:
            if other == (heat, name) or other[0] != heat or other not in groups:
                continue
            ocode, orest = _code_split(other[1])
            theirs = {r.name.lower() for r in groups[other]}
            if orest == rest and ocode.startswith("AC-") and not mine & theirs:
                groups[other].extend(groups.pop((heat, name)))
                break
    return [(heat, name, rounds) for (heat, name), rounds in groups.items()]


def _event_category(name: str) -> str | None:
    if re.search(r"professional", name, re.IGNORECASE):
        return "professional"
    if re.match(r"^AC-", name):
        return "amateur"
    return None  # pro-am (L-/G-), solos (A-), scholarship series, ...


def _dance_name(heading: str, event_style: str) -> str:
    heading = heading.strip()
    if event_style in ("Smooth", "Rhythm"):
        return f"Amer. {heading}"
    if event_style in ("Standard", "Latin"):
        return f"Int'l {heading}"
    return heading


class CompMngrParser:
    def __init__(self, comp: CompMngrCompetition, people_page: str, data: str):
        self.comp = comp
        self.people = parse_people(people_page)
        self.judge_names = parse_judges(people_page)
        self.by_bib = {p.bib: p for p in self.people.values() if p.bib}
        self.data = data
        self.parsed = ParsedCompetition(comp.comp_year_id)
        self.skipped: Counter = Counter()
        self.kept: Counter = Counter()
        self.unmatched = 0

    # people ------------------------------------------------------------------
    def _alias(self, p: Person) -> str:
        cid = f"P{p.pid}"
        if cid not in self.parsed.aliases:
            self.parsed.aliases[cid] = Alias(cid, p.first, p.last, p.full)
        return cid

    def _couple(self, cell: str, block_ids: list[str]) -> str | None:
        """'820 Affonso/Hattleberg' -> couple id (the bib), registering both people."""
        m = re.match(r"^(\d+)\s+(.*)$", cell)
        if not m:
            return None
        bib, names = m.group(1), m.group(2)
        if bib in self.parsed.couples:
            return bib
        lead_name, _, follow_name = names.partition("/")
        leader = self.by_bib.get(bib)
        in_block = [self.people[i] for i in block_ids if i in self.people]
        follower = self._find(follow_name, in_block, exclude=leader) or self._find(
            follow_name, [p for p in self.people.values() if not p.bib], exclude=leader, unique=True)
        if leader is None:
            leader = self._find(lead_name, in_block) or Person(f"x{bib}L", None, lead_name.strip(), bib)
        if follower is None:
            self.unmatched += 1
            follower = Person(f"x{bib}F", None, follow_name.strip(), None)
        self.parsed.couples[bib] = (bib, self._alias(leader), self._alias(follower))
        return bib

    @staticmethod
    def _find(name: str, pool: list[Person], exclude: Person | None = None, unique: bool = False):
        name = name.strip().lower()
        hits = [p for p in pool if p is not exclude and (p.last.lower() == name or p.full.lower() == name)]
        if unique and len(hits) != 1:
            return None
        return hits[0] if hits else None

    # events ------------------------------------------------------------------
    def parse(self) -> ParsedCompetition:
        judge_ids: dict[str, int] = {}
        per_heat: Counter = Counter()
        for heat, name, rounds in parse_blocks(self.data):
            category = _event_category(name)
            excluded = classify_event_name(name)
            if category is None:
                self.skipped["pro_am_or_other"] += 1
                continue
            if excluded != "keep":
                self.skipped[excluded] += 1
                continue
            digits = re.sub(r"\D", "", heat)
            if not digits:
                self.skipped["bad_heat"] += 1
                continue
            # event id: heat number, then a digit for each event sharing the heat
            eid = int(digits) * 10 + per_heat[digits]   # "1088A" and "1088B" share 1088
            per_heat[digits] += 1
            if per_heat[digits] > 10:
                raise ValueError(f"more than 10 events in heat {digits}")
            self._add_event(eid, heat, name, category, rounds, judge_ids)
            self.kept[category] += 1
        return self.parsed

    def _add_event(self, eid, heat, name, category, rounds, judge_ids):
        st = style(name)
        rounds = sorted(rounds, key=lambda r: ROUND_RANK.get(r.name.lower(), 0))
        couples_per_round: list[set[str]] = []
        self.parsed.events.append((eid, name, heat, "Multi", None, None, category))
        for order, rnd in enumerate(rounds):
            rid = ROUND_RANK.get(rnd.name.lower(), order + 1)
            method = "Skated" if rnd.name.lower() == "final" else "Prelims"
            self.parsed.rounds.append((eid, rid, order, rnd.name, None, method))
            seen: set[str] = set()
            totals: Counter = Counter()
            for title, rows in rnd.sections:
                if not rows:
                    continue
                header = rows[0]
                if title.lower() == "final summary":
                    for row in rows[1:]:
                        cid = self._couple(row[0], rnd.ids)
                        if cid:
                            seen.add(cid)
                            place, tie = split_result(row[-1])
                            self.parsed.placements.append((eid, rid, cid, place, None, None, tie))
                    continue
                if title.lower().startswith("rule "):
                    continue  # tie-break detail; the summary already has the result
                judges = []
                for cell in header[1:]:
                    if not re.fullmatch(r"\d+", cell):
                        break
                    judges.append(cell)
                dance = _dance_name(title, st)
                self.parsed.dances.setdefault(dance, _DANCE_ABBR.get(title.strip()))
                result_col = header.index("Result") if "Result" in header else None
                for num in judges:
                    if num not in judge_ids:
                        judge_ids[num] = int(num)
                        full = self.judge_names.get(num)
                        if full:
                            self.parsed.judges[int(num)] = (num, *clean_name(full.split(" ", 1)))
                        else:
                            full = f"{self.comp.name} {self.comp.year} judge {num}"
                            self.parsed.judges[int(num)] = (num, None, full, full)
                for row in rows[1:]:
                    cid = self._couple(row[0], rnd.ids)
                    if not cid:
                        continue
                    seen.add(cid)
                    for num, cell in zip(judges, row[1:1 + len(judges)]):
                        if method == "Prelims":
                            mark = 1 if cell.upper() == "R" else 0
                            totals[cid] += mark
                        else:
                            if not cell.isdigit():
                                continue
                            mark = int(cell)
                        self.parsed.marks.append((eid, rid, dance, int(num), cid, mark))
                    if method == "Skated" and result_col is not None and result_col < len(row):
                        place, _ = split_result(row[result_col])
                        if place is not None:
                            self.parsed.dance_placements.append((eid, rid, dance, cid, place))
            if method == "Prelims":
                for cid in sorted(seen):
                    self.parsed.placements.append((eid, rid, cid, None, None, totals[cid], None))
            couples_per_round.append(seen)

        # Recalled = appears in a later round. Unknown (None) for the last round we have.
        fixed = []
        for p in self.parsed.placements:
            if p[0] != eid or p[3] is not None:
                fixed.append(p)
                continue
            order = next(i for i, r in enumerate(rounds) if ROUND_RANK.get(r.name.lower(), i + 1) == p[1])
            later = set().union(*couples_per_round[order + 1:]) if order + 1 < len(rounds) else None
            recalled = None if later is None else p[2] in later
            fixed.append((p[0], p[1], p[2], None, recalled, p[5], p[6]))
        self.parsed.placements = fixed


def scrape(client: CompMngrClient, comp: CompMngrCompetition):
    people_page, data = client.fetch(comp)
    parser = CompMngrParser(comp, people_page, data)
    parsed = parser.parse()
    if parser.unmatched:
        log.warning("%s: %d followers matched by last name only", comp.slug, parser.unmatched)
    return parsed, parser.kept, parser.skipped
