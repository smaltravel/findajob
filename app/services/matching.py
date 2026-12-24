from __future__ import annotations

import json
import re
import time
from typing import Any

from app.config import settings
from app.cv_schema import normalize_profile_dict
from app.models import Job
from app.services.llm import LlmError, complete_json

WEIGHTS = {
    "direction_title": 30.0,
    "skills": 30.0,
    "experience": 15.0,
    "location": 10.0,
    "language": 10.0,
    "industry": 5.0,
}

COUNTRY_ALIASES = {
    "de": "germany",
    "deutschland": "germany",
    "germany": "germany",
    "at": "austria",
    "österreich": "austria",
    "austria": "austria",
    "ch": "switzerland",
    "schweiz": "switzerland",
    "switzerland": "switzerland",
}

LANGUAGE_ALIASES = {
    "german": "german",
    "deutsch": "german",
    "englisch": "english",
    "english": "english",
}

LEVEL_RANK = {"junior": 1, "mid": 2, "senior": 3, "lead": 4}
TOKEN_RE = re.compile(r"[a-z0-9äöüß+#.]+", re.IGNORECASE)
YEARS_RE = re.compile(r"(\d+)\+?\s*(?:years|jahre)", re.IGNORECASE)


def _as_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _tokens(text: str) -> set[str]:
    return {token.lower() for token in TOKEN_RE.findall(text or "") if len(token) > 1}


def _norm_country(value: str) -> str:
    text = (value or "").strip().lower()
    return COUNTRY_ALIASES.get(text, text)


def _norm_language(value: str) -> str:
    text = (value or "").strip().lower()
    return LANGUAGE_ALIASES.get(text, text)


def vacancy_fields(job: Job | dict[str, Any]) -> dict[str, Any]:
    if isinstance(job, Job):
        return {
            "title": job.title or "",
            "employer": job.employer or "",
            "location": job.location or "",
            "description": job.description or "",
            "country": job.country or "",
            "work_mode": job.work_mode or "",
            "languages": _as_list(job.languages),
            "experience_level": job.experience_level or "",
            "industry": job.industry or "",
            "skills": _as_list(job.skills),
            "direction": "",
        }
    return {
        "title": str(job.get("title") or ""),
        "employer": str(job.get("employer") or ""),
        "location": str(job.get("location") or ""),
        "description": str(job.get("description") or ""),
        "country": str(job.get("country") or ""),
        "work_mode": str(job.get("work_mode") or ""),
        "languages": _as_list(job.get("languages")),
        "experience_level": str(job.get("experience_level") or ""),
        "industry": str(job.get("industry") or ""),
        "skills": _as_list(job.get("skills")),
        "direction": str(job.get("direction") or ""),
    }


def _haystack(vacancy: dict[str, Any]) -> str:
    return " ".join(
        part
        for part in (
            vacancy.get("title") or "",
            vacancy.get("description") or "",
            " ".join(vacancy.get("skills") or []),
            vacancy.get("industry") or "",
        )
        if part
    )


def _profile_level(months: int) -> str:
    if months < 24:
        return "junior"
    if months < 60:
        return "mid"
    if months < 120:
        return "senior"
    return "lead"


def _vacancy_level(vacancy: dict[str, Any]) -> str:
    explicit = (vacancy.get("experience_level") or "").strip().lower()
    if explicit in LEVEL_RANK:
        return explicit
    text = _haystack(vacancy).lower()
    if re.search(r"\b(junior|trainee|entry[- ]level)\b", text):
        return "junior"
    if re.search(r"\b(lead|principal|head of)\b", text):
        return "lead"
    if re.search(r"\b(senior|sr\.)\b", text):
        return "senior"
    years = YEARS_RE.search(text)
    if years:
        count = int(years.group(1))
        if count <= 2:
            return "junior"
        if count <= 5:
            return "mid"
        return "senior"
    return ""


def _required_languages(vacancy: dict[str, Any]) -> list[str]:
    listed = [_norm_language(item) for item in vacancy.get("languages") or [] if item]
    if listed:
        return listed
    text = _haystack(vacancy).lower()
    found: list[str] = []
    if re.search(r"\b(german|deutsch)\b.*\b(required|erforderlich|pflicht)\b", text) or re.search(
        r"\b(required|erforderlich|pflicht)\b.*\b(german|deutsch)\b", text
    ):
        found.append("german")
    if re.search(r"\benglish\b.*\b(required|erforderlich|pflicht)\b", text) or re.search(
        r"\b(required|erforderlich|pflicht)\b.*\benglish\b", text
    ):
        found.append("english")
    return found


def _vacancy_country(vacancy: dict[str, Any]) -> str:
    if vacancy.get("country"):
        return _norm_country(str(vacancy["country"]))
    location = (vacancy.get("location") or "").lower()
    for alias, country in COUNTRY_ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", location):
            return country
    return ""


def _vacancy_mode(vacancy: dict[str, Any]) -> str:
    explicit = (vacancy.get("work_mode") or "").strip().lower()
    if explicit in {"remote", "hybrid", "onsite"}:
        return explicit
    text = f"{vacancy.get('location') or ''} {vacancy.get('description') or ''}".lower()
    if "remote" in text:
        return "remote"
    if "hybrid" in text:
        return "hybrid"
    if "vor ort" in text or "onsite" in text or "on-site" in text:
        return "onsite"
    return ""


def _direction_title_score(profile: dict[str, Any], vacancy: dict[str, Any]) -> float | None:
    direction = (vacancy.get("direction") or "").strip()
    title = (vacancy.get("title") or "").strip()
    if not direction and not title:
        return None
    directions = [direction] if direction else list(profile.get("search_directions") or [])
    if not directions and not title:
        return None
    title_tokens = _tokens(title)
    desc_tokens = _tokens(vacancy.get("description") or "")
    best = 0.0
    for item in directions or [""]:
        needed = _tokens(item) or title_tokens
        if not needed:
            continue
        title_hits = len(needed & title_tokens) / len(needed)
        desc_hits = len(needed & desc_tokens) / len(needed)
        best = max(best, 100.0 * title_hits + 40.0 * desc_hits * (1.0 - title_hits))
    if not directions:
        profile_titles = _tokens(
            " ".join(str(item.get("position") or "") for item in profile.get("experience") or [])
        )
        if title_tokens and profile_titles:
            best = 100.0 * len(title_tokens & profile_titles) / len(title_tokens)
    return max(0.0, min(100.0, best))


def _skills_score(profile: dict[str, Any], vacancy: dict[str, Any]) -> float | None:
    skills = [skill for skill in profile.get("skills") or [] if skill]
    vacancy_skills = vacancy.get("skills") or []
    description = vacancy.get("description") or ""
    if not vacancy_skills and not description:
        return None
    if not skills:
        return 40.0
    haystack = f"{' '.join(vacancy_skills)} {description} {vacancy.get('title') or ''}".lower()
    hits = [skill for skill in skills if skill.lower() in haystack]
    return 100.0 * len(hits) / len(skills)


def _experience_score(profile: dict[str, Any], vacancy: dict[str, Any]) -> float | None:
    needed = _vacancy_level(vacancy)
    if not needed:
        return None
    months = int(profile.get("total_experience_months") or 0)
    have = _profile_level(months)
    gap = LEVEL_RANK[have] - LEVEL_RANK[needed]
    if gap >= 0:
        return 100.0
    if gap == -1:
        return 55.0
    return 20.0


def _location_score(profile: dict[str, Any], vacancy: dict[str, Any]) -> float | None:
    location = vacancy.get("location") or ""
    country = _vacancy_country(vacancy)
    mode = _vacancy_mode(vacancy)
    if not location and not country and not mode:
        return None
    profile_loc = profile.get("location") or {}
    city = str(profile_loc.get("city") or "").strip()
    wanted_mode = str(profile_loc.get("location_type") or "any").strip().lower()
    score = 55.0
    if city and city.lower() in location.lower():
        score = 100.0
    elif country and _norm_country(str(profile_loc.get("country") or "")) == country:
        score = 75.0
    if mode and wanted_mode not in {"", "any"}:
        if mode == wanted_mode or (wanted_mode == "hybrid" and mode in {"hybrid", "remote", "onsite"}):
            score = max(score, 90.0 if mode == wanted_mode else score)
        elif wanted_mode == "remote" and mode != "remote":
            score = min(score, 40.0)
        elif wanted_mode == "onsite" and mode == "remote":
            score = min(score, 45.0)
    elif mode == "remote":
        score = max(score, 85.0)
    return score


def _language_score(profile: dict[str, Any], vacancy: dict[str, Any]) -> float | None:
    required = _required_languages(vacancy)
    if not required:
        return None
    have = {_norm_language(name) for name in (profile.get("languages") or {})}
    hits = [name for name in required if name in have]
    return 100.0 * len(hits) / len(required)


def _industry_score(profile: dict[str, Any], vacancy: dict[str, Any]) -> float | None:
    industry = (vacancy.get("industry") or "").strip()
    description = vacancy.get("description") or ""
    if not industry and not description:
        return None
    industries = [item for item in profile.get("industries") or [] if item]
    if not industries:
        return 50.0
    haystack = f"{industry} {description} {vacancy.get('title') or ''}".lower()
    hits = [item for item in industries if item.lower() in haystack]
    if not industry and not hits:
        return None
    return 100.0 * len(hits) / len(industries)


def _mismatch_reason(profile: dict[str, Any], vacancy: dict[str, Any]) -> str:
    profile_country = _norm_country(str((profile.get("location") or {}).get("country") or ""))
    vacancy_country = _vacancy_country(vacancy)
    mode = _vacancy_mode(vacancy)
    if profile_country and vacancy_country and profile_country != vacancy_country and mode != "remote":
        return f"wrong country ({vacancy_country})"
    required = _required_languages(vacancy)
    have = {_norm_language(name) for name in (profile.get("languages") or {})}
    missing = [name for name in required if name not in have]
    if missing:
        return "missing required language: " + ", ".join(missing)
    return ""


def match_band(score: float) -> str:
    if score > 90:
        return "complete"
    if score > 75:
        return "most suitable"
    if score > 50:
        return "average"
    if score > 0:
        return "low"
    return "mismatch"


PART_LABELS = {
    "direction_title": "Direction and title",
    "skills": "Skills",
    "experience": "Experience",
    "location": "Location and work mode",
    "language": "Language",
    "industry": "Industry",
}


def fit_hue(score: float) -> float:
    """Map 0% to red and 100% to green."""
    return round(max(0.0, min(100.0, float(score))) * 1.2, 1)


def local_match_details(profile_data: dict[str, Any], job: Job | dict[str, Any]) -> dict[str, Any]:
    """Return the algorithmic score plus the per-part breakdown used by Search."""
    profile = normalize_profile_dict(profile_data)
    vacancy = vacancy_fields(job)
    scored = {
        "direction_title": _direction_title_score(profile, vacancy),
        "skills": _skills_score(profile, vacancy),
        "experience": _experience_score(profile, vacancy),
        "location": _location_score(profile, vacancy),
        "language": _language_score(profile, vacancy),
        "industry": _industry_score(profile, vacancy),
    }
    parts = []
    for name, value in scored.items():
        omitted = value is None
        parts.append(
            {
                "key": name,
                "label": PART_LABELS[name],
                "weight": WEIGHTS[name],
                "score": None if omitted else round(max(0.0, min(100.0, float(value))), 1),
                "omitted": omitted,
            }
        )
    mismatch = _mismatch_reason(profile, vacancy)
    if mismatch:
        return {
            "score": 0.0,
            "notes": f"score 0: {mismatch}",
            "mismatch": mismatch,
            "parts": parts,
        }

    used = [part for part in parts if not part["omitted"]]
    if not used:
        return {
            "score": 0.0,
            "notes": "no comparable vacancy fields",
            "mismatch": "",
            "parts": parts,
        }
    weight_sum = sum(float(part["weight"]) for part in used)
    total = round(
        sum(float(part["weight"]) * float(part["score"]) for part in used) / weight_sum,
        1,
    )
    notes = "; ".join(f"{part['key']} {part['score']:.0f}" for part in used)
    omitted = [part["key"] for part in parts if part["omitted"]]
    if omitted:
        notes += f"; omitted {', '.join(omitted)}"
    notes += f"; {match_band(total)}"
    return {"score": total, "notes": notes, "mismatch": "", "parts": parts}


def local_match(profile_data: dict[str, Any], job: Job | dict[str, Any]) -> tuple[float, str]:
    """Score a vacancy using only this user's profile metrics and the agreed weights."""
    details = local_match_details(profile_data, job)
    return float(details["score"]), str(details["notes"])


def _clean_level(value: str) -> str:
    text = (value or "").strip().lower()
    if text in LEVEL_RANK:
        return text
    aliases = {
        "entry": "junior",
        "entry-level": "junior",
        "entry level": "junior",
        "berufseinsteiger": "junior",
        "professional": "mid",
        "experienced": "mid",
        "sr": "senior",
        "sr.": "senior",
        "principal": "lead",
        "head": "lead",
    }
    return aliases.get(text, "")


def _clean_mode(value: str) -> str:
    text = (value or "").strip().lower().replace("_", "-")
    aliases = {
        "remote": "remote",
        "homeoffice": "remote",
        "home-office": "remote",
        "home office": "remote",
        "hybrid": "hybrid",
        "teilweise homeoffice": "hybrid",
        "onsite": "onsite",
        "on-site": "onsite",
        "vor ort": "onsite",
        "office": "onsite",
    }
    return aliases.get(text, "")


def _vacancy_llm_json(vacancy: dict[str, Any], extracted: dict[str, Any]) -> dict[str, Any]:
    raw = vacancy.get("raw") if isinstance(vacancy.get("raw"), dict) else {}
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            return complete_json(
                system_prompt=(
                    "Normalize one Agentur für Arbeit vacancy for algorithmic matching and write a short summary. "
                    "Use only the provided extracted vacancy data. Do not invent requirements. "
                    "Return JSON with keys: title, employer, location, country, work_mode, "
                    "languages, skills, experience_level, industry, description, url, summary. "
                    "work_mode must be remote, hybrid, onsite, or empty. "
                    "experience_level must be junior, mid, senior, lead, or empty. "
                    "languages is a list of required languages only. "
                    "skills is a short list of required skills named in the vacancy. "
                    "summary is one or two sentences. Keep the vacancy URL unchanged."
                ),
                user_prompt=json.dumps(
                    {
                        "title": extracted.get("title"),
                        "employer": extracted.get("employer"),
                        "location": extracted.get("location"),
                        "country": extracted.get("country"),
                        "work_mode": extracted.get("work_mode"),
                        "industry": extracted.get("industry"),
                        "description": (extracted.get("description") or "")[:5000],
                        "url": extracted.get("url"),
                        "raw": raw,
                    },
                    ensure_ascii=False,
                ),
                temperature=0.1,
            )
        except LlmError as exc:
            last_error = exc
            if "429" not in str(exc) or attempt == 3:
                raise
            time.sleep(8 * (attempt + 1))
    raise last_error or LlmError("Vacancy normalize failed")


def normalize_vacancy_fields(vacancy: dict[str, Any]) -> tuple[dict[str, Any], str, str]:
    """Normalize extracted BA fields and summarize with the free env model only."""
    extracted = vacancy_fields(vacancy)
    extracted["url"] = str(vacancy.get("url") or "")
    extracted["external_id"] = str(vacancy.get("external_id") or "")
    extracted["published_at"] = str(vacancy.get("published_at") or "")
    extracted["source"] = str(vacancy.get("source") or "ba")
    snippet = vacancy_snippet(extracted.get("description") or "")
    if not settings.llm_enabled:
        return extracted, snippet, "snippet"
    try:
        parsed = _vacancy_llm_json(vacancy, extracted)
    except (LlmError, TypeError, ValueError):
        return extracted, snippet, "snippet"

    normalized = dict(extracted)
    for key in ("title", "employer", "location", "country", "industry", "description"):
        value = str(parsed.get(key) or "").strip()
        if value:
            normalized[key] = value
    mode = _clean_mode(str(parsed.get("work_mode") or ""))
    if mode:
        normalized["work_mode"] = mode
    level = _clean_level(str(parsed.get("experience_level") or ""))
    if level:
        normalized["experience_level"] = level
    languages = _as_list(parsed.get("languages"))
    if languages:
        normalized["languages"] = languages
    skills = _as_list(parsed.get("skills"))
    if skills:
        normalized["skills"] = skills[:12]
    url = str(parsed.get("url") or "").strip()
    if url.startswith("http"):
        normalized["url"] = url
    elif extracted.get("url"):
        normalized["url"] = extracted["url"]
    summary = str(parsed.get("summary") or "").strip()
    if summary:
        return normalized, summary, "model"
    return normalized, snippet, "snippet"


def vacancy_snippet(description: str, limit: int = 280) -> str:
    text = " ".join((description or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def summarize_vacancy(job: Job | dict[str, Any]) -> tuple[str, str]:
    """Write a short summary with the free env model, or fall back to the source snippet."""
    vacancy = vacancy_fields(job)
    snippet = vacancy_snippet(vacancy.get("description") or "")
    if not settings.llm_enabled:
        return snippet, "snippet"
    try:
        parsed = complete_json(
            system_prompt=(
                "Write a short vacancy summary for one job seeker. "
                "Use only the provided vacancy text. Do not invent requirements. "
                "Return JSON with key summary: one or two sentences."
            ),
            user_prompt=(
                f"Title: {vacancy.get('title')}\n"
                f"Employer: {vacancy.get('employer')}\n"
                f"Location: {vacancy.get('location')}\n"
                f"Description:\n{(vacancy.get('description') or '')[:4000]}"
            ),
            temperature=0.1,
        )
        summary = str(parsed.get("summary") or "").strip()
        if summary:
            return summary, "model"
    except (LlmError, TypeError, ValueError):
        pass
    return snippet, "snippet"
