"""BA (Agentur für Arbeit) vacancy fetch.

This slice ships a fixture adapter. A live Jobbörse client can replace
FixtureBASource later without changing callers. Existing LinkedIn/StepStone
spiders under backend/app/core/spiders and findajob/spiders are a later source.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.config import REPO_ROOT, settings

FIXTURE_PATH = REPO_ROOT / "app" / "fixtures" / "ba_jobs.json"


@dataclass
class Vacancy:
    external_id: str
    title: str
    employer: str
    location: str
    url: str
    description: str
    published_at: str
    source: str = "ba"


class VacancySource(Protocol):
    def fetch(self, query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
        ...


class FixtureBASource:
    """Returns sample Agentur für Arbeit-style vacancies for local UI work."""

    def __init__(self, path: Path = FIXTURE_PATH):
        self.path = path

    def fetch(self, query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        vacancies = [Vacancy(**item) for item in payload]
        query_l = query.strip().lower()
        location_l = location.strip().lower()
        filtered = []
        for vacancy in vacancies:
            haystack = f"{vacancy.title} {vacancy.employer} {vacancy.description}".lower()
            if query_l and query_l not in haystack:
                continue
            if location_l and location_l not in vacancy.location.lower():
                continue
            filtered.append(vacancy)
        return filtered[:limit]


class LiveBASource:
    """TODO: call the public BA Jobbörse API (rest.arbeitsagentur.de)."""

    def fetch(self, query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
        raise NotImplementedError(
            "Live BA fetch is not wired in this slice. Set BA_FETCH_MODE=fixture."
        )


def get_vacancy_source() -> VacancySource:
    if settings.ba_fetch_mode == "live":
        return LiveBASource()
    return FixtureBASource()


def fetch_vacancies(query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
    """Scheduler hook: later cron/APScheduler can call this same function."""
    return get_vacancy_source().fetch(query=query, location=location, limit=limit)
