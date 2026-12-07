"""Turn ndcapremier JSON into competition-scoped rows.

Rows here still use the site's local references (competitor 'A863', judge id 91,
dance name). db.py resolves those to global people / judges / dances on load.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import logging

log = logging.getLogger(__name__)


# --- small helpers -----------------------------------------------------------

def _num(v):
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


def _int(v):
    n = _num(v)
    return int(n) if n is not None and n == n.to_integral_value() else None


def _parse_dt(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    for fmt in ("%m/%d/%Y %I:%M %p", "%m/%d/%Y %I:%M:%S %p", "%Y-%m-%d %I:%M:%S %p",
                "%Y-%m-%d %H:%M:%S", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _parse_date(s: str | None) -> date | None:
    dt = _parse_dt(s)
    return dt.date() if dt else None


def clean_name(parts) -> tuple[str | None, str | None, str]:
    """Name arrays look like ["Aiden","Aagard"]; '.' is a placeholder."""
    parts = [p.strip() for p in (parts or []) if p and p.strip() not in ("", ".")]
    if not parts:
        return None, None, ""
    if len(parts) == 1:
        return None, parts[0], parts[0]
    return parts[0], " ".join(parts[1:]), " ".join(parts)


def name_key(full_name: str) -> str:
    """Normalized name for matching when there's no global id."""
    s = unicodedata.normalize("NFKD", full_name or "").encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def split_result(result) -> tuple[int | None, str | None]:
    """Summary Result is like ["3"] or ["TIE","4"] -> (placement, tie note)."""
    if result is None:
        return None, None
    cells = [str(x) for x in (result if isinstance(result, list) else [result])]
    place = next((n for n in (_int(c) for c in reversed(cells)) if n is not None), None)
    notes = [c for c in cells if _int(c) is None and c.strip()]
    return place, " ".join(notes) or None


# --- competition-level -------------------------------------------------------

def competition_row(cy: dict) -> dict:
    loc = cy.get("Approved_Location") or []
    return {
        "comp_year_id": cy["Comp_Year_ID"],
        "competition_id": cy["Competition_ID"],
        "name": cy.get("Comp_Year_Name") or cy.get("Competition_Name"),
        "year": cy.get("Comp_Year"),
        "start_date": _parse_date(cy.get("Start_Date")),
        "end_date": _parse_date(cy.get("End_Date")),
        "city": loc[0] if len(loc) > 0 else None,
        "state": loc[1] if len(loc) > 1 else None,
        "organizers": cy.get("Organizers"),
        "website": cy.get("Website"),
        "results_published_at": _parse_dt((cy.get("Publish_Dates") or {}).get("Results")),
    }


@dataclass
class Alias:
    competitor_id: str
    first_name: str | None
    last_name: str | None
    full_name: str
    server_id: int | None = None
    gender: str | None = None
    pro_am_status: str | None = None
    studio: str | None = None


@dataclass
class ParsedCompetition:
    comp_year_id: int
    aliases: dict[str, Alias] = field(default_factory=dict)              # competitor_id ->
    judges: dict[int, tuple] = field(default_factory=dict)              # local id -> (letter, first, last, full)
    dances: dict[str, str | None] = field(default_factory=dict)         # name -> abbreviation
    couples: dict[str, tuple] = field(default_factory=dict)             # couple_id -> (bib, leader cid, follower cid)
    events: list[tuple] = field(default_factory=list)       # (event_id, name, heat, classification, floor, entries, category)
    rounds: list[tuple] = field(default_factory=list)       # (event_id, round_id, order, name, starts_at, method)
    marks: list[tuple] = field(default_factory=list)        # (event_id, round_id, dance name, judge local id, couple_id, mark)
    placements: list[tuple] = field(default_factory=list)   # (event_id, round_id, couple_id, place, recalled, total, tie)
    dance_placements: list[tuple] = field(default_factory=list)  # (event_id, round_id, dance name, couple_id, place)
    penalties: list[tuple] = field(default_factory=list)    # (event_id, round_id, dance name, couple_id, adjustment, reason)

    # -- builders -------------------------------------------------------------

    def _see_couple(self, c: dict) -> None:
        cid = c["ID"]
        parts = c.get("Participants") or []
        for p in parts:
            pid = p.get("ID")
            if pid and pid not in self.aliases:
                first, last, full = clean_name(p.get("Name"))
                self.aliases[pid] = Alias(pid, first, last, full)
        if cid not in self.couples:
            ids = [p.get("ID") for p in parts]
            self.couples[cid] = (c.get("Bib"), ids[0] if ids else None, ids[1] if len(ids) > 1 else None)

    def add_profile(self, profile: dict) -> None:
        a = self.aliases.get(profile.get("ID"))
        if a:
            a.server_id = profile.get("Server_ID")
            a.gender = profile.get("Gender")
            a.pro_am_status = profile.get("Pro_Am_Status")
            a.studio = (profile.get("Keywords") or "").strip() or None

    def add_event(self, ev: dict, category: str) -> None:
        eid = ev["ID"]
        self.events.append((eid, (ev.get("Name") or "").strip(), ev.get("Heat"),
                            ev.get("Classification"), ev.get("Floor"), ev.get("Entries"), category))
        for order, rnd in enumerate(ev.get("Rounds") or []):
            self._add_round(eid, order, rnd)

    def _add_round(self, eid: int, order: int, rnd: dict) -> None:
        rid, method = rnd["ID"], rnd.get("Scoring_Method")
        self.rounds.append((eid, rid, order, rnd.get("Name"), _parse_dt(rnd.get("Date_Time")), method))

        for dance in rnd.get("Dances") or []:
            dname = (dance.get("Dance_Name") or f"Dance {dance.get('Dance_ID')}").strip()
            self.dances.setdefault(dname, dance.get("Dance_Abbreviation"))
            judges = dance.get("Judges") or []
            for j in judges:
                if j["ID"] not in self.judges:
                    self.judges[j["ID"]] = (j.get("Judge_Letter"), *clean_name(j.get("Name")))
            for c in dance.get("Competitors") or []:
                self._see_couple(c)
                for j, mark in zip(judges, c.get("Marks") or []):
                    m = _int(mark)
                    if m is not None:
                        self.marks.append((eid, rid, dname, j["ID"], c["ID"], m))
                    elif mark not in (None, ""):
                        log.warning("non-integer mark %r (event %s round %s couple %s) skipped",
                                    mark, eid, rid, c["ID"])
                if method == "Skated" and _int(c.get("Result")) is not None:
                    self.dance_placements.append((eid, rid, dname, c["ID"], _int(c.get("Result"))))
            bib_to_couple = {c.get("Bib"): c["ID"] for c in dance.get("Competitors") or []}
            for p in dance.get("Penalties") or []:
                self.penalties.append((eid, rid, dname, p.get("ID") or bib_to_couple.get(p.get("Bib")),
                                       _num(p.get("Adjustment")), p.get("Reason")))

        summary = (rnd.get("Summary") or {}).get("Competitors")
        if not summary and method == "Skated" and len(rnd.get("Dances") or []) == 1:
            # Single-dance final without a summary block: the dance result is the placement.
            for c in rnd["Dances"][0].get("Competitors") or []:
                self.placements.append((eid, rid, c["ID"], _int(c.get("Result")), None, None, None))
            return

        for c in summary or []:
            self._see_couple(c)
            if method == "Prelims":
                place, tie = None, None
                recalled = None if c.get("Recalled") is None else bool(c.get("Recalled"))
            else:
                place, tie = split_result(c.get("Result"))
                recalled = None
            self.placements.append((eid, rid, c["ID"], place, recalled, _int(c.get("Total")), tie))
