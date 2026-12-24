"""BA (Agentur für Arbeit) vacancy fetch.

This slice ships a fixture adapter. A live Jobbörse client can replace
FixtureBASource later without changing callers. Existing LinkedIn/StepStone
spiders under backend/app/core/spiders and findajob/spiders are a later source.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.config import REPO_ROOT, settings

FIXTURE_PATH = REPO_ROOT / "app" / "fixtures" / "ba_jobs.json"


def _as_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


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
    country: str = ""
    work_mode: str = ""
    languages: list[str] = field(default_factory=list)
    experience_level: str = ""
    industry: str = ""
    skills: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "external_id": self.external_id,
            "title": self.title,
            "employer": self.employer,
            "location": self.location,
            "url": self.url,
            "description": self.description,
            "published_at": self.published_at,
            "source": self.source,
            "country": self.country,
            "work_mode": self.work_mode,
            "languages": list(self.languages),
            "experience_level": self.experience_level,
            "industry": self.industry,
            "skills": list(self.skills),
        }


class VacancySource(Protocol):
    def fetch(self, query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
        ...


def vacancy_from_payload(item: dict[str, Any]) -> Vacancy:
    return Vacancy(
        external_id=str(item.get("external_id") or ""),
        title=str(item.get("title") or ""),
        employer=str(item.get("employer") or ""),
        location=str(item.get("location") or ""),
        url=str(item.get("url") or ""),
        description=str(item.get("description") or ""),
        published_at=str(item.get("published_at") or ""),
        source=str(item.get("source") or "ba"),
        country=str(item.get("country") or ""),
        work_mode=str(item.get("work_mode") or ""),
        languages=_as_list(item.get("languages")),
        experience_level=str(item.get("experience_level") or ""),
        industry=str(item.get("industry") or ""),
        skills=_as_list(item.get("skills")),
    )


class FixtureBASource:
    """Returns sample Agentur für Arbeit-style vacancies for local UI work."""

    def __init__(self, path: Path = FIXTURE_PATH):
        self.path = path

    def fetch(self, query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        vacancies = [vacancy_from_payload(item) for item in payload]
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
