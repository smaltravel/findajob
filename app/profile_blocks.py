from __future__ import annotations

from typing import Any

from starlette.datastructures import FormData

from app.cv_schema import (
    EDUCATION_DEGREES,
    LANGUAGE_LEVELS,
    LOCATION_TYPES,
    nearest_language_level,
    normalize_profile_dict,
)

PROFILE_BLOCKS = (
    "contact",
    "summary",
    "skills",
    "experience",
    "education",
    "languages",
    "location",
    "industries",
)

BLOCK_TITLES = {
    "contact": "Contact and basics",
    "summary": "Summary",
    "skills": "Skills",
    "experience": "Experience",
    "education": "Education",
    "languages": "Languages",
    "location": "Location and preferences",
    "industries": "Industries",
}

LANGUAGE_LABELS = {
    15: "15 · beginner",
    30: "30 · elementary",
    45: "45 · intermediate",
    60: "60 · upper intermediate",
    75: "75 · advanced",
    90: "90 · fluent",
    100: "100 · native",
}


def _text(form: FormData, key: str) -> str:
    value = form.get(key)
    return str(value).strip() if value is not None else ""


def _int(form: FormData, key: str, default: int = 0) -> int:
    try:
        return int(str(form.get(key) or default))
    except (TypeError, ValueError):
        return default


def parse_block_form(block: str, form: FormData) -> dict[str, Any]:
    if block == "contact":
        return {
            "name": _text(form, "name"),
            "email": _text(form, "email"),
            "phone": _text(form, "phone"),
            "total_experience_months": max(_int(form, "total_experience_months"), 0),
        }
    if block == "summary":
        return {"summary": _text(form, "summary")}
    if block == "skills":
        return {"skills": [item.strip() for item in form.getlist("skill") if str(item).strip()]}
    if block == "industries":
        return {
            "industries": [item.strip() for item in form.getlist("industry") if str(item).strip()]
        }
    if block == "location":
        location_type = _text(form, "location_type") or "any"
        if location_type not in LOCATION_TYPES:
            location_type = "any"
        return {
            "location": {
                "country": _text(form, "country"),
                "city": _text(form, "city"),
                "location_type": location_type,
            }
        }
    if block == "experience":
        companies = form.getlist("company")
        positions = form.getlist("position")
        months = form.getlist("exp_months")
        descriptions = form.getlist("description")
        rows = []
        for index in range(max(len(companies), len(positions), len(months), len(descriptions))):
            company = str(companies[index]).strip() if index < len(companies) else ""
            position = str(positions[index]).strip() if index < len(positions) else ""
            description = str(descriptions[index]).strip() if index < len(descriptions) else ""
            try:
                total_months = int(str(months[index])) if index < len(months) and str(months[index]).strip() else 0
            except (TypeError, ValueError):
                total_months = 0
            if not any((company, position, description, total_months)):
                continue
            rows.append(
                {
                    "company": company,
                    "position": position,
                    "total_months": max(total_months, 0),
                    "description": description,
                }
            )
        return {"experience": rows}
    if block == "education":
        degrees = form.getlist("degree")
        titles = form.getlist("edu_title")
        institutions = form.getlist("institution")
        months = form.getlist("edu_months")
        rows = []
        count = max(len(degrees), len(titles), len(institutions), len(months))
        for index in range(count):
            degree = str(degrees[index]).strip() if index < len(degrees) else "course"
            if degree not in EDUCATION_DEGREES:
                degree = "course"
            title = str(titles[index]).strip() if index < len(titles) else ""
            institution = str(institutions[index]).strip() if index < len(institutions) else ""
            try:
                total_months = int(str(months[index])) if index < len(months) and str(months[index]).strip() else 0
            except (TypeError, ValueError):
                total_months = 0
            if not any((title, institution, total_months)):
                continue
            rows.append(
                {
                    "degree": degree,
                    "title": title,
                    "institution": institution,
                    "total_months": max(total_months, 0),
                }
            )
        return {"education": rows}
    if block == "languages":
        names = form.getlist("language_name")
        levels = form.getlist("language_level")
        languages: dict[str, int] = {}
        for index, raw_name in enumerate(names):
            name = str(raw_name).strip()
            if not name:
                continue
            level = levels[index] if index < len(levels) else 60
            languages[name] = nearest_language_level(level)
        return {"languages": languages}
    raise ValueError(f"Unknown profile block: {block}")


def merge_block(profile: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = normalize_profile_dict(profile)
    merged.update(patch)
    return normalize_profile_dict(merged)


def block_context() -> dict[str, Any]:
    return {
        "profile_blocks": PROFILE_BLOCKS,
        "block_titles": BLOCK_TITLES,
        "education_degrees": EDUCATION_DEGREES,
        "location_types": LOCATION_TYPES,
        "language_levels": LANGUAGE_LEVELS,
        "language_labels": LANGUAGE_LABELS,
    }
