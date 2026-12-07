"""Scrape one competition: list events -> filter -> fetch -> classify -> rows."""

from __future__ import annotations

import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .classify import KEEP_CATEGORIES, classify_event, classify_event_name, couple_member_ids
from .client import FeedError, NdcaClient
from .parse import ParsedCompetition

log = logging.getLogger(__name__)


@dataclass
class CompetitionScrape:
    comp_year_id: int
    parsed: ParsedCompetition
    events_listed: int
    skipped: Counter = field(default_factory=Counter)
    categories: Counter = field(default_factory=Counter)


def _safe(fn, *args):
    try:
        return fn(*args)
    except FeedError as e:
        log.warning("feed error: %s", e)
        return None


def scrape_competition(client: NdcaClient, cyi: int, workers: int = 6) -> CompetitionScrape:
    try:
        listed = client.event_list(cyi)
    except FeedError as e:
        log.info("cyi=%s has no event results (%s)", cyi, e)
        listed = []

    skipped: Counter = Counter()
    to_fetch = []
    for e in listed:
        cat = classify_event_name(e.get("Name", ""))
        if cat == "keep":
            to_fetch.append(e["ID"])
        else:
            skipped[cat] += 1
    log.info("cyi=%s: %d events listed, %d pass name filter", cyi, len(listed), len(to_fetch))

    with ThreadPoolExecutor(workers) as pool:
        events = [ev for ev in pool.map(lambda eid: _safe(client.event, cyi, eid), to_fetch) if ev]
    skipped["fetch_failed"] += len(to_fetch) - len(events)

    # Pro/Am status for every couple member decides pro-am vs amateur vs professional.
    people = sorted(set().union(*(couple_member_ids(ev) for ev in events))) if events else []
    with ThreadPoolExecutor(workers) as pool:
        profiles = [p for p in pool.map(lambda pid: _safe(client.competitor, cyi, pid), people) if p]
    profiles = [p["Competitor"] for p in profiles if p.get("Competitor")]
    status = {p["ID"]: p.get("Pro_Am_Status") for p in profiles}
    log.info("cyi=%s: fetched %d events, %d/%d profiles", cyi, len(events), len(profiles), len(people))

    parser = ParsedCompetition(cyi)
    categories: Counter = Counter()
    for ev in events:
        cat = classify_event(ev, status)
        if cat in KEEP_CATEGORIES:
            parser.add_event(ev, cat)
            categories[cat] += 1
        else:
            skipped[cat] += 1
    for p in profiles:
        parser.add_profile(p)  # only applies to people dancing in kept events

    skipped = Counter({k: v for k, v in skipped.items() if v})
    return CompetitionScrape(cyi, parser, len(listed), skipped, categories)
