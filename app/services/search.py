from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.cv_schema import normalize_profile_dict
from app.models import SearchEntry
from app.services.ba_fetch import fetch_vacancies
from app.services.matching import local_match, match_band, summarize_vacancy, vacancy_snippet
from app.services.profile import load_profile_dict

BAND_RANGES = {
    "complete": (90.0, None),
    "suitable": (75.0, 90.0),
    "average": (50.0, 75.0),
    "low": (0.0, 50.0),
}
BAND_LABELS = {
    "complete": "Over 90 · complete",
    "suitable": "Over 75 to 90 · most suitable",
    "average": "Over 50 to 75 · average",
    "low": "Over 0 to 50 · low",
}


def today_iso() -> str:
    return date.today().isoformat()


def parse_iso_date(value: str) -> str:
    text = (value or "").strip()
    if not text:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ""


def profile_directions(db: Session) -> list[str]:
    profile = normalize_profile_dict(load_profile_dict(db))
    return [item for item in profile.get("search_directions") or [] if str(item).strip()]


def date_counts(db: Session) -> list[dict[str, Any]]:
    rows = (
        db.query(SearchEntry.searched_on, func.count(SearchEntry.id))
        .group_by(SearchEntry.searched_on)
        .order_by(SearchEntry.searched_on.desc())
        .all()
    )
    return [
        {"date": searched_on, "count": int(count)}
        for searched_on, count in rows
        if searched_on and int(count) > 0
    ]


def _apply_band_filter(query, band: str):
    bounds = BAND_RANGES.get(band)
    if not bounds:
        return query
    minimum, maximum = bounds
    query = query.filter(SearchEntry.match_score > minimum)
    if maximum is not None:
        query = query.filter(SearchEntry.match_score <= maximum)
    return query


def list_entries(
    db: Session,
    *,
    view: str = "today",
    day: str = "",
    start: str = "",
    end: str = "",
    directions: list[str] | None = None,
    band: str = "",
) -> list[SearchEntry]:
    query = db.query(SearchEntry)
    chosen_view = view if view in {"today", "day", "period", "all"} else "today"
    if chosen_view == "today":
        query = query.filter(SearchEntry.searched_on == today_iso())
    elif chosen_view == "day":
        selected = parse_iso_date(day) or today_iso()
        query = query.filter(SearchEntry.searched_on == selected)
    elif chosen_view == "period":
        start_day = parse_iso_date(start)
        end_day = parse_iso_date(end)
        if start_day:
            query = query.filter(SearchEntry.searched_on >= start_day)
        if end_day:
            query = query.filter(SearchEntry.searched_on <= end_day)
    if directions is not None:
        if not directions:
            return []
        query = query.filter(SearchEntry.direction.in_(directions))
    query = _apply_band_filter(query, band)
    return query.order_by(
        SearchEntry.searched_on.desc(),
        SearchEntry.match_score.desc(),
        SearchEntry.id.desc(),
    ).all()


def run_search(db: Session) -> tuple[int, str]:
    profile = normalize_profile_dict(load_profile_dict(db))
    directions = [item for item in profile.get("search_directions") or [] if str(item).strip()]
    if not directions:
        raise ValueError("Store at least one search direction on the profile before searching.")
    searched_on = today_iso()
    saved = 0
    ba_note = (
        "Live BA fetch is not wired. Saved fixture vacancies for each profile search direction."
        if settings.ba_fetch_mode != "live"
        else "Saved live BA vacancies for each profile search direction."
    )
    for direction in directions:
        vacancies = fetch_vacancies(query=direction, location="", limit=50)
        for vacancy in vacancies:
            payload = vacancy.as_dict()
            payload["direction"] = direction
            score, notes = local_match(profile, payload)
            summary, summary_source = summarize_vacancy(payload)
            existing = (
                db.query(SearchEntry)
                .filter(
                    SearchEntry.searched_on == searched_on,
                    SearchEntry.direction == direction,
                    SearchEntry.source == vacancy.source,
                    SearchEntry.external_id == vacancy.external_id,
                )
                .first()
            )
            if existing is None:
                existing = SearchEntry(
                    searched_on=searched_on,
                    direction=direction,
                    source=vacancy.source,
                    external_id=vacancy.external_id,
                )
                db.add(existing)
            existing.title = vacancy.title
            existing.employer = vacancy.employer
            existing.location = vacancy.location
            existing.url = vacancy.url
            existing.description = vacancy.description
            existing.published_at = vacancy.published_at
            existing.match_score = score
            existing.match_notes = notes
            existing.match_band = match_band(score)
            existing.summary = summary or vacancy_snippet(vacancy.description)
            existing.summary_source = summary_source
            existing.created_at = datetime.utcnow()
            saved += 1
    db.commit()
    return saved, ba_note
