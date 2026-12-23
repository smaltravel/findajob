from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified
from starlette.datastructures import FormData

from app.config import settings
from app.cv_schema import normalize_profile_dict
from app.markdown_cv import ensure_experience_markdown, experience_markdown_from_suggestion
from app.models import CoachSession
from app.services.coach_models import get_saved_coach_model
from app.services.llm import LlmError, complete_json as llm_complete_json
from app.services.profile import get_or_create_profile, save_profile_data

QUESTION_TOTAL = 4


def complete_json(**kwargs):
    return llm_complete_json(**kwargs, model=get_saved_coach_model())


ALLOWED_ACTIONS = {
    "update_experience",
    "add_experience",
    "update_education",
    "add_education",
    "add_skills",
    "update_summary",
    "set_bio",
    "update_location",
}
SLUG_RE = re.compile(r"[^a-z0-9]+")
BULLET_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
ID_INDEX_RE = re.compile(
    r"(?:^|[_-])(?:exp|experience|edu|education)[_-]?(\d+)(?:$|[_-])",
    re.IGNORECASE,
)


def _slug(text: str, fallback: str) -> str:
    slug = SLUG_RE.sub("-", text.lower()).strip("-")
    return slug or fallback


def _unique_texts(values: list[Any]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for value in values:
        text = str(value or "").strip()
        key = text.lower()
        if text and key not in seen:
            cleaned.append(text)
            seen.add(key)
    return cleaned


def _split_csv(value: str) -> list[str]:
    return _unique_texts([part.strip() for part in (value or "").split(",")])


def get_or_create_session(db: Session) -> CoachSession:
    session = db.query(CoachSession).order_by(CoachSession.id.asc()).first()
    if session:
        return session
    session = CoachSession(
        status="idle",
        step=0,
        answers={},
        already_correct=[],
        suggestions=[],
        engine="",
        note="",
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def reset_session(db: Session) -> CoachSession:
    session = get_or_create_session(db)
    session.status = "idle"
    session.step = 0
    session.answers = {}
    session.already_correct = []
    session.suggestions = []
    session.engine = ""
    session.note = ""
    flag_modified(session, "answers")
    flag_modified(session, "already_correct")
    flag_modified(session, "suggestions")
    db.commit()
    db.refresh(session)
    return session


def _profile_bundle(db: Session) -> tuple[dict[str, Any], str]:
    profile_row = get_or_create_profile(db)
    return normalize_profile_dict(profile_row.data), profile_row.raw_text or ""


def _llm_or_local(
    llm_fn, local_fn
) -> tuple[Any, str, str]:
    if settings.llm_enabled:
        try:
            return llm_fn(), settings.resolved_llm_provider, ""
        except LlmError as exc:
            return local_fn(), "local", f"{settings.llm_provider_label} coach failed: {exc}. Used the local fallback."
    return local_fn(), "local", "No LLM API key is set, so the local coach was used."


def _local_directions(profile: dict[str, Any], raw_text: str) -> list[dict[str, str]]:
    titles = _unique_texts(
        [item.get("position") for item in profile.get("experience") or []]
    )
    skills = [skill.lower() for skill in profile.get("skills") or []]
    haystack = " ".join(
        titles
        + list(profile.get("skills") or [])
        + [profile.get("summary") or "", raw_text[:2000]]
    ).lower()
    guesses: list[str] = []
    for title in titles:
        guesses.append(title)
    if any(token in haystack for token in ("data", "sql", "analytics", "dashboard")):
        guesses.extend(["Data analyst", "Business intelligence analyst"])
    if any(token in haystack for token in ("python", "fastapi", "backend", "api")):
        guesses.extend(["Backend developer", "Python developer"])
    if any(token in haystack for token in ("product", "stakeholder", "roadmap")):
        guesses.append("Product analyst")
    if "javascript" in skills or "html" in skills:
        guesses.append("Full-stack developer")
    if not guesses:
        guesses = ["Generalist analyst", "Operations specialist", "Junior developer"]
    labels = _unique_texts(guesses)[:5]
    while len(labels) < 3:
        labels.append(f"Adjacent role {len(labels) + 1}")
        labels = _unique_texts(labels)
    return [
        {
            "id": _slug(label, f"direction-{index}"),
            "label": label,
            "reason": "Derived from the current profile titles, skills, and industries.",
        }
        for index, label in enumerate(labels[:5], start=1)
    ]


def _llm_directions(profile: dict[str, Any], raw_text: str) -> list[dict[str, str]]:
    parsed = complete_json(
        system_prompt=(
            "You are a CV coach. Analyze the candidate profile JSON first, then extracted CV text if present. "
            "Propose 3 to 5 realistic job-search directions this person could move toward. "
            "Use only evidence from the profile or CV. Do not invent employers or credentials. "
            "Return JSON with key directions: an array of objects with id, label, and reason."
        ),
        user_prompt=(
            f"Profile JSON:\n{json.dumps(profile, ensure_ascii=False)}\n\n"
            f"Extracted CV text:\n{(raw_text or '')[:12000] or '(none)'}"
        ),
        temperature=0.2,
    )
    cleaned: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, item in enumerate(parsed.get("directions") or parsed.get("items") or [], start=1):
        if isinstance(item, str):
            label = item.strip()
            reason = ""
            raw_id = ""
        elif isinstance(item, dict):
            label = str(item.get("label") or item.get("direction") or "").strip()
            reason = str(item.get("reason") or "").strip()
            raw_id = str(item.get("id") or "").strip()
        else:
            continue
        if not label or label.lower() in seen:
            continue
        seen.add(label.lower())
        cleaned.append(
            {
                "id": _slug(raw_id or label, f"direction-{index}"),
                "label": label,
                "reason": reason,
            }
        )
        if len(cleaned) >= 5:
            break
    if len(cleaned) < 3:
        raise LlmError("Coach returned fewer than 3 search directions.")
    return cleaned


def _local_problems(
    profile: dict[str, Any], raw_text: str, directions: list[str]
) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []
    descriptions = [str(item.get("description") or "") for item in profile.get("experience") or []]
    if any(len(text) < 80 for text in descriptions) or not descriptions:
        problems.append(
            {
                "id": "thin-achievements",
                "label": "Experience bullets are too thin for ATS matching",
                "detail": "Several roles lack concrete achievements, tools, and outcomes.",
            }
        )
    if not re.search(r"\d", " ".join(descriptions) + (profile.get("summary") or "")):
        problems.append(
            {
                "id": "no-metrics",
                "label": "Few measurable results",
                "detail": "ATS and recruiters look for scope, volume, or outcome numbers already present in the CV.",
            }
        )
    if directions:
        problems.append(
            {
                "id": "direction-keywords",
                "label": "Keywords are not prepared for multiple CV versions",
                "detail": (
                    "The profile should keep a wide achievement set so a later CV can be composed "
                    f"for each direction: {', '.join(directions)}."
                ),
            }
        )
    if raw_text and profile.get("skills") and len(profile.get("skills") or []) < 6:
        problems.append(
            {
                "id": "missing-skills",
                "label": "Skills list may miss ATS keywords from the CV",
                "detail": "The extracted CV text may contain tools that are not yet listed on the profile.",
            }
        )
    return problems[:3] or [
        {
            "id": "generic-wording",
            "label": "Wording is too generic for automated screening",
            "detail": "Rewrite achievements with role keywords and clear outcomes.",
        }
    ]


def _llm_problems(
    profile: dict[str, Any], raw_text: str, directions: list[str]
) -> list[dict[str, str]]:
    parsed = complete_json(
        system_prompt=(
            "You are a CV coach. Analyze the profile JSON first, then extracted CV text if present. "
            "Guess 1 to 3 likely CV problems. The stored profile will later produce multiple CV versions, "
            "one per search direction, so problems should consider that a wide master profile is needed. "
            "Do not invent facts. Return JSON with key problems: an array of objects with id, label, and detail."
        ),
        user_prompt=(
            f"Search directions:\n{json.dumps(directions, ensure_ascii=False)}\n\n"
            f"Profile JSON:\n{json.dumps(profile, ensure_ascii=False)}\n\n"
            f"Extracted CV text:\n{(raw_text or '')[:12000] or '(none)'}"
        ),
        temperature=0.2,
    )
    cleaned: list[dict[str, str]] = []
    for index, item in enumerate(parsed.get("problems") or parsed.get("items") or [], start=1):
        if isinstance(item, str):
            label = item.strip()
            detail = ""
            raw_id = ""
        elif isinstance(item, dict):
            label = str(item.get("label") or item.get("problem") or "").strip()
            detail = str(item.get("detail") or "").strip()
            raw_id = str(item.get("id") or "").strip()
        else:
            continue
        if not label:
            continue
        cleaned.append(
            {
                "id": _slug(raw_id or label, f"problem-{index}"),
                "label": label,
                "detail": detail,
            }
        )
        if len(cleaned) >= 3:
            break
    if not cleaned:
        raise LlmError("Coach returned no CV problem guesses.")
    return cleaned


def _sanitize_suggestions(raw: Any) -> list[dict[str, Any]]:
    cleaned = []
    if not isinstance(raw, list):
        return cleaned
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "")
        if action not in ALLOWED_ACTIONS:
            continue
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
        detail = str(item.get("detail") or "")
        if action in {"update_experience", "add_experience"}:
            markdown = experience_markdown_from_suggestion(
                {"payload": payload, "detail": detail}
            )
            if action == "update_experience":
                fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
                fields = dict(fields)
                fields["description"] = markdown
                payload = {**payload, "fields": fields}
            elif isinstance(payload.get("entry"), dict):
                entry = dict(payload["entry"])
                entry["description"] = markdown
                payload = {**payload, "entry": entry}
            detail = markdown or detail
        cleaned.append(
            _normalize_suggestion(
                {
                    "id": str(item.get("id") or f"sug-{index}"),
                    "topic": str(item.get("topic") or "experience"),
                    "title": str(item.get("title") or "Suggestion"),
                    "detail": detail,
                    "applied": bool(item.get("applied")),
                    "action": action,
                    "payload": payload,
                }
            )
        )
    return cleaned


def _coerce_index(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _index_from_id(suggestion_id: str) -> int | None:
    match = ID_INDEX_RE.search(str(suggestion_id or ""))
    if not match:
        return None
    return int(match.group(1))


def _normalize_suggestion(
    suggestion: dict[str, Any],
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    item = dict(suggestion)
    action = str(item.get("action") or "")
    payload = dict(item.get("payload") or {}) if isinstance(item.get("payload"), dict) else {}
    detail = str(item.get("detail") or "").strip()
    fields = dict(payload.get("fields") or {}) if isinstance(payload.get("fields"), dict) else {}

    if action in {"update_experience", "update_education"}:
        index = _coerce_index(payload.get("index"))
        if index is None:
            index = _coerce_index(fields.get("index"))
        if index is None:
            index = _index_from_id(str(item.get("id") or ""))
        if index is not None:
            payload["index"] = index
        if action == "update_experience":
            description = str(fields.get("description") or payload.get("description") or detail)
            if description:
                fields["description"] = ensure_experience_markdown(description)
                payload["fields"] = fields
                item["detail"] = fields["description"]
        elif fields:
            payload["fields"] = fields

    if action == "update_summary" and not str(payload.get("summary") or "").strip() and detail:
        payload["summary"] = detail
        item["detail"] = detail

    if action == "set_bio":
        if not str(payload.get("text") or "").strip() and detail:
            payload["text"] = detail
        if not str(payload.get("key") or "").strip():
            payload["key"] = "default"
        item["detail"] = str(payload.get("text") or detail)

    if action == "add_skills" and not payload.get("skills") and detail:
        guessed = [part.strip(" .") for part in re.split(r"[,:]", detail) if part.strip(" .")]
        if guessed:
            payload["skills"] = guessed[-8:]

    item["payload"] = payload
    if profile is not None:
        before, after, render = _before_after(profile, item)
        item["before"] = before
        item["after"] = after
        item["render"] = render
        if item.get("applied") and not _proposal_reflected(profile, item):
            item["applied"] = False
    return item


def _before_after(profile: dict[str, Any], suggestion: dict[str, Any]) -> tuple[str, str, str]:
    action = str(suggestion.get("action") or "")
    payload = suggestion.get("payload") or {}
    fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    if action == "update_experience":
        index = _coerce_index(payload.get("index"))
        experience = profile.get("experience") or []
        before = ""
        if index is not None and 0 <= index < len(experience):
            before = str(experience[index].get("description") or "")
        after = str(fields.get("description") or suggestion.get("detail") or "")
        return before or "No description yet.", after, "markdown"
    if action == "add_experience":
        entry = payload.get("entry") if isinstance(payload.get("entry"), dict) else {}
        after = str(entry.get("description") or suggestion.get("detail") or "")
        return "No role yet.", after, "markdown"
    if action == "update_summary":
        before = str(profile.get("summary") or (profile.get("bios") or {}).get("default") or "")
        after = str(payload.get("summary") or suggestion.get("detail") or "")
        return before or "No summary yet.", after, "text"
    if action == "set_bio":
        key = str(payload.get("key") or "default")
        bios = profile.get("bios") or {}
        before = str(bios.get(key) or (profile.get("summary") if key == "default" else "") or "")
        after = str(payload.get("text") or suggestion.get("detail") or "")
        return before or "No bio yet.", after, "text"
    if action == "add_skills":
        current = [str(skill) for skill in (profile.get("skills") or [])]
        added = [str(skill).strip() for skill in (payload.get("skills") or []) if str(skill).strip()]
        after_skills = current[:]
        existing = {skill.lower() for skill in after_skills}
        for skill in added:
            if skill.lower() not in existing:
                after_skills.append(skill)
                existing.add(skill.lower())
        return ", ".join(current) or "No skills yet.", ", ".join(after_skills), "text"
    if action == "update_education":
        index = _coerce_index(payload.get("index"))
        education = profile.get("education") or []
        before = ""
        if index is not None and 0 <= index < len(education):
            row = education[index]
            before = " · ".join(
                part for part in (row.get("title"), row.get("institution"), row.get("degree")) if part
            )
        after_bits = [
            str(fields.get(key) or "")
            for key in ("title", "institution", "degree")
            if fields.get(key)
        ]
        after = " · ".join(after_bits) or str(suggestion.get("detail") or "")
        return before or "No education entry yet.", after, "text"
    if action == "add_education":
        entry = payload.get("entry") if isinstance(payload.get("entry"), dict) else {}
        after = " · ".join(
            str(entry.get(key) or "") for key in ("title", "institution", "degree") if entry.get(key)
        ) or str(suggestion.get("detail") or "")
        return "No education entry yet.", after, "text"
    if action == "update_location":
        location = profile.get("location") or {}
        before = ", ".join(
            part
            for part in (
                location.get("city"),
                location.get("country"),
                location.get("location_type"),
            )
            if part
        )
        proposed = payload.get("location") if isinstance(payload.get("location"), dict) else {}
        after = ", ".join(
            str(proposed.get(key) or location.get(key) or "")
            for key in ("city", "country", "location_type")
            if proposed.get(key) or location.get(key)
        )
        return before or "No location yet.", after, "text"
    detail = str(suggestion.get("detail") or "")
    return "Current profile text.", detail, "text"


def _proposal_reflected(profile: dict[str, Any], suggestion: dict[str, Any]) -> bool:
    _before, after, _render = _before_after(profile, suggestion)
    action = str(suggestion.get("action") or "")
    payload = suggestion.get("payload") or {}
    if action == "update_experience":
        index = _coerce_index(payload.get("index"))
        experience = profile.get("experience") or []
        if index is None or not (0 <= index < len(experience)):
            return False
        current = ensure_experience_markdown(str(experience[index].get("description") or ""))
        return current == ensure_experience_markdown(after)
    if action == "update_summary":
        return str(profile.get("summary") or "").strip() == str(after).strip()
    if action == "set_bio":
        key = str(payload.get("key") or "default")
        return str((profile.get("bios") or {}).get(key) or "").strip() == str(after).strip()
    if action == "add_skills":
        current = {str(skill).lower() for skill in (profile.get("skills") or [])}
        needed = {str(skill).strip().lower() for skill in (payload.get("skills") or []) if str(skill).strip()}
        return bool(needed) and needed.issubset(current)
    return str(_before).strip() == str(after).strip()


def annotate_suggestions(
    profile: dict[str, Any],
    suggestions: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    return [_normalize_suggestion(dict(item), profile) for item in (suggestions or [])]


def _bold_keywords(text: str, keywords: list[str]) -> str:
    result = text
    for keyword in sorted({item.strip() for item in keywords if str(item).strip()}, key=len, reverse=True):
        pattern = re.compile(rf"(?<!\*)\b({re.escape(keyword)})\b(?!\*)", re.IGNORECASE)
        result = pattern.sub(lambda match: f"**{match.group(1)}**", result)
    return result


def _source_metrics(text: str) -> list[str]:
    return re.findall(r"\b\d+(?:[.,]\d+)?%?\b", text or "")


def _ats_rewrite(item: dict[str, Any], profile: dict[str, Any], directions: list[str]) -> str:
    description = str(item.get("description") or "").strip()
    skills = [str(skill).strip() for skill in (profile.get("skills") or []) if str(skill).strip()]
    keywords = skills[:6] + list(directions)
    skill_text = ", ".join(f"**{skill}**" for skill in skills[:6]) or "the listed tools"
    direction_text = ", ".join(f"**{direction}**" for direction in directions) or "the stored search directions"
    bullets: list[str] = []
    source_lines = [
        BULLET_LINE.sub("", line).strip()
        for line in description.replace("\r\n", "\n").split("\n")
        if line.strip()
    ]
    if not source_lines and description:
        source_lines = [description]
    for line in source_lines[:3]:
        bullets.append(_bold_keywords(line.rstrip("."), keywords))
    if not bullets:
        position = str(item.get("position") or "the role").strip()
        company = str(item.get("company") or "the employer").strip()
        bullets.append(f"**Delivered** {position} work at {company}")
    bullets.append(f"**Used** {skill_text} on work relevant to {direction_text}")
    metrics = _source_metrics(description)
    if metrics:
        bullets.append("Kept source-backed figures already present in the CV: " + ", ".join(metrics))
    else:
        scope = str(item.get("company") or "the listed employer")
        bullets.append(f"**Scoped** the work to {scope} using only facts already on the profile")
    return "\n".join(f"- {bullet.rstrip('.')}." for bullet in bullets)


def _local_review(
    profile: dict[str, Any],
    raw_text: str,
    directions: list[str],
    problems: list[str],
) -> tuple[list[str], list[dict[str, Any]]]:
    already: list[str] = []
    suggestions: list[dict[str, Any]] = []
    if profile.get("experience"):
        already.append(f"{len(profile['experience'])} experience entries are available for rewriting.")
    if profile.get("skills"):
        already.append("Skills already listed: " + ", ".join(profile["skills"][:8]) + ".")
    if directions:
        already.append("Search directions stored: " + ", ".join(directions) + ".")
    if problems:
        already.append("Selected CV problems: " + "; ".join(problems) + ".")

    direction_text = ", ".join(directions) or "the chosen directions"
    summary = str(profile.get("summary") or "").strip()
    wide_summary = (
        (summary + " ") if summary else ""
    ) + f"Profile prepared for direction-specific CVs covering {direction_text}."
    suggestions.append(
        {
            "id": "summary-wide",
            "topic": "summary",
            "title": "Prepare a wide summary for later CV versions",
            "detail": wide_summary,
            "applied": False,
            "action": "update_summary",
            "payload": {"summary": wide_summary},
        }
    )

    for index, item in enumerate(profile.get("experience") or []):
        rewritten = _ats_rewrite(item, profile, directions)
        suggestions.append(
            {
                "id": f"exp-{index}-ats",
                "topic": "experience",
                "title": f"Rewrite achievements for {item.get('position') or 'role'}",
                "detail": rewritten,
                "applied": False,
                "action": "update_experience",
                "payload": {"index": index, "fields": {"description": rewritten}},
            }
        )

    if raw_text:
        missing = []
        lower_skills = {skill.lower() for skill in profile.get("skills") or []}
        for token in re.findall(r"\b[A-Z][A-Za-z0-9+.#]{2,}\b", raw_text):
            if token.lower() not in lower_skills and token.lower() not in {item.lower() for item in missing}:
                missing.append(token)
            if len(missing) >= 5:
                break
        if missing:
            suggestions.append(
                {
                    "id": "skills-from-cv",
                    "topic": "skills",
                    "title": "Add ATS keywords found in the extracted CV",
                    "detail": "These tokens appear in the CV text and are not yet skills: " + ", ".join(missing),
                    "applied": False,
                    "action": "add_skills",
                    "payload": {"skills": missing},
                }
            )
    suggestions.extend(_bio_suggestions(profile, directions, _local_bios(profile, directions, str(profile.get("cv_language") or "both"))))
    return already, suggestions


def _llm_review(
    profile: dict[str, Any],
    raw_text: str,
    directions: list[str],
    problems: list[str],
) -> tuple[list[str], list[dict[str, Any]]]:
    parsed = complete_json(
        system_prompt=(
            "You are a CV coach. Analyze the profile JSON first, then extracted CV text if present. "
            "Help add and rewrite achievements so they pass ATS screening. "
            "Prepare the master profile so a wide CV can later be composed for each stored search direction. "
            "Do not invent employers, dates, metrics, or tools that are not supported by the profile or CV. "
            "Keep wording factual. Prefer achievement lines with action, scope, tools, and outcome when the source supports it. "
            "Write every experience description as Markdown: 3 to 6 lines starting with '- '. "
            "Bold tools and role-fit keywords with **double asterisks**. "
            "Emphasize achievement bullets, tools, scope, role-fit keywords for the stored search directions, "
            "and measurable impact only when that number already appears in the profile or CV. Never invent metrics. "
            "Put the full Markdown rewrite in both detail and payload.fields.description or payload.entry.description. "
            "Every update_experience or update_education payload must include a 0-based integer index for the existing profile entry. "
            "Every update_summary payload must include the full proposed summary text. "
            "Return JSON with keys already_correct (array of strings) and suggestions (array). "
            "Each suggestion needs id, topic (experience|summary|skills|education), title, detail, action, payload. "
            "Allowed actions: update_experience {index, fields}, add_experience {entry}, "
            "update_education {index, fields}, add_education {entry}, add_skills {skills}, "
            "update_summary {summary}, set_bio {key, text}."
        ),
        user_prompt=(
            f"Search directions:\n{json.dumps(directions, ensure_ascii=False)}\n\n"
            f"Selected CV problems:\n{json.dumps(problems, ensure_ascii=False)}\n\n"
            f"Profile JSON:\n{json.dumps(profile, ensure_ascii=False)}\n\n"
            f"Extracted CV text:\n{(raw_text or '')[:12000] or '(none)'}"
        ),
        temperature=0.2,
    )
    already = parsed.get("already_correct") or []
    if not isinstance(already, list):
        already = [str(already)]
    suggestions = _sanitize_suggestions(parsed.get("suggestions") or parsed.get("items"))
    if not suggestions:
        raise LlmError("Coach returned no usable achievement suggestions.")
    return [str(item) for item in already if str(item).strip()], suggestions


def _location_label(profile: dict[str, Any]) -> str:
    location = profile.get("location") or {}
    bits = [str(location.get("city") or "").strip(), str(location.get("country") or "").strip()]
    place = ", ".join(bit for bit in bits if bit) or "the stored location"
    work = str(location.get("location_type") or "any")
    return f"{place} ({work})"


def _local_bios(profile: dict[str, Any], directions: list[str], language: str) -> dict[str, str]:
    summary = str(profile.get("summary") or profile.get("bios", {}).get("default") or "").strip()
    skills = ", ".join((profile.get("skills") or [])[:8])
    titles = ", ".join(
        _unique_texts([item.get("position") for item in profile.get("experience") or []])[:4]
    )
    place = _location_label(profile)
    direction_text = ", ".join(directions) or "the chosen search directions"
    lang = language if language in {"german", "english", "both"} else "both"
    if lang == "german":
        default = (
            f"{summary + ' ' if summary else ''}"
            f"Profil für {direction_text}. Aktuelle Stationen: {titles or 'siehe Erfahrung'}. "
            f"Kenntnisse: {skills or 'siehe Fähigkeiten'}. Standort: {place}."
        ).strip()
    else:
        default = (
            f"{summary + ' ' if summary else ''}"
            f"Profile prepared for {direction_text}. Recent roles: {titles or 'see experience'}. "
            f"Tools: {skills or 'see skills'}. Location: {place}."
        ).strip()
    bios = {"default": default}
    for direction in directions:
        if lang == "german":
            text = (
                f"{summary + ' ' if summary else ''}"
                f"Ausgerichtet auf {direction}. Erfahrung aus {titles or 'den bisherigen Rollen'}; "
                f"relevante Kenntnisse: {skills or 'siehe Fähigkeiten'}. Standort: {place}."
            ).strip()
        else:
            text = (
                f"{summary + ' ' if summary else ''}"
                f"Targeting {direction} roles. Background: {titles or 'the listed experience'}. "
                f"Relevant tools: {skills or 'see skills'}. Location: {place}."
            ).strip()
        bios[direction] = text
    return bios


def _llm_bios(
    profile: dict[str, Any],
    raw_text: str,
    directions: list[str],
    language: str,
) -> dict[str, str]:
    parsed = complete_json(
        system_prompt=(
            "You are a CV coach. Draft invitation-ready About/bio texts for the candidate. "
            "Return JSON with key bios: an object keyed by 'default' plus each search direction string. "
            "Use only facts from the profile JSON or CV text. Do not invent employers, metrics, or tools. "
            "Write in the requested language: german, english, or both (both means English that still fits a bilingual market). "
            "Each bio should be 3 to 6 sentences, role-fit, and mention location only as already stored. "
            "Keep a default bio that covers all directions, and one tighter bio per direction."
        ),
        user_prompt=(
            f"CV language: {language}\n\n"
            f"Search directions:\n{json.dumps(directions, ensure_ascii=False)}\n\n"
            f"Profile JSON:\n{json.dumps(profile, ensure_ascii=False)}\n\n"
            f"Extracted CV text:\n{(raw_text or '')[:12000] or '(none)'}"
        ),
        temperature=0.2,
    )
    raw_bios = parsed.get("bios") if isinstance(parsed.get("bios"), dict) else {}
    if not raw_bios and isinstance(parsed.get("items"), list):
        for item in parsed["items"]:
            if isinstance(item, dict) and item.get("key"):
                raw_bios[str(item.get("key"))] = str(item.get("text") or "")
    bios: dict[str, str] = {}
    default = str(raw_bios.get("default") or "").strip()
    if default:
        bios["default"] = default
    for direction in directions:
        text = str(raw_bios.get(direction) or "").strip()
        if text:
            bios[direction] = text
    if "default" not in bios or any(direction not in bios for direction in directions):
        fallback = _local_bios(profile, directions, language)
        bios.setdefault("default", fallback["default"])
        for direction in directions:
            bios.setdefault(direction, fallback[direction])
    return bios


def _bio_suggestions(
    profile: dict[str, Any],
    directions: list[str],
    bios: dict[str, str],
) -> list[dict[str, Any]]:
    suggestions: list[dict[str, Any]] = []
    existing = profile.get("bios") or {}
    keys = ["default"] + list(directions)
    for key in keys:
        text = str(bios.get(key) or "").strip()
        if not text:
            continue
        current = str(existing.get(key) or (profile.get("summary") if key == "default" else "") or "").strip()
        if current == text:
            continue
        title = "Default About for all directions" if key == "default" else f"About for {key}"
        suggestions.append(
            {
                "id": f"bio-{_slug(key, 'default')}",
                "topic": "bio",
                "title": title,
                "detail": text,
                "applied": False,
                "action": "set_bio",
                "payload": {"key": key, "text": text},
            }
        )
    return suggestions


def _draft_bios(
    profile: dict[str, Any],
    raw_text: str,
    directions: list[str],
    language: str,
) -> tuple[dict[str, str], str, str]:
    return _llm_or_local(
        lambda: _llm_bios(profile, raw_text, directions, language),
        lambda: _local_bios(profile, directions, language),
    )


def start_session(db: Session) -> CoachSession:
    session = reset_session(db)
    profile, raw_text = _profile_bundle(db)
    directions, engine, note = _llm_or_local(
        lambda: _llm_directions(profile, raw_text),
        lambda: _local_directions(profile, raw_text),
    )
    session.status = "asking"
    session.step = 0
    session.engine = engine
    session.note = note
    session.answers = {"offered_directions": directions}
    flag_modified(session, "answers")
    db.commit()
    db.refresh(session)
    return session


def current_question(session: CoachSession) -> dict[str, Any] | None:
    if session.status != "asking":
        return None
    answers = session.answers or {}
    if session.step == 0:
        return {
            "id": "directions",
            "topic": "search directions",
            "prompt": "Which directions do you want to move toward?",
            "help": "Choose one or more directions derived from your profile. You can also add your own.",
            "choices": answers.get("offered_directions") or [],
        }
    if session.step == 1:
        return {
            "id": "problems",
            "topic": "CV problems",
            "prompt": "Which CV problems should we fix first?",
            "help": (
                "These guesses come from your profile. Later, one CV can be composed per stored search direction, "
                "so the master profile needs achievements that can support each version."
            ),
            "choices": answers.get("offered_problems") or [],
        }
    if session.step == 2:
        return {
            "id": "cv_language",
            "topic": "invitation language",
            "prompt": "Which language should invitation CVs and bios use?",
            "help": (
                "Spoken languages are already on the profile. Recruiters and ATS filters still drop applications "
                "written in the wrong language for the target market."
            ),
            "choices": [
                {"id": "german", "label": "German", "detail": "Write bios and CV versions in German."},
                {"id": "english", "label": "English", "detail": "Write bios and CV versions in English."},
                {"id": "both", "label": "German and English", "detail": "Match the language of each posting."},
            ],
            "selected": answers.get("cv_language") or answers.get("offered_cv_language") or "both",
        }
    if session.step == 3:
        location = answers.get("current_location") or {}
        return {
            "id": "location",
            "topic": "location and work mode",
            "prompt": "Where should these roles be based, and which work mode fits?",
            "help": (
                "Invitation rate drops when city, country, or remote/hybrid preference does not match the search directions. "
                "Confirm the location recruiters should see."
            ),
            "location": location,
        }
    return None


def answered_transcript(session: CoachSession) -> list[dict[str, str]]:
    rows = []
    answers = session.answers or {}
    directions = answers.get("selected_directions") or []
    if directions:
        rows.append(
            {
                "prompt": "Which directions do you want to move toward?",
                "answer": ", ".join(directions),
            }
        )
    problems = answers.get("selected_problems") or []
    custom_problem = str(answers.get("custom_problem") or "").strip()
    if problems or custom_problem:
        labels = list(problems)
        if custom_problem:
            labels.append(custom_problem)
        rows.append(
            {
                "prompt": "Which CV problems should we fix first?",
                "answer": "; ".join(labels),
            }
        )
    language = str(answers.get("cv_language") or "").strip()
    if answers.get("cv_language_confirmed") and language:
        labels = {"german": "German", "english": "English", "both": "German and English"}
        rows.append(
            {
                "prompt": "Which language should invitation CVs and bios use?",
                "answer": labels.get(language, language),
            }
        )
    location_answer = str(answers.get("location_answer") or "").strip()
    if location_answer:
        rows.append(
            {
                "prompt": "Where should these roles be based, and which work mode fits?",
                "answer": location_answer,
            }
        )
    return rows


def _choice_map(choices: list[dict[str, Any]]) -> dict[str, str]:
    mapping = {}
    for item in choices:
        if isinstance(item, dict) and item.get("id"):
            mapping[str(item["id"])] = str(item.get("label") or item["id"])
    return mapping


def answer_question(db: Session, form: FormData) -> CoachSession:
    session = get_or_create_session(db)
    question = current_question(session)
    if session.status != "asking" or not question:
        return session
    answers = dict(session.answers or {})
    profile, raw_text = _profile_bundle(db)

    if session.step == 0:
        offered = _choice_map(answers.get("offered_directions") or [])
        selected = [
            offered[item]
            for item in form.getlist("direction")
            if str(item) in offered
        ]
        custom = _split_csv(str(form.get("custom_directions") or ""))
        chosen = _unique_texts(selected + custom)
        if not chosen:
            raise ValueError("Choose at least one direction or add your own.")
        profile["search_directions"] = chosen
        save_profile_data(db, profile)
        problems, engine, note = _llm_or_local(
            lambda: _llm_problems(profile, raw_text, chosen),
            lambda: _local_problems(profile, raw_text, chosen),
        )
        answers["selected_directions"] = chosen
        answers["custom_directions"] = custom
        answers["offered_problems"] = problems
        session.answers = answers
        session.step = 1
        session.engine = engine or session.engine
        session.note = note
        flag_modified(session, "answers")
        db.commit()
        db.refresh(session)
        return session

    if session.step == 1:
        offered_problems = answers.get("offered_problems") or []
        problem_map = _choice_map(offered_problems)
        selected_labels = [
            problem_map[item]
            for item in form.getlist("problem")
            if str(item) in problem_map
        ]
        custom_problem = str(form.get("custom_problem") or "").strip()
        chosen_problems = _unique_texts(selected_labels + ([custom_problem] if custom_problem else []))
        if not chosen_problems:
            raise ValueError("Choose at least one CV problem or describe your own.")
        answers["selected_problems"] = selected_labels
        answers["custom_problem"] = custom_problem
        answers["offered_cv_language"] = str(profile.get("cv_language") or "both")
        session.answers = answers
        session.step = 2
        flag_modified(session, "answers")
        db.commit()
        db.refresh(session)
        return session

    if session.step == 2:
        language = str(form.get("cv_language") or "").strip().lower()
        if language not in {"german", "english", "both"}:
            raise ValueError("Choose German, English, or both.")
        profile["cv_language"] = language
        save_profile_data(db, profile)
        answers["cv_language"] = language
        answers["cv_language_confirmed"] = True
        answers["current_location"] = dict(profile.get("location") or {})
        session.answers = answers
        session.step = 3
        flag_modified(session, "answers")
        db.commit()
        db.refresh(session)
        return session

    if session.step == 3:
        city = str(form.get("city") or "").strip()
        country = str(form.get("country") or "").strip()
        location_type = str(form.get("location_type") or "any").strip().lower()
        if location_type not in {"remote", "onsite", "hybrid", "any"}:
            location_type = "any"
        if not city and not country:
            raise ValueError("Enter a city or country for the target roles.")
        profile["location"] = {
            "city": city,
            "country": country,
            "location_type": location_type,
        }
        save_profile_data(db, profile)
        place = ", ".join(part for part in (city, country) if part)
        answers["current_location"] = dict(profile["location"])
        answers["location_answer"] = f"{place} · {location_type}"
        session.answers = answers
        session.step = 4
        flag_modified(session, "answers")
        db.commit()
        db.refresh(session)
        return analyze_session(db)

    raise ValueError("No open question to answer.")


def analyze_session(db: Session) -> CoachSession:
    session = get_or_create_session(db)
    profile, raw_text = _profile_bundle(db)
    answers = session.answers or {}
    directions = list(answers.get("selected_directions") or profile.get("search_directions") or [])
    problems = list(answers.get("selected_problems") or [])
    custom_problem = str(answers.get("custom_problem") or "").strip()
    if custom_problem:
        problems.append(custom_problem)
    language = str(answers.get("cv_language") or profile.get("cv_language") or "both")
    already: list[str]
    suggestions: list[dict[str, Any]]
    engine = "local"
    note = ""
    if settings.llm_enabled:
        try:
            already, suggestions = _llm_review(profile, raw_text, directions, problems)
            engine = settings.resolved_llm_provider
        except LlmError as exc:
            already, suggestions = _local_review(profile, raw_text, directions, problems)
            note = f"{settings.llm_provider_label} coach failed: {exc}. Used the local fallback."
    else:
        already, suggestions = _local_review(profile, raw_text, directions, problems)
        note = "No LLM API key is set, so the local coach was used."

    bios, bio_engine, bio_note = _draft_bios(profile, raw_text, directions, language)
    if bio_engine == "local" and engine != "local":
        engine = "local"
    if bio_note and not note:
        note = bio_note
    elif bio_note and bio_note not in note:
        note = f"{note} {bio_note}".strip()
    existing_ids = {item.get("id") for item in suggestions}
    for suggestion in _bio_suggestions(profile, directions, bios):
        if suggestion["id"] not in existing_ids:
            suggestions.append(suggestion)
    if language:
        already.append(f"Invitation language: {language}.")
    already.append("Location for invitations: " + _location_label(profile) + ".")

    suggestions = annotate_suggestions(profile, suggestions)
    session.status = "review"
    session.already_correct = already
    session.suggestions = suggestions
    session.engine = engine
    session.note = note
    flag_modified(session, "already_correct")
    flag_modified(session, "suggestions")
    db.commit()
    db.refresh(session)
    return session


def _apply_action(profile: dict[str, Any], suggestion: dict[str, Any]) -> dict[str, Any]:
    updated = deepcopy(profile)
    suggestion = _normalize_suggestion(suggestion, profile)
    action = suggestion.get("action")
    payload = suggestion.get("payload") or {}
    if action == "update_experience":
        index = _coerce_index(payload.get("index"))
        if index is None:
            index = -1
        fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        experience = list(updated.get("experience") or [])
        if 0 <= index < len(experience):
            merged = {**experience[index], **fields}
            if "description" in merged:
                merged["description"] = ensure_experience_markdown(str(merged.get("description") or ""))
            experience[index] = merged
            updated["experience"] = experience
    elif action == "add_experience" and isinstance(payload.get("entry"), dict):
        entry = dict(payload["entry"])
        if "description" in entry:
            entry["description"] = ensure_experience_markdown(str(entry.get("description") or ""))
        updated["experience"] = list(updated.get("experience") or []) + [entry]
    elif action == "update_education":
        index = _coerce_index(payload.get("index"))
        if index is None:
            index = -1
        fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        education = list(updated.get("education") or [])
        if 0 <= index < len(education):
            education[index] = {**education[index], **fields}
            updated["education"] = education
    elif action == "add_education" and isinstance(payload.get("entry"), dict):
        updated["education"] = list(updated.get("education") or []) + [payload["entry"]]
    elif action == "add_skills":
        skills = list(updated.get("skills") or [])
        existing = {item.lower() for item in skills}
        for skill in payload.get("skills") or []:
            text = str(skill).strip()
            if text and text.lower() not in existing:
                skills.append(text)
                existing.add(text.lower())
        updated["skills"] = skills
    elif action == "update_summary":
        summary = str(payload.get("summary") or updated.get("summary") or "")
        updated["summary"] = summary
        bios = dict(updated.get("bios") or {})
        bios["default"] = summary
        updated["bios"] = bios
    elif action == "set_bio":
        key = str(payload.get("key") or "default").strip() or "default"
        text = str(payload.get("text") or "").strip()
        bios = dict(updated.get("bios") or {})
        bios[key] = text
        updated["bios"] = bios
        if key == "default":
            updated["summary"] = text
    elif action == "update_location" and isinstance(payload.get("location"), dict):
        location = dict(updated.get("location") or {})
        location.update(payload["location"])
        updated["location"] = location
    return normalize_profile_dict(updated)


def apply_suggestion(db: Session, suggestion_id: str) -> CoachSession:
    session = get_or_create_session(db)
    profile = normalize_profile_dict(get_or_create_profile(db).data)
    suggestions = [dict(item) for item in (session.suggestions or [])]
    match_index = next((i for i, item in enumerate(suggestions) if item.get("id") == suggestion_id), None)
    if match_index is None:
        raise ValueError("Unknown suggestion")
    match = _normalize_suggestion(suggestions[match_index], profile)
    if match.get("applied") and _proposal_reflected(profile, match):
        return session
    updated = _apply_action(profile, match)
    if updated == profile:
        raise ValueError("Apply did not change the profile JSON.")
    save_profile_data(db, updated)
    match["applied"] = True
    suggestions[match_index] = match
    session.suggestions = suggestions
    flag_modified(session, "suggestions")
    db.commit()
    db.refresh(session)
    return session
