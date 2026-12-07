"""HTTP client for the (undocumented) ndcapremier.com JSON feeds."""

from __future__ import annotations

import json
import logging
import threading
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

BASE_URL = "https://ndcapremier.com"


class FeedError(Exception):
    """The feed answered with Status 0 (e.g. 'Event not found')."""


class NdcaClient:
    def __init__(self, base_url: str = BASE_URL, min_interval: float = 0.1, timeout: float = 60):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.min_interval = min_interval  # global throttle across threads
        self._lock = threading.Lock()
        self._last = 0.0
        self.requests_made = 0

        self.session = requests.Session()
        retry = Retry(
            total=5,
            backoff_factor=2,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",),
            respect_retry_after_header=True,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=16, pool_maxsize=16)
        self.session.mount("https://", adapter)
        self.session.headers["User-Agent"] = "compdata-results-scraper/1.0"

    def _throttle(self) -> None:
        with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def get(self, path: str, **params) -> dict:
        self._throttle()
        resp = self.session.get(f"{self.base_url}{path}", params=params, timeout=self.timeout)
        resp.raise_for_status()
        self.requests_made += 1
        data = json.loads(resp.content.decode("utf-8-sig"))
        if data.get("Status") != 1:
            desc = (data.get("Error") or {}).get("Description", "unknown error")
            raise FeedError(f"{path} {params}: {desc}")
        return data

    # --- feeds -------------------------------------------------------------

    def comp_years(self) -> list[dict]:
        """Every competition-year on the site (≈2,400 rows)."""
        return self.get("/feed/compyears/")["Events"]

    def event_list(self, cyi: int) -> list[dict]:
        """[{ID, Name}, ...] for every event with results in a competition."""
        return self.get("/feed/results/", cyi=cyi, list="events")["Result"]["Events"]

    def event(self, cyi: int, event_id: int) -> dict:
        """Full results for one event (all rounds, dances, judges and marks)."""
        return self.get("/feed/results/", cyi=cyi, event=event_id)["Result"]["Event"]

    def competitor_list(self, cyi: int) -> dict:
        """{'Publish_Date': ..., 'Result': [{ID, Name}, ...]}"""
        return self.get("/feed/results/", cyi=cyi, date=int(time.time() * 1000))

    def competitor(self, cyi: int, competitor_id: str) -> dict:
        """One competitor's profile (gender, studio keywords) and all their events."""
        return self.get("/feed/results/", cyi=cyi, id=competitor_id)["Result"]

    def leaderboard_people(self) -> dict[int, tuple[int, str]]:
        """server_id -> (NDCA number, name as listed) for everyone ranked on the Premier
        leaderboard in any season."""
        out: dict[int, tuple[int, str]] = {}
        seasons = self.get("/feed/circuit/season/")["Result"]["Seasons"]
        for season in seasons:
            try:
                cats = self.get("/feed/circuit/season/", season=season["ID"])["Result"]["Categories"]
            except FeedError as e:
                log.warning("leaderboard season %s: %s", season.get("ID"), e)
                continue
            for cat in cats or []:
                for entry in cat.get("Competitors") or []:
                    for p in entry.get("Participants") or []:
                        if p.get("ID") and p.get("NDCA_Number"):
                            name = " ".join(x.strip() for x in (p.get("First_Name"), p.get("Last_Name")) if x and x.strip())
                            out[int(p["ID"])] = (int(p["NDCA_Number"]), name or None)
        return out
