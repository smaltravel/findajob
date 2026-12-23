from __future__ import annotations

import re
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import AppSetting
from app.services.llm_errors import redact_secrets

SETTING_KEY = "coach_model"
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:-]+$")

# Notes come from Gemini API docs checked on 2026-12-23:
# https://ai.google.dev/gemini-api/docs/pricing
# https://ai.google.dev/gemini-api/docs/models
# https://ai.google.dev/gemini-api/docs/deprecations
# https://ai.google.dev/gemini-api/docs/thinking
DOC_NOTES: dict[str, str] = {
    "gemini-3.5-flash-lite": "Free tier: free of charge. Current default coach model.",
    "gemini-helium": "Free tier: free of charge. Stronger Gemini 4 model.",
    "gemini-4-hydrogen": "Free tier: free of charge. Stronger Gemini 4 model.",
    "gemini-3.8-flash": "Free tier: free of charge. Stronger Flash model.",
    "gemini-3.6-flash": "Free tier: free of charge. Stronger Flash model.",
    "gemini-3.1-flash-lite": "Free tier: free of charge.",
    "gemini-3-flash-preview": "Free tier: free of charge. Preview model.",
    "gemini-2.5-flash-lite": "Free tier: free of charge. API access requires prior Gemini 2.5 use.",
    "gemma-4-26b-a4b-it": "Free tier: Gemma 4 is free of charge.",
    "gemma-4-31b-it": "Free tier: Gemma 4 is free of charge.",
    "gemini-3.5-flash": "Deprecated id; docs say requests route to gemini-3.6-flash, which is free of charge on the free tier.",
    "gemini-3.7-flash": "Deprecated id; docs say requests route to gemini-3.8-flash, which is free of charge on the free tier.",
    "gemini-2.5-flash": "Deprecated id; docs say requests route to gemini-3.5-flash-lite at Flash-Lite rates.",
    "gemini-2.5-pro": "Deprecated id; docs say requests route to gemini-3.8-flash at 3.8 Flash rates.",
    "gemini-3.1-pro-preview": "Paid only: free tier not available.",
    "gemini-3.1-pro-preview-customtools": "Paid only: free tier not available.",
    "gemini-4-neon": "Paid only: not available on the free tier.",
    "gemini-4-carbon": "Paid only: not available on the free tier.",
    "gemini-4-argon": "Deprecated; docs say requests route to gemini-4-carbon at Carbon rates, which are paid only.",
    "gemini-flash-latest": "Latest alias. Free/paid depends on the model it currently points to; not listed as its own priced id.",
    "gemini-flash-lite-latest": "Latest alias. Free/paid depends on the model it currently points to; not listed as its own priced id.",
    "gemini-pro-latest": "Latest alias. Free/paid depends on the model it currently points to; not listed as its own priced id.",
}

PREFERRED_ORDER = [
    "gemini-3.5-flash-lite",
    "gemini-helium",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
    "gemma-4-26b-a4b-it",
    "gemma-4-31b-it",
    "gemini-2.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.7-flash",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
    "gemini-pro-latest",
    "gemini-3.1-pro-preview",
    "gemini-3.1-pro-preview-customtools",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-argon",
]

# Models that accept thinkingLevel=minimal. Others omit thinkingConfig so the API default is used.
MINIMAL_THINKING_MODELS = {
    "gemini-helium",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
}


def default_coach_model() -> str:
    return (settings.llm_model or "").strip() or "gemini-3.5-flash-lite"


def _read_saved_model(db: Session) -> str:
    row = db.get(AppSetting, SETTING_KEY)
    if row and str(row.value or "").strip():
        return str(row.value).strip()
    return ""


def get_saved_coach_model(db: Session | None = None) -> str:
    if db is not None:
        saved = _read_saved_model(db)
        return saved or default_coach_model()
    session = SessionLocal()
    try:
        saved = _read_saved_model(session)
        return saved or default_coach_model()
    finally:
        session.close()


def save_coach_model(db: Session, model_id: str) -> str:
    cleaned = str(model_id or "").strip()
    if not cleaned or not MODEL_ID_RE.match(cleaned):
        raise ValueError("Choose a coach model id.")
    row = db.get(AppSetting, SETTING_KEY)
    if row is None:
        row = AppSetting(key=SETTING_KEY, value=cleaned)
        db.add(row)
    else:
        row.value = cleaned
    db.commit()
    return cleaned


def model_note(model_id: str) -> str:
    return DOC_NOTES.get(
        model_id,
        "Listed for this key. Free/paid status was not confirmed in the docs checked.",
    )


def supports_minimal_thinking(model_id: str) -> bool:
    return model_id in MINIMAL_THINKING_MODELS


def list_google_generate_models() -> tuple[list[str], str]:
    if not settings.google_key:
        return [], "GOOGLE_API_KEY or GEMINI_API_KEY is not set"
    url = settings.google_base_url.rstrip("/") + "/models"
    headers = {"x-goog-api-key": settings.google_key}
    ids: list[str] = []
    page_token = ""
    try:
        with httpx.Client(timeout=20.0) as client:
            while True:
                params: dict[str, Any] = {"pageSize": 100}
                if page_token:
                    params["pageToken"] = page_token
                response = client.get(url, headers=headers, params=params)
                response.raise_for_status()
                body = response.json()
                for item in body.get("models") or []:
                    methods = item.get("supportedGenerationMethods") or []
                    if "generateContent" not in methods:
                        continue
                    name = str(item.get("name") or "")
                    model_id = name.split("/", 1)[-1].strip()
                    if model_id:
                        ids.append(model_id)
                page_token = str(body.get("nextPageToken") or "")
                if not page_token:
                    break
    except httpx.HTTPStatusError as exc:
        detail = redact_secrets((exc.response.text or "").strip() or str(exc))
        return [], f"Google AI Studio HTTP {exc.response.status_code}: {detail[:500]}"
    except httpx.HTTPError as exc:
        return [], redact_secrets(f"Google AI Studio model list failed: {exc}")
    return ids, ""


def coach_model_choices(db: Session | None = None) -> tuple[list[dict[str, str]], str]:
    current = get_saved_coach_model(db)
    default = default_coach_model()
    listed: list[str] = []
    error = ""
    if settings.resolved_llm_provider == "google":
        listed, error = list_google_generate_models()
    listed_set = set(listed)
    ordered: list[str] = []
    for model_id in PREFERRED_ORDER:
        if listed and model_id not in listed_set:
            continue
        ordered.append(model_id)
    for model_id in (default, current):
        if model_id and model_id not in ordered:
            ordered.append(model_id)
    choices = [
        {
            "id": model_id,
            "note": model_note(model_id),
            "label": f"{model_id} — {model_note(model_id)}",
        }
        for model_id in ordered
    ]
    return choices, error
