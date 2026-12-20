from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import settings
from app.cv_schema import empty_profile, normalize_profile_dict, profile_for_storage, validate_profile
from app.models import Profile
from app.services.extract import extract_text
from app.services.openrouter_cv import try_normalize_cv_text


def get_or_create_profile(db: Session) -> Profile:
    profile = db.query(Profile).order_by(Profile.id.asc()).first()
    if profile:
        migrated = profile_for_storage(profile.data or empty_profile())
        if migrated != (profile.data or {}):
            profile.data = migrated
            db.commit()
            db.refresh(profile)
            _write_profile_json(profile)
        return profile
    profile = Profile(data=empty_profile(), raw_text="", source_filename="")
    db.add(profile)
    db.commit()
    db.refresh(profile)
    _write_profile_json(profile)
    return profile


def _write_profile_json(profile: Profile) -> None:
    payload = {
        "profile": profile.data or empty_profile(),
        "raw_text": profile.raw_text or "",
        "source_filename": profile.source_filename or "",
        "normalized_with_llm": bool(profile.normalized_with_llm),
    }
    settings.profile_json_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def save_profile_data(db: Session, data: dict, *, raw_text: str | None = None) -> tuple[Profile, list[str]]:
    profile = get_or_create_profile(db)
    stored = profile_for_storage(data)
    errors = validate_profile(stored)
    profile.data = stored
    if raw_text is not None:
        profile.raw_text = raw_text
    db.commit()
    db.refresh(profile)
    _write_profile_json(profile)
    return profile, errors


def save_profile_block(db: Session, patch: dict) -> tuple[Profile, list[str]]:
    from app.profile_blocks import merge_block

    current = load_profile_dict(db)
    return save_profile_data(db, merge_block(current, patch))


def remember_cv_upload(db: Session, original_name: str) -> Profile:
    profile = get_or_create_profile(db)
    profile.source_filename = original_name or profile.source_filename
    db.commit()
    db.refresh(profile)
    _write_profile_json(profile)
    return profile


def saved_cv_upload(profile: Profile | None = None) -> dict:
    filename = (profile.source_filename if profile else "") or ""
    suffix = Path(filename).suffix.lower() if filename else ""
    path = None
    if suffix in {".pdf", ".docx"}:
        candidate = settings.uploads_dir / f"cv{suffix}"
        if candidate.exists():
            path = candidate
    if path is None:
        for candidate_suffix in (".pdf", ".docx"):
            candidate = settings.uploads_dir / f"cv{candidate_suffix}"
            if candidate.exists():
                path = candidate
                if not filename:
                    filename = candidate.name
                break
    display_path = ""
    if path is not None:
        try:
            display_path = str(path.relative_to(settings.data_dir.parent))
        except ValueError:
            display_path = str(path)
    return {
        "available": path is not None,
        "filename": filename,
        "path": path,
        "display_path": display_path,
    }


def ingest_cv_file(db: Session, upload_path: Path, original_name: str) -> tuple[Profile, str, list[str]]:
    profile = remember_cv_upload(db, original_name)
    raw_text = extract_text(upload_path)
    profile.raw_text = raw_text
    profile.source_filename = original_name

    existing = normalize_profile_dict(profile.data)
    has_existing = bool(existing.get("name") or existing.get("skills") or existing.get("experience"))
    note = "Saved extracted text. Add OPENROUTER_API_KEY to normalize automatically."
    errors: list[str] = []
    used_llm = 0
    data = existing if has_existing else empty_profile()

    if settings_llm_ready():
        normalized, error = try_normalize_cv_text(raw_text)
        if normalized:
            data = normalized
            used_llm = 1
            note = "CV normalized with OpenRouter. Review and edit the profile blocks below."
        else:
            errors.append(
                "OpenRouter normalize failed. The uploaded CV is still selected; click Upload and extract again without choosing a new file."
            )
            if has_existing:
                note = "Saved extracted text and kept the current profile."
            else:
                note = "Saved extracted text and an empty profile."
    elif has_existing:
        note = "Saved extracted text. OpenRouter key is missing, so the current profile was kept for you to edit."
    profile.data = data
    profile.normalized_with_llm = used_llm
    db.commit()
    db.refresh(profile)
    _write_profile_json(profile)
    return profile, note, errors


def settings_llm_ready() -> bool:
    from app.config import settings as current

    return current.llm_enabled


def load_profile_dict(db: Session) -> dict:
    profile = get_or_create_profile(db)
    return normalize_profile_dict(profile.data)
