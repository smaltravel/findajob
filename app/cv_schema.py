from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator

from app.config import settings

LANGUAGE_LEVELS = (15, 30, 45, 60, 75, 90, 100)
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
    }


def nearest_language_level(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 60
    return min(LANGUAGE_LEVELS, key=lambda level: abs(level - number))


def normalize_profile_dict(raw: dict[str, Any] | None) -> dict[str, Any]:
    profile = empty_profile()
    if not raw:
        return profile

    for key in ("name", "email", "phone", "summary"):
        if raw.get(key) is not None:
            profile[key] = str(raw.get(key) or "")

    try:
        profile["total_experience_months"] = int(raw.get("total_experience_months") or 0)
    except (TypeError, ValueError):
        profile["total_experience_months"] = 0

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
        try:
            months = int(item.get("total_months") or 0)
        except (TypeError, ValueError):
            months = 0
        education.append(
            {
                "degree": degree,
                "title": str(item.get("title") or ""),
                "institution": str(item.get("institution") or ""),
                "total_months": months,
            }
        )
    profile["education"] = education

    experience = []
    for item in raw.get("experience") or []:
        if not isinstance(item, dict):
            continue
        try:
            months = int(item.get("total_months") or 0)
        except (TypeError, ValueError):
            months = 0
        experience.append(
            {
                "company": str(item.get("company") or ""),
                "position": str(item.get("position") or ""),
                "total_months": months,
                "description": str(item.get("description") or ""),
            }
        )
    profile["experience"] = experience

    languages = raw.get("languages") or {}
    if isinstance(languages, list):
        parsed = {}
        for item in languages:
            if isinstance(item, dict) and item.get("name"):
                parsed[str(item["name"])] = nearest_language_level(item.get("level"))
            elif isinstance(item, str) and item.strip():
                parsed[item.strip()] = 60
        languages = parsed
    if isinstance(languages, dict):
        profile["languages"] = {
            str(name): nearest_language_level(level)
            for name, level in languages.items()
            if str(name).strip()
        }

    if not profile["total_experience_months"]:
        profile["total_experience_months"] = sum(
            entry["total_months"] for entry in profile["experience"]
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
    stored = normalize_profile_dict(profile)
    # Keep optional contact fields even though schema required keys stay original.
    return deepcopy(stored)
