from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.cv_schema import normalize_profile_dict
from app.models import APPLICATION_STATUSES, Application, Job, SearchEntry
from app.services.ba_fetch import BAFetchError, Vacancy, iter_vacancies
from app.services.jobs import upsert_vacancy
from app.services.vacancy_status import ensure_application
from app.services.matching import (
    local_match_details,
    match_band,
    normalize_vacancy_fields,
    vacancy_snippet,
)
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
    "most suitable": "Over 75 to 90 · most suitable",
    "average": "Over 50 to 75 · average",
    "low": "Over 0 to 50 · low",
}
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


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


def parse_month(value: str) -> date:
    text = (value or "").strip()
    try:
        year_text, month_text = text.split("-", 1)
        return date(int(year_text), int(month_text), 1)
    except (TypeError, ValueError):
        today = date.today()
        return date(today.year, today.month, 1)


def profile_directions(db: Session) -> list[str]:
    profile = normalize_profile_dict(load_profile_dict(db))
    return [item for item in profile.get("search_directions") or [] if str(item).strip()]


def ensure_search_vacancies(db: Session) -> None:
    """Keep search rows tied to stored vacancies in the jobs table."""
    changed = False
    for entry in db.query(SearchEntry).all():
        job = entry.job
        if job is None and entry.job_id:
            job = db.query(Job).filter(Job.id == entry.job_id).first()
        if job is None:
            job = (
                db.query(Job)
                .filter(Job.source == entry.source, Job.external_id == entry.external_id)
                .first()
            )
        if job is None:
            job = upsert_vacancy(
                db,
                {
                    "source": entry.source,
                    "external_id": entry.external_id,
                    "title": entry.title,
                    "employer": entry.employer,
                    "location": entry.location,
                    "url": entry.url,
                    "description": entry.description,
                    "published_at": entry.published_at,
                },
            )
            changed = True
        if entry.job_id != job.id:
            entry.job_id = job.id
            changed = True
        if job.application is None:
            ensure_application(db, job)
            changed = True
    if changed:
        db.commit()


def date_counts(db: Session) -> list[dict[str, Any]]:
    ensure_search_vacancies(db)
    rows = (
        db.query(SearchEntry.searched_on, func.count(SearchEntry.id))
        .join(Job, SearchEntry.job_id == Job.id)
        .group_by(SearchEntry.searched_on)
        .order_by(SearchEntry.searched_on.desc())
        .all()
    )
    return [
        {"date": searched_on, "count": int(count)}
        for searched_on, count in rows
        if searched_on and int(count) > 0
    ]


def date_count_map(db: Session) -> dict[str, int]:
    return {item["date"]: item["count"] for item in date_counts(db)}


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
    status: str = "new",
) -> list[SearchEntry]:
    ensure_search_vacancies(db)
    query = (
        db.query(SearchEntry)
        .options(joinedload(SearchEntry.job).joinedload(Job.application))
        .join(Job, SearchEntry.job_id == Job.id)
        .outerjoin(Application, Application.job_id == Job.id)
    )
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
    allowed = {"all", *APPLICATION_STATUSES}
    chosen_status = status if status in allowed else "new"
    if chosen_status == "new":
        query = query.filter((Application.id.is_(None)) | (Application.status == "new"))
    elif chosen_status != "all":
        query = query.filter(Application.status == chosen_status)
    return query.order_by(
        SearchEntry.searched_on.desc(),
        SearchEntry.match_score.desc(),
        SearchEntry.id.desc(),
    ).all()


def _shift_month(month_start: date, delta: int) -> date:
    month_index = month_start.month - 1 + delta
    year = month_start.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, 1)


def calendar_month(
    *,
    month: str = "",
    view: str = "today",
    day: str = "",
    start: str = "",
    end: str = "",
    counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    counts = counts or {}
    focus = parse_month(month) if month else None
    if focus is None:
        if view == "period" and parse_iso_date(start):
            focus = date.fromisoformat(parse_iso_date(start)).replace(day=1)
        elif view == "day" and parse_iso_date(day):
            focus = date.fromisoformat(parse_iso_date(day)).replace(day=1)
        else:
            today = date.today()
            focus = date(today.year, today.month, 1)

    range_start = parse_iso_date(start) if view == "period" else ""
    range_end = parse_iso_date(end) if view == "period" else ""
    if range_start and range_end and range_end < range_start:
        range_start, range_end = range_end, range_start
    selected_day = ""
    if view == "today":
        selected_day = today_iso()
    elif view == "day":
        selected_day = parse_iso_date(day) or today_iso()

    weeks: list[list[dict[str, Any]]] = []
    first_weekday, days_in_month = calendar.monthrange(focus.year, focus.month)
    cursor = focus - timedelta(days=first_weekday)
    for _week in range(6):
        week: list[dict[str, Any]] = []
        for _day in range(7):
            iso = cursor.isoformat()
            in_month = cursor.month == focus.month
            in_range = bool(range_start and range_end and range_start <= iso <= range_end)
            count = int(counts.get(iso) or 0)
            week.append(
                {
                    "iso": iso,
                    "day": cursor.day,
                    "in_month": in_month,
                    "count": count if count > 0 else 0,
                    "in_range": in_range,
                    "range_start": bool(range_start and iso == range_start),
                    "range_end": bool(range_end and iso == range_end),
                    "selected": iso == selected_day,
                    "today": iso == today_iso(),
                }
            )
            cursor += timedelta(days=1)
        weeks.append(week)
        if cursor.month != focus.month and cursor > focus:
            break

    prev_month = _shift_month(focus, -1)
    next_month = _shift_month(focus, 1)
    return {
        "label": focus.strftime("%B %Y"),
        "month": focus.strftime("%Y-%m"),
        "prev_month": prev_month.strftime("%Y-%m"),
        "next_month": next_month.strftime("%Y-%m"),
        "weekdays": WEEKDAYS,
        "weeks": weeks,
        "range_start": range_start,
        "range_end": range_end,
    }


def ba_search_note() -> str:
    if settings.ba_fetch_mode == "fixture":
        return "Saved fixture vacancies for each profile search direction."
    return "Saved live Agentur für Arbeit vacancies for each profile search direction."


def iter_search(db: Session):
    """Yield each stored search result as soon as that vacancy is ready."""
    profile = normalize_profile_dict(load_profile_dict(db))
    directions = [item for item in profile.get("search_directions") or [] if str(item).strip()]
    if not directions:
        raise ValueError("Store at least one search direction on the profile before searching.")
    searched_on = today_iso()
    location = str((profile.get("location") or {}).get("city") or "").strip()
    for direction in directions:
        for vacancy in iter_vacancies(query=direction, location=location, limit=10):
            extracted = vacancy.as_dict()
            extracted["raw"] = dict(vacancy.raw or {})
            payload, summary, summary_source = normalize_vacancy_fields(extracted)
            payload["direction"] = direction
            payload["external_id"] = vacancy.external_id
            payload["source"] = vacancy.source
            stored = Vacancy(
                external_id=vacancy.external_id,
                title=str(payload.get("title") or vacancy.title),
                employer=str(payload.get("employer") or vacancy.employer),
                location=str(payload.get("location") or vacancy.location),
                url=str(payload.get("url") or vacancy.url),
                description=str(payload.get("description") or vacancy.description),
                published_at=str(payload.get("published_at") or vacancy.published_at),
                source=vacancy.source,
                country=str(payload.get("country") or vacancy.country),
                work_mode=str(payload.get("work_mode") or vacancy.work_mode),
                languages=list(payload.get("languages") or []),
                experience_level=str(payload.get("experience_level") or ""),
                industry=str(payload.get("industry") or vacancy.industry),
                skills=list(payload.get("skills") or []),
            )
            job = upsert_vacancy(db, stored)
            details = local_match_details(profile, payload)
            score = float(details["score"])
            notes = str(details["notes"])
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
                    source=stored.source,
                    external_id=stored.external_id,
                    title=stored.title,
                )
                db.add(existing)
            existing.job_id = job.id
            existing.title = stored.title
            existing.employer = stored.employer
            existing.location = stored.location
            existing.url = stored.url
            existing.description = stored.description
            existing.published_at = stored.published_at
            existing.match_score = score
            existing.match_notes = notes
            existing.match_parts = list(details.get("parts") or [])
            existing.match_band = match_band(score)
            existing.summary = summary or vacancy_snippet(vacancy.description)
            existing.summary_source = summary_source
            existing.created_at = datetime.utcnow()
            db.commit()
            existing = (
                db.query(SearchEntry)
                .options(joinedload(SearchEntry.job).joinedload(Job.application))
                .filter(SearchEntry.id == existing.id)
                .one()
            )
            yield existing


def run_search(db: Session) -> tuple[int, str]:
    saved = sum(1 for _entry in iter_search(db))
    return saved, ba_search_note()
