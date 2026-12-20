from __future__ import annotations

from typing import Any

from app.cv_schema import load_cv_schema, normalize_profile_dict
from app.services.llm import LlmError, complete_json

SYSTEM_PROMPT = """You normalize CVs into a structured JSON profile.
Use only facts present in the CV text. Do not invent employers, dates, or skills.
Language proficiency must be one of native, a1, a2, b1, b2, c1, c2.
Education degree must be one of bachelor, master, phd, diploma, college, high_school, course.
location.location_type must be remote, onsite, hybrid, or any.
Experience and education dates use start_month, start_year, end_month, end_year.
If a role or study is ongoing, set current to true and leave end_month and end_year null.
Do not invent total_experience_months; it is computed from experience dates.
Write each experience.description as Markdown achievement bullets.
Use "- " lines. Bold tools and role-fit keywords with **double asterisks**.
Focus on action, scope, tools, and outcomes. Include a metric only when the CV text already contains that number.
"""


def normalize_cv_text(raw_text: str) -> dict[str, Any]:
    schema = load_cv_schema()
    parsed = complete_json(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=f"Normalize this CV text into the profile JSON:\n\n{raw_text[:20000]}",
        schema_hint=schema,
    )
    return normalize_profile_dict(parsed)


def try_normalize_cv_text(raw_text: str) -> tuple[dict[str, Any] | None, str]:
    try:
        return normalize_cv_text(raw_text), ""
    except LlmError as exc:
        return None, str(exc)
