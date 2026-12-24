from __future__ import annotations

from typing import Any

from starlette.datastructures import FormData

from app.cv_schema import (
    EDUCATION_DEGREES,
    LANGUAGE_LABELS,
    LANGUAGE_LEVELS,
    LOCATION_TYPES,
    MONTH_LABELS,
    MONTHS,
    normalize_language_level,
    normalize_profile_dict,
)

PROFILE_BLOCKS = (
    "contact",
    "summary",
    "directions",
    "skills",
    "experience",
    "education",
    "languages",
    "industries",
)

BLOCK_TITLES = {
    "contact": "Main info",
    "summary": "About",
    "directions": "Search directions",
    "skills": "Skills",
    "experience": "Experience",
    "education": "Education",
    "languages": "Languages",
    "industries": "Industries",
}


def _text(form: FormData, key: str) -> str:
    value = form.get(key)
    return str(value).strip() if value is not None else ""


def _list(form: FormData, key: str) -> list[str]:
    return [str(item) for item in form.getlist(key)]


def _optional_int(value: Any) -> int | None:
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "on", "yes"}


def parse_block_form(block: str, form: FormData) -> dict[str, Any]:
    if block == "contact":
        location_type = _text(form, "location_type") or "any"
        if location_type not in LOCATION_TYPES:
            location_type = "any"
        return {
            "name": _text(form, "name"),
            "email": _text(form, "email"),
            "phone": _text(form, "phone"),
            "location": {
                "country": _text(form, "country"),
                "city": _text(form, "city"),
                "location_type": location_type,
            },
        }
    if block == "summary":
        keys = [str(item).strip() for item in form.getlist("bio_key")]
        values = [str(item).strip() for item in form.getlist("bio_text")]
        bios: dict[str, str] = {}
        for index, key in enumerate(keys):
            if not key:
                continue
            bios[key] = values[index] if index < len(values) else ""
        summary = next((text for text in bios.values() if text), "")
        cv_language = _text(form, "cv_language") or "both"
        if cv_language not in {"german", "english", "both"}:
            cv_language = "both"
        return {"summary": summary, "bios": bios, "cv_language": cv_language}
    if block == "directions":
        return {
            "search_directions": [
                item.strip() for item in form.getlist("direction") if str(item).strip()
            ]
        }
    if block == "skills":
        return {"skills": [item.strip() for item in form.getlist("skill") if str(item).strip()]}
    if block == "industries":
        return {
            "industries": [item.strip() for item in form.getlist("industry") if str(item).strip()]
        }
    if block == "experience":
        companies = _list(form, "company")
        positions = _list(form, "position")
        descriptions = _list(form, "description")
        start_months = _list(form, "exp_start_month")
        start_years = _list(form, "exp_start_year")
        end_months = _list(form, "exp_end_month")
        end_years = _list(form, "exp_end_year")
        currents = _list(form, "exp_current")
        rows = []
        count = max(
            len(companies),
            len(positions),
            len(descriptions),
            len(start_months),
            len(start_years),
        )
        for index in range(count):
            company = companies[index].strip() if index < len(companies) else ""
            position = positions[index].strip() if index < len(positions) else ""
            description = descriptions[index].strip() if index < len(descriptions) else ""
            start_month = _optional_int(start_months[index] if index < len(start_months) else None)
            start_year = _optional_int(start_years[index] if index < len(start_years) else None)
            current = _truthy(currents[index] if index < len(currents) else "")
            end_month = None if current else _optional_int(end_months[index] if index < len(end_months) else None)
            end_year = None if current else _optional_int(end_years[index] if index < len(end_years) else None)
            if not any((company, position, description, start_month, start_year, end_year, current)):
                continue
            rows.append(
                {
                    "company": company,
                    "position": position,
                    "description": description,
                    "start_month": start_month,
                    "start_year": start_year,
                    "end_month": end_month,
                    "end_year": end_year,
                    "current": current,
                }
            )
        return {"experience": rows}
    if block == "education":
        degrees = _list(form, "degree")
        titles = _list(form, "edu_title")
        institutions = _list(form, "institution")
        start_months = _list(form, "edu_start_month")
        start_years = _list(form, "edu_start_year")
        end_months = _list(form, "edu_end_month")
        end_years = _list(form, "edu_end_year")
        currents = _list(form, "edu_current")
        rows = []
        count = max(len(degrees), len(titles), len(institutions), len(start_years))
        for index in range(count):
            degree = degrees[index].strip() if index < len(degrees) else "course"
            if degree not in EDUCATION_DEGREES:
                degree = "course"
            title = titles[index].strip() if index < len(titles) else ""
            institution = institutions[index].strip() if index < len(institutions) else ""
            start_month = _optional_int(start_months[index] if index < len(start_months) else None)
            start_year = _optional_int(start_years[index] if index < len(start_years) else None)
            current = _truthy(currents[index] if index < len(currents) else "")
            end_month = None if current else _optional_int(end_months[index] if index < len(end_months) else None)
            end_year = None if current else _optional_int(end_years[index] if index < len(end_years) else None)
            if not any((title, institution, start_month, start_year, end_year, current)):
                continue
            rows.append(
                {
                    "degree": degree,
                    "title": title,
                    "institution": institution,
                    "start_month": start_month,
                    "start_year": start_year,
                    "end_month": end_month,
                    "end_year": end_year,
                    "current": current,
                }
            )
        return {"education": rows}
    if block == "languages":
        names = form.getlist("language_name")
        levels = form.getlist("language_level")
        languages: dict[str, str] = {}
        for index, raw_name in enumerate(names):
            name = str(raw_name).strip()
            if not name:
                continue
            level = levels[index] if index < len(levels) else "b2"
            languages[name] = normalize_language_level(level)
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
        "months": MONTHS,
        "month_labels": MONTH_LABELS,
    }
