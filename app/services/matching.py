from __future__ import annotations

from typing import Any

from app.cv_schema import normalize_profile_dict
from app.models import Job
from app.services.openrouter import OpenRouterError, complete_json
from app.config import settings


def local_match(profile_data: dict[str, Any], job: Job | dict[str, Any]) -> tuple[float, str]:
    """Score a vacancy using only this user's profile metrics."""
    profile = normalize_profile_dict(profile_data)
    if isinstance(job, Job):
        title = job.title
        location = job.location
        description = job.description
    else:
        title = str(job.get("title") or "")
        location = str(job.get("location") or "")
        description = str(job.get("description") or "")

    haystack = f"{title} {description}".lower()
    skills = [skill for skill in profile.get("skills") or [] if skill]
    skill_hits = [skill for skill in skills if skill.lower() in haystack]
    skill_score = 100.0 * len(skill_hits) / max(len(skills), 1) if skills else 40.0

    city = (profile.get("location") or {}).get("city") or ""
    location_type = (profile.get("location") or {}).get("location_type") or "any"
    location_score = 50.0
    if location_type == "any":
        location_score = 70.0
    if city and city.lower() in location.lower():
        location_score = 100.0
    if "remote" in location.lower() and location_type in {"remote", "hybrid", "any"}:
        location_score = max(location_score, 90.0)

    months = int(profile.get("total_experience_months") or 0)
    experience_score = min(100.0, months / 60 * 100) if months else 30.0

    industries = [item for item in profile.get("industries") or [] if item]
    industry_hits = [item for item in industries if item.lower() in haystack]
    industry_score = 100.0 * len(industry_hits) / max(len(industries), 1) if industries else 50.0

    total = round(
        0.45 * skill_score
        + 0.20 * location_score
        + 0.20 * experience_score
        + 0.15 * industry_score,
        1,
    )
    notes = (
        f"skills {skill_score:.0f} ({', '.join(skill_hits) or 'none'}); "
        f"location {location_score:.0f}; experience {experience_score:.0f}; "
        f"industries {industry_score:.0f}"
    )
    return total, notes


def maybe_llm_match(profile_data: dict[str, Any], job: Job) -> tuple[float, str] | None:
    if not settings.llm_enabled:
        return None
    local_score, local_notes = local_match(profile_data, job)
    try:
        parsed = complete_json(
            system_prompt=(
                "Score how well this single candidate matches one job. "
                "Use only the provided profile metrics. Return JSON with "
                "keys score (0-100 number) and notes (short string)."
            ),
            user_prompt=(
                f"Profile:\n{profile_data}\n\n"
                f"Job title: {job.title}\nEmployer: {job.employer}\n"
                f"Location: {job.location}\nDescription:\n{job.description[:4000]}\n"
                f"Local heuristic score: {local_score} ({local_notes})"
            ),
        )
        score = float(parsed.get("score", local_score))
        notes = str(parsed.get("notes") or local_notes)
        return max(0.0, min(100.0, score)), notes
    except (OpenRouterError, TypeError, ValueError):
        return local_score, local_notes
