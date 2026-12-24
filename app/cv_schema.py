from __future__ import annotations

import json
from copy import deepcopy
from datetime import date
from typing import Any

from jsonschema import Draft202012Validator

from app.config import settings

LANGUAGE_LEVELS = ("native", "a1", "a2", "b1", "b2", "c1", "c2")
LANGUAGE_LABELS = {
    "native": "native",
    "a1": "a1",
    "a2": "a2",
    "b1": "b1",
    "b2": "b2",
    "c1": "c1",
    "c2": "c2",
}
LEGACY_LANGUAGE_MAP = {
    15: "a1",
    30: "a2",
    45: "b1",
    60: "b2",
    75: "c1",
    90: "c2",
    100: "native",
}
EDUCATION_DEGREES = (
    "bachelor",
    "master",
    "phd",
    "diploma",
    "college",
    "high_school",
    "course",
)
LOCATION_TYPES = ("remote", "onsite", "hybrid", "any")
MONTHS = tuple(range(1, 13))
MONTH_LABELS = {
    1: "01",
    2: "02",
    3: "03",
    4: "04",
    5: "05",
    6: "06",
    7: "07",
    8: "08",
    9: "09",
    10: "10",
    11: "11",
    12: "12",
}


def load_cv_schema() -> dict[str, Any]:
    return json.loads(settings.cv_schema_path.read_text(encoding="utf-8"))


def empty_profile() -> dict[str, Any]:
    return {
        "name": "",
        "email": "",
        "phone": "",
        "summary": "",
        "total_experience_months": 0,
        "skills": [],
        "education": [],
        "location": {"country": "", "city": "", "location_type": "any"},
        "experience": [],
        "industries": [],
        "languages": {},
        "search_directions": [],
        "bios": {},
        "cv_language": "both",
    }


def _optional_int(value: Any, *, minimum: int | None = None, maximum: int | None = None) -> int | None:
    if value in (None, "", False):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if minimum is not None and number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def normalize_language_level(value: Any) -> str:
    if value is None:
        return "b2"
    text = str(value).strip().lower()
    if text in LANGUAGE_LEVELS:
        return text
    if text in {"native speaker", "mother tongue"}:
        return "native"
    try:
        number = int(float(text))
    except (TypeError, ValueError):
        return "b2"
    nearest = min(LEGACY_LANGUAGE_MAP, key=lambda level: abs(level - number))
    return LEGACY_LANGUAGE_MAP[nearest]


def months_between(
    start_month: int | None,
    start_year: int | None,
    end_month: int | None,
    end_year: int | None,
    *,
    current: bool = False,
    today: date | None = None,
) -> int | None:
    if not start_month or not start_year:
        return None
    today = today or date.today()
    if current or not end_year:
        end_month = today.month
        end_year = today.year
    elif not end_month:
        end_month = 12
    months = (end_year - start_year) * 12 + (end_month - start_month)
    if months < 0:
        return 0
    return max(months, 1)


def format_period(item: dict[str, Any]) -> str:
    start_month = item.get("start_month")
    start_year = item.get("start_year")
    if not start_month or not start_year:
        months = int(item.get("total_months") or 0)
        return f"{months} months" if months else "Dates not set"
    start = f"{int(start_month):02d}/{int(start_year)}"
    if item.get("current") or not item.get("end_year"):
        end = "present"
    else:
        end_month = item.get("end_month") or 12
        end = f"{int(end_month):02d}/{int(item['end_year'])}"
    months = int(item.get("total_months") or 0)
    suffix = f" · {months} months" if months else ""
    return f"{start} – {end}{suffix}"


def _normalize_dated_entry(item: dict[str, Any]) -> dict[str, Any]:
    start_month = _optional_int(item.get("start_month"), minimum=1, maximum=12)
    start_year = _optional_int(item.get("start_year"), minimum=1950, maximum=2100)
    current = bool(item.get("current"))
    end_month = None if current else _optional_int(item.get("end_month"), minimum=1, maximum=12)
    end_year = None if current else _optional_int(item.get("end_year"), minimum=1950, maximum=2100)
    if start_month and start_year and not current and not end_year and not end_month:
        current = True
    computed = months_between(start_month, start_year, end_month, end_year, current=current)
    try:
        legacy_months = int(item.get("total_months") or 0)
    except (TypeError, ValueError):
        legacy_months = 0
    return {
        "start_month": start_month,
        "start_year": start_year,
        "end_month": end_month,
        "end_year": end_year,
        "current": current,
        "total_months": computed if computed is not None else max(legacy_months, 0),
    }


def normalize_profile_dict(raw: dict[str, Any] | None) -> dict[str, Any]:
    profile = empty_profile()
    if not raw:
        return profile

    for key in ("name", "email", "phone", "summary"):
        if raw.get(key) is not None:
            profile[key] = str(raw.get(key) or "")

    skills = raw.get("skills") or []
    if isinstance(skills, str):
        skills = [part.strip() for part in skills.split(",") if part.strip()]
    profile["skills"] = [str(item).strip() for item in skills if str(item).strip()]

    industries = raw.get("industries") or []
    if isinstance(industries, str):
        industries = [part.strip() for part in industries.split(",") if part.strip()]
    profile["industries"] = [str(item).strip() for item in industries if str(item).strip()]

    location = raw.get("location") or {}
    if not isinstance(location, dict):
        location = {}
    location_type = str(location.get("location_type") or "any")
    if location_type not in LOCATION_TYPES:
        location_type = "any"
    profile["location"] = {
        "country": str(location.get("country") or ""),
        "city": str(location.get("city") or ""),
        "location_type": location_type,
    }

    education = []
    for item in raw.get("education") or []:
        if not isinstance(item, dict):
            continue
        degree = str(item.get("degree") or "course")
        if degree not in EDUCATION_DEGREES:
            degree = "course"
        dated = _normalize_dated_entry(item)
        education.append(
            {
                "degree": degree,
                "title": str(item.get("title") or ""),
                "institution": str(item.get("institution") or ""),
                **dated,
            }
        )
    profile["education"] = education

    experience = []
    for item in raw.get("experience") or []:
        if not isinstance(item, dict):
            continue
        dated = _normalize_dated_entry(item)
        experience.append(
            {
                "company": str(item.get("company") or ""),
                "position": str(item.get("position") or ""),
                "description": str(item.get("description") or ""),
                **dated,
            }
        )
    profile["experience"] = experience

    languages = raw.get("languages") or {}
    if isinstance(languages, list):
        parsed = {}
        for item in languages:
            if isinstance(item, dict) and item.get("name"):
                parsed[str(item["name"])] = normalize_language_level(item.get("level"))
            elif isinstance(item, str) and item.strip():
                parsed[item.strip()] = "b2"
        languages = parsed
    if isinstance(languages, dict):
        profile["languages"] = {
            str(name): normalize_language_level(level)
            for name, level in languages.items()
            if str(name).strip()
        }

    directions = raw.get("search_directions") or []
    if isinstance(directions, str):
        directions = [part.strip() for part in directions.split(",") if part.strip()]
    seen_directions: set[str] = set()
    cleaned_directions: list[str] = []
    for item in directions:
        text = str(item).strip()
        key = text.lower()
        if text and key not in seen_directions:
            cleaned_directions.append(text)
            seen_directions.add(key)
    profile["search_directions"] = cleaned_directions

    bios_raw = raw.get("bios") or {}
    stored_bios: dict[str, str] = {}
    if isinstance(bios_raw, dict):
        for key, value in bios_raw.items():
            name = str(key).strip()
            if name:
                stored_bios[name] = str(value or "").strip()
    bios = {direction: stored_bios.get(direction, "") for direction in cleaned_directions}
    profile["bios"] = bios
    if not str(profile.get("summary") or "").strip():
        profile["summary"] = next((text for text in bios.values() if text), "")

    cv_language = str(raw.get("cv_language") or "both").strip().lower()
    if cv_language not in {"german", "english", "both"}:
        cv_language = "both"
    profile["cv_language"] = cv_language

    profile["total_experience_months"] = sum(
        int(entry.get("total_months") or 0) for entry in profile["experience"]
    )
    return profile


def validate_profile(profile: dict[str, Any]) -> list[str]:
    schema = load_cv_schema()
    validator = Draft202012Validator(schema)
    errors = []
    for error in sorted(validator.iter_errors(profile), key=lambda e: list(e.path)):
        path = ".".join(str(part) for part in error.path) or "(root)"
        errors.append(f"{path}: {error.message}")
    return errors


def profile_for_storage(profile: dict[str, Any]) -> dict[str, Any]:
    return deepcopy(normalize_profile_dict(profile))
