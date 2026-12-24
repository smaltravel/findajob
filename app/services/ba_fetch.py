"""BA (Agentur für Arbeit) vacancy fetch.

Live search uses the public Jobbörse API. Initial vacancy fields are extracted
with code. Fixture mode remains available for offline UI work.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Protocol
from urllib.parse import quote

import httpx

from app.config import REPO_ROOT, settings

FIXTURE_PATH = REPO_ROOT / "app" / "fixtures" / "ba_jobs.json"
BA_SEARCH_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs"
BA_DETAIL_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/{code}"
BA_JOB_PAGE = "https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}"
BA_API_KEY = "jobboerse-jobsuche"
BA_HEADERS = {
    "X-API-Key": BA_API_KEY,
    "Accept": "application/json",
    "User-Agent": "findajob-local-mvp",
}


class BAFetchError(RuntimeError):
    """Raised when the live Jobbörse request fails."""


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
    raw: dict[str, Any] = field(default_factory=dict)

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

    def iter_fetch(self, query: str = "", location: str = "", limit: int = 20) -> Iterator[Vacancy]:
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
        raw=dict(item),
    )


def ba_search_queries(direction: str) -> list[str]:
    """Keep the full direction first, then shorter fallbacks for long phrases."""
    text = " ".join((direction or "").split())
    queries: list[str] = []

    def add(value: str) -> None:
        cleaned = " ".join(value.split()).strip(" -/,;")
        if cleaned and cleaned not in queries:
            queries.append(cleaned)

    add(text)
    for separator in ("/", "–", "—", "|"):
        if separator in text:
            add(text.split(separator, 1)[0])
    words = re.findall(r"[A-Za-zÄÖÜäöüß0-9+#.]+", text)
    if len(words) > 3:
        add(" ".join(words[:3]))
    if len(words) > 2:
        add(" ".join(words[:2]))
    return queries


def _location_text(payload: dict[str, Any]) -> tuple[str, str]:
    locations = payload.get("stellenlokationen") or payload.get("arbeitsorte") or []
    first = locations[0] if locations else {}
    address = first.get("adresse") if isinstance(first, dict) and "adresse" in first else first
    if not isinstance(address, dict):
        address = {}
    city = str(address.get("ort") or "").strip()
    region = str(address.get("region") or "").replace("_", " ").strip()
    country = str(address.get("land") or "").strip()
    parts = [part for part in (city, region) if part]
    return ", ".join(parts), country


def extract_ba_vacancy(listing: dict[str, Any], detail: dict[str, Any] | None = None) -> Vacancy:
    """Map Jobbörse JSON onto vacancy fields with code only."""
    payload = dict(listing or {})
    if detail:
        payload.update({key: value for key, value in detail.items() if value not in (None, "", [])})
    refnr = str(payload.get("referenznummer") or payload.get("refnr") or "").strip()
    title = str(payload.get("stellenangebotsTitel") or payload.get("titel") or payload.get("beruf") or "").strip()
    employer = str(payload.get("firma") or payload.get("arbeitgeber") or "").strip()
    location, country = _location_text(payload)
    description = str(
        payload.get("stellenangebotsBeschreibung")
        or payload.get("stellenbeschreibung")
        or ""
    ).strip()
    published = str(
        payload.get("datumErsteVeroeffentlichung")
        or payload.get("aktuelleVeroeffentlichungsdatum")
        or (payload.get("veroeffentlichungszeitraum") or {}).get("von")
        or ""
    ).strip()
    homeoffice = payload.get("homeofficemoeglich")
    work_mode = "hybrid" if homeoffice is True else ""
    url = BA_JOB_PAGE.format(refnr=quote(refnr, safe="-_.")) if refnr else str(payload.get("externeURL") or "")
    raw = {
        "referenznummer": refnr,
        "title": title,
        "employer": employer,
        "location": location,
        "country": country,
        "work_mode": work_mode,
        "homeofficemoeglich": homeoffice,
        "hauptberuf": str(payload.get("hauptberuf") or payload.get("beruf") or ""),
        "description": description,
        "published_at": published,
        "url": url,
        "externeURL": str(payload.get("externeURL") or ""),
        "arbeitszeitVollzeit": payload.get("arbeitszeitVollzeit"),
    }
    return Vacancy(
        external_id=refnr or title,
        title=title,
        employer=employer,
        location=location,
        url=url,
        description=description,
        published_at=published,
        country=country,
        work_mode=work_mode,
        industry=str(raw["hauptberuf"]),
        raw=raw,
    )


class FixtureBASource:
    """Returns sample Agentur für Arbeit-style vacancies for local UI work."""

    def __init__(self, path: Path = FIXTURE_PATH):
        self.path = path

    def fetch(self, query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
        return list(self.iter_fetch(query=query, location=location, limit=limit))

    def iter_fetch(self, query: str = "", location: str = "", limit: int = 20) -> Iterator[Vacancy]:
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        vacancies = [vacancy_from_payload(item) for item in payload]
        query_l = query.strip().lower()
        location_l = location.strip().lower()
        yielded = 0
        for vacancy in vacancies:
            haystack = f"{vacancy.title} {vacancy.employer} {vacancy.description}".lower()
            if query_l and query_l not in haystack:
                continue
            if location_l and location_l not in vacancy.location.lower():
                continue
            yield vacancy
            yielded += 1
            if yielded >= limit:
                break


class LiveBASource:
    """Search the public Agentur für Arbeit Jobbörse and extract fields with code."""

    def fetch(self, query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
        return list(self.iter_fetch(query=query, location=location, limit=limit))

    def iter_fetch(self, query: str = "", location: str = "", limit: int = 20) -> Iterator[Vacancy]:
        listings = self._search_listings(query=query, location=location, limit=limit)
        with httpx.Client(timeout=30.0, headers=BA_HEADERS) as client:
            for listing in listings:
                detail = self._fetch_detail(client, str(listing.get("referenznummer") or ""))
                yield extract_ba_vacancy(listing, detail)

    def _search_listings(self, query: str, location: str, limit: int) -> list[dict[str, Any]]:
        last_error: Exception | None = None
        for candidate in ba_search_queries(query) or [""]:
            try:
                listings = self._request_search(candidate, location, limit)
            except BAFetchError as exc:
                last_error = exc
                continue
            if listings:
                return listings[:limit]
        if last_error:
            raise last_error
        return []

    def _request_search(self, query: str, location: str, limit: int) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "angebotsart": 1,
            "page": 1,
            "size": max(1, min(limit, 50)),
            "pav": "false",
        }
        if query.strip():
            params["was"] = query.strip()
        if location.strip():
            params["wo"] = location.strip()
            params["umkreis"] = 50
        try:
            with httpx.Client(timeout=30.0, headers=BA_HEADERS) as client:
                response = client.get(BA_SEARCH_URL, params=params)
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            raise BAFetchError(
                f"BA Jobbörse search failed with HTTP {exc.response.status_code}."
            ) from exc
        except httpx.HTTPError as exc:
            raise BAFetchError(f"BA Jobbörse search failed: {exc}") from exc
        except ValueError as exc:
            raise BAFetchError("BA Jobbörse search returned invalid JSON.") from exc
        listings = payload.get("ergebnisliste") or payload.get("stellenangebote") or []
        return [item for item in listings if isinstance(item, dict)]

    def _fetch_detail(self, client: httpx.Client, refnr: str) -> dict[str, Any]:
        if not refnr:
            return {}
        code = base64.b64encode(refnr.encode("utf-8")).decode("ascii")
        try:
            response = client.get(BA_DETAIL_URL.format(code=code))
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}


def get_vacancy_source() -> VacancySource:
    if settings.ba_fetch_mode == "fixture":
        return FixtureBASource()
    return LiveBASource()


def fetch_vacancies(query: str = "", location: str = "", limit: int = 20) -> list[Vacancy]:
    """Scheduler hook: later cron/APScheduler can call this same function."""
    return get_vacancy_source().fetch(query=query, location=location, limit=limit)


def iter_vacancies(query: str = "", location: str = "", limit: int = 20) -> Iterator[Vacancy]:
    return get_vacancy_source().iter_fetch(query=query, location=location, limit=limit)
