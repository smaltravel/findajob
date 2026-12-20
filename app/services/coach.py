from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.config import settings
from app.cv_schema import EDUCATION_DEGREES, normalize_profile_dict
from app.models import CoachSession
from app.services.llm import LlmError, complete_json
from app.services.profile import get_or_create_profile, save_profile_data

QUESTIONS = (
    {
        "id": "target_roles",
        "topic": "experience",
        "prompt": "Which roles should the coach treat as your typical targets?",
        "choices": (
            ("backend_python", "Backend / Python"),
            ("fullstack", "Full-stack"),
            ("data", "Data analyst"),
            ("product", "Product / coordination"),
            ("keep_profile", "Stay close to my current titles"),
        ),
    },
    {
        "id": "experience_focus",
        "topic": "experience",
        "prompt": "Which work-experience story should we improve first?",
        "choices": (
            ("latest", "Most recent role"),
            ("all", "Every role"),
            ("weakest", "The shortest or vaguest description"),
        ),
    },
    {
        "id": "experience_signal",
        "topic": "experience",
        "prompt": "What should a stronger role description make obvious?",
        "choices": (
            ("impact", "Impact and outcomes"),
            ("stack", "Tools and stack"),
            ("scope", "Scope and ownership"),
            ("all", "Impact, tools, and scope"),
        ),
    },
    {
        "id": "education_format",
        "topic": "education",
        "prompt": "What kind of education suggestions are you open to?",
        "choices": (
            ("course", "Short courses"),
            ("certificate", "Certificates"),
            ("degree", "Degrees"),
            ("any", "Courses, certificates, or degrees"),
        ),
    },
    {
        "id": "education_time",
        "topic": "education",
        "prompt": "How much time can you give a new course or certificate?",
        "choices": (
            ("evenings", "Evenings only"),
            ("weeks", "A few weeks"),
            ("months", "Several months"),
            ("open", "No hard limit"),
        ),
    },
)

ROLE_SKILLS = {
    "backend_python": ("Python", "FastAPI", "SQL", "Git", "Docker", "REST APIs", "Testing"),
    "fullstack": ("Python", "JavaScript", "HTML", "SQL", "Git", "REST APIs", "CSS"),
    "data": ("Python", "SQL", "Pandas", "Statistics", "Dashboards", "Git"),
    "product": ("Communication", "Roadmaps", "SQL", "Stakeholder management", "Analytics"),
    "keep_profile": (),
}

ALLOWED_ACTIONS = {
    "update_experience",
    "add_experience",
    "update_education",
    "add_education",
    "add_skills",
    "update_summary",
}


def question_by_step(step: int) -> dict[str, Any] | None:
    if 0 <= step < len(QUESTIONS):
        return QUESTIONS[step]
    return None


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


def start_session(db: Session) -> CoachSession:
    session = reset_session(db)
    session.status = "asking"
    db.commit()
    db.refresh(session)
    return session


def answer_question(db: Session, choice: str) -> CoachSession:
    session = get_or_create_session(db)
    question = question_by_step(session.step)
    if session.status != "asking" or not question:
        return session
    valid = {item[0] for item in question["choices"]}
    if choice not in valid:
        raise ValueError("Choose one of the listed answers.")
    answers = dict(session.answers or {})
    answers[question["id"]] = choice
    session.answers = answers
    session.step += 1
    flag_modified(session, "answers")
    db.commit()
    db.refresh(session)
    if session.step >= len(QUESTIONS):
        return analyze_session(db)
    return session


def _choice_label(question_id: str, value: str) -> str:
    for question in QUESTIONS:
        if question["id"] == question_id:
            for key, label in question["choices"]:
                if key == value:
                    return label
    return value


def answered_transcript(session: CoachSession) -> list[dict[str, str]]:
    rows = []
    answers = session.answers or {}
    for question in QUESTIONS:
        value = answers.get(question["id"])
        if not value:
            break
        rows.append(
            {
                "prompt": question["prompt"],
                "answer": _choice_label(question["id"], str(value)),
            }
        )
    return rows


def _skill_set(profile: dict[str, Any]) -> set[str]:
    return {skill.lower() for skill in profile.get("skills") or [] if skill}


def _target_skills(profile: dict[str, Any], answers: dict[str, Any]) -> list[str]:
    role = str(answers.get("target_roles") or "keep_profile")
    skills = list(ROLE_SKILLS.get(role) or ())
    if not skills:
        titles = " ".join(
            str(item.get("position") or "") for item in profile.get("experience") or []
        ).lower()
        if "data" in titles:
            skills = list(ROLE_SKILLS["data"])
        elif "full" in titles:
            skills = list(ROLE_SKILLS["fullstack"])
        else:
            skills = list(ROLE_SKILLS["backend_python"])
    return skills


def _local_analysis(
    profile: dict[str, Any], raw_text: str, answers: dict[str, Any]
) -> tuple[list[str], list[dict[str, Any]]]:
    already: list[str] = []
    suggestions: list[dict[str, Any]] = []
    if profile.get("name"):
        already.append(f"Name is set to {profile['name']}.")
    if profile.get("experience"):
        count = len(profile["experience"])
        noun = "entry" if count == 1 else "entries"
        already.append(f"{count} experience {noun} already stored.")
    if profile.get("education"):
        already.append("Education history is present.")
    if profile.get("languages"):
        already.append("Languages are recorded with CEFR or native levels.")
    if profile.get("skills"):
        already.append("Skills list: " + ", ".join(profile["skills"]) + ".")

    signal = str(answers.get("experience_signal") or "all")
    focus = str(answers.get("experience_focus") or "latest")
    experience = list(profile.get("experience") or [])
    indexes = list(range(len(experience)))
    if focus == "latest" and experience:
        indexes = [0]
    elif focus == "weakest" and experience:
        indexes = [
            min(
                range(len(experience)),
                key=lambda i: len(str(experience[i].get("description") or "")),
            )
        ]

    skill_text = ", ".join(profile.get("skills") or []) or "the tools named in the CV"
    for index in indexes:
        item = experience[index]
        description = str(item.get("description") or "").strip()
        if len(description) >= 90 and signal != "all":
            already.append(
                f"{item.get('position') or 'Role'} at {item.get('company') or 'employer'} already has a usable description."
            )
            continue
        extras = []
        if signal in {"stack", "all"}:
            extras.append(f"Used {skill_text}.")
        if signal in {"impact", "all"}:
            extras.append("Delivered maintainable APIs and internal tools for day-to-day operations.")
        if signal in {"scope", "all"}:
            extras.append("Owned implementation from design through delivery.")
        prefix = description.rstrip(".") + "." if description else ""
        rewritten = " ".join(part for part in [prefix, *extras] if part)
        if raw_text and description and description.lower() not in raw_text.lower():
            rewritten = f"{rewritten} Aligned with the uploaded CV wording for this role."
        suggestions.append(
            {
                "id": f"exp-{index}-rewrite",
                "topic": "experience",
                "title": f"Strengthen {item.get('position') or 'role'} description",
                "detail": rewritten,
                "applied": False,
                "action": "update_experience",
                "payload": {"index": index, "fields": {"description": rewritten}},
            }
        )

    missing = [
        skill
        for skill in _target_skills(profile, answers)
        if skill.lower() not in _skill_set(profile)
    ]
    if missing:
        suggestions.append(
            {
                "id": "skills-missing",
                "topic": "education",
                "title": "Add missing target-role skills",
                "detail": "These skills are typical for the selected target and are not yet on the profile: "
                + ", ".join(missing),
                "applied": False,
                "action": "add_skills",
                "payload": {"skills": missing},
            }
        )
        fmt = str(answers.get("education_format") or "any")
        degree = "course" if fmt in {"course", "any", "certificate"} else "bachelor"
        if fmt == "degree":
            degree = "course"
        time_note = {
            "evenings": "evening study",
            "weeks": "a few weeks",
            "months": "several months",
            "open": "flexible timing",
        }.get(str(answers.get("education_time") or "open"), "flexible timing")
        for skill in missing[:3]:
            title = f"{skill} for practitioners"
            if fmt == "certificate":
                title = f"{skill} certificate"
            elif fmt == "degree":
                title = f"{skill} module"
            suggestions.append(
                {
                    "id": f"edu-{skill.lower().replace(' ', '-')}",
                    "topic": "education",
                    "title": f"Add education covering {skill}",
                    "detail": f"{title} ({time_note}) to cover a skill typical target roles expect.",
                    "applied": False,
                    "action": "add_education",
                    "payload": {
                        "entry": {
                            "degree": degree if degree in EDUCATION_DEGREES else "course",
                            "title": title,
                            "institution": "Suggested study",
                            "current": True,
                            "start_month": None,
                            "start_year": None,
                            "end_month": None,
                            "end_year": None,
                        }
                    },
                }
            )
    else:
        already.append("Current skills already cover the typical checklist for the selected target roles.")

    if not suggestions:
        already.append("No automatic rewrite was required from the local coach rules.")
    return already, suggestions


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
        cleaned.append(
            {
                "id": str(item.get("id") or f"sug-{index}"),
                "topic": str(item.get("topic") or "experience"),
                "title": str(item.get("title") or "Suggestion"),
                "detail": str(item.get("detail") or ""),
                "applied": bool(item.get("applied")),
                "action": action,
                "payload": payload,
            }
        )
    return cleaned


def _llm_analysis(
    profile: dict[str, Any], raw_text: str, answers: dict[str, Any]
) -> tuple[list[str], list[dict[str, Any]]]:
    parsed = complete_json(
        system_prompt=(
            "You are a CV coach. Analyze the candidate profile JSON and extracted CV text. "
            "First list what is already correct. Then suggest concrete profile JSON changes. "
            "Topics: improve work-experience representation; suggest education "
            "(courses/certs/degrees) covering skills missing for the chosen target roles. "
            "Do not invent employers or dates that contradict the CV. "
            "Return JSON with keys already_correct (array of strings) and suggestions (array). "
            "Each suggestion needs id, topic (experience|education), title, detail, action, payload. "
            "Allowed actions: update_experience {index, fields}, add_experience {entry}, "
            "update_education {index, fields}, add_education {entry}, add_skills {skills}, "
            "update_summary {summary}. Education degree must be one of "
            + ", ".join(EDUCATION_DEGREES)
            + ". Experience/education entries use start_month, start_year, end_month, end_year, current."
        ),
        user_prompt=(
            f"Answers:\n{json.dumps(answers, ensure_ascii=False)}\n\n"
            f"Profile JSON:\n{json.dumps(profile, ensure_ascii=False)}\n\n"
            f"Extracted CV text:\n{(raw_text or '')[:12000]}"
        ),
        temperature=0.2,
    )
    already = parsed.get("already_correct") or []
    if not isinstance(already, list):
        already = [str(already)]
    return [str(item) for item in already if str(item).strip()], _sanitize_suggestions(
        parsed.get("suggestions")
    )


def analyze_session(db: Session) -> CoachSession:
    session = get_or_create_session(db)
    profile_row = get_or_create_profile(db)
    profile = normalize_profile_dict(profile_row.data)
    raw_text = profile_row.raw_text or ""
    answers = session.answers or {}
    note = ""
    engine = "local"
    already: list[str]
    suggestions: list[dict[str, Any]]
    if settings.llm_enabled:
        try:
            already, suggestions = _llm_analysis(profile, raw_text, answers)
            engine = settings.resolved_llm_provider
            if not suggestions:
                local_already, local_suggestions = _local_analysis(profile, raw_text, answers)
                already = already or local_already
                suggestions = local_suggestions
                note = (
                    f"{settings.llm_provider_label} returned no usable suggestions, "
                    "so the local coach filled in."
                )
        except LlmError:
            already, suggestions = _local_analysis(profile, raw_text, answers)
            note = f"{settings.llm_provider_label} coach failed. Used the local fallback."
    else:
        already, suggestions = _local_analysis(profile, raw_text, answers)
        note = "No LLM API key is set, so the local coach was used."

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
    action = suggestion.get("action")
    payload = suggestion.get("payload") or {}
    if action == "update_experience":
        index = int(payload.get("index", -1))
        fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        experience = list(updated.get("experience") or [])
        if 0 <= index < len(experience):
            experience[index] = {**experience[index], **fields}
            updated["experience"] = experience
    elif action == "add_experience" and isinstance(payload.get("entry"), dict):
        updated["experience"] = list(updated.get("experience") or []) + [payload["entry"]]
    elif action == "update_education":
        index = int(payload.get("index", -1))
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
        updated["summary"] = str(payload.get("summary") or updated.get("summary") or "")
    return normalize_profile_dict(updated)


def apply_suggestion(db: Session, suggestion_id: str) -> CoachSession:
    session = get_or_create_session(db)
    suggestions = [dict(item) for item in (session.suggestions or [])]
    match = next((item for item in suggestions if item.get("id") == suggestion_id), None)
    if not match:
        raise ValueError("Unknown suggestion")
    if match.get("applied"):
        return session
    profile = normalize_profile_dict(get_or_create_profile(db).data)
    save_profile_data(db, _apply_action(profile, match))
    match["applied"] = True
    session.suggestions = suggestions
    flag_modified(session, "suggestions")
    db.commit()
    db.refresh(session)
    return session
