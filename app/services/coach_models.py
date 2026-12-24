from __future__ import annotations

import re
import time
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import AppSetting
from app.services.llm_errors import compact_llm_error, redact_secrets

SETTING_KEY = "coach_model"
PROVIDER_SETTING_KEY = "coach_provider"
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:~/-]+$")
CHOICE_SEP = "::"
OPENROUTER_CACHE_TTL = 300.0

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

OPENROUTER_PREFERRED = [
    "anthropic/claude-opus-5.6",
    "anthropic/claude-sonnet-5.6",
    "anthropic/claude-fable-5.2",
    "openai/gpt-6.2-astra-pro",
    "openai/gpt-6.2-astra",
    "google/gemini-4-neon",
    "google/gemini-4-carbon",
    "google/gemini-4-hydrogen",
    "x-ai/grok-4.7",
    "google/gemma-4-26b-a4b-it:free",
    "google/gemma-4-31b-it:free",
]

# Models that accept thinkingLevel=minimal. Others omit thinkingConfig so the API default is used.
MINIMAL_THINKING_MODELS = {
    "gemini-helium",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3-flash-preview",
}

_OPENROUTER_CACHE: dict[str, Any] = {"at": 0.0, "models": [], "error": ""}


def default_coach_model() -> str:
    return (settings.llm_model or "").strip() or "gemini-3.5-flash-lite"


def default_coach_provider() -> str:
    return settings.resolved_llm_provider or "google"


def provider_label(provider: str) -> str:
    if provider == "openrouter":
        return "OpenRouter"
    return "Google AI Studio"


def coach_choice_id(provider: str, model_id: str) -> str:
    return f"{provider}{CHOICE_SEP}{model_id}"


def parse_coach_choice(value: str) -> tuple[str, str]:
    cleaned = str(value or "").strip()
    if CHOICE_SEP in cleaned:
        provider, model_id = cleaned.split(CHOICE_SEP, 1)
        provider = provider.strip().lower()
        model_id = model_id.strip()
        if provider in {"google", "openrouter"} and model_id:
            return provider, model_id
        raise ValueError("Choose a coach model id.")
    if not cleaned:
        raise ValueError("Choose a coach model id.")
    if "/" in cleaned or cleaned.startswith("~"):
        return "openrouter", cleaned
    return default_coach_provider(), cleaned


def _read_setting(db: Session, key: str) -> str:
    row = db.get(AppSetting, key)
    if row and str(row.value or "").strip():
        return str(row.value).strip()
    return ""


def _write_setting(db: Session, key: str, value: str) -> None:
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value


def infer_provider_for_model(model_id: str, saved_provider: str = "") -> str:
    if saved_provider in {"google", "openrouter"}:
        return saved_provider
    if "/" in model_id or model_id.startswith("~"):
        return "openrouter"
    return default_coach_provider()


def get_saved_coach_choice(db: Session | None = None) -> tuple[str, str]:
    def _load(session: Session) -> tuple[str, str]:
        model_id = _read_setting(session, SETTING_KEY) or default_coach_model()
        provider = infer_provider_for_model(model_id, _read_setting(session, PROVIDER_SETTING_KEY))
        return provider, model_id

    if db is not None:
        return _load(db)
    session = SessionLocal()
    try:
        return _load(session)
    finally:
        session.close()


def get_saved_coach_model(db: Session | None = None) -> str:
    return get_saved_coach_choice(db)[1]


def get_saved_coach_provider(db: Session | None = None) -> str:
    return get_saved_coach_choice(db)[0]


def coach_provider_has_key(provider: str) -> bool:
    if provider == "openrouter":
        return bool(settings.openrouter_api_key.strip())
    return bool(settings.google_key)


def any_llm_key() -> bool:
    return bool(settings.google_key or settings.openrouter_api_key.strip())


def save_coach_choice(db: Session, choice: str) -> tuple[str, str]:
    provider, model_id = parse_coach_choice(choice)
    if not MODEL_ID_RE.match(model_id):
        raise ValueError("Choose a coach model id.")
    _write_setting(db, SETTING_KEY, model_id)
    _write_setting(db, PROVIDER_SETTING_KEY, provider)
    db.commit()
    return provider, model_id


def save_coach_model(db: Session, model_id: str) -> str:
    _provider, saved = save_coach_choice(db, model_id)
    return saved


def model_note(model_id: str, provider: str | None = None) -> str:
    if provider == "openrouter":
        return "Listed for this OpenRouter key. Free/paid status was not confirmed from pricing."
    return DOC_NOTES.get(
        model_id,
        "Listed for this key. Free/paid status was not confirmed in the docs checked.",
    )


def supports_minimal_thinking(model_id: str) -> bool:
    return model_id in MINIMAL_THINKING_MODELS


def _price_number(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def openrouter_pricing_note(pricing: Any) -> str:
    if not isinstance(pricing, dict) or not pricing:
        return "Pricing was not provided by the API."
    prompt = _price_number(pricing.get("prompt"))
    completion = _price_number(pricing.get("completion"))
    request = _price_number(pricing.get("request"))
    if prompt is None and completion is None:
        return "Pricing was not provided by the API."
    if (prompt is not None and prompt < 0) or (completion is not None and completion < 0):
        return "Dynamic pricing: cost depends on the routed model."
    prompt = 0.0 if prompt is None else prompt
    completion = 0.0 if completion is None else completion
    request = 0.0 if request is None else request
    if prompt == 0 and completion == 0 and request == 0:
        return "Free: prompt and completion are $0."
    prompt_m = prompt * 1_000_000
    completion_m = completion * 1_000_000
    note = f"Paid: ${prompt_m:.4g} / M prompt tokens, ${completion_m:.4g} / M completion tokens."
    if request:
        note = note[:-1] + f", ${request:.4g} / request."
    return note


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
        detail = compact_llm_error(
            redact_secrets(
                f"Google AI Studio HTTP {exc.response.status_code}: {(exc.response.text or '').strip() or exc.response.reason_phrase}"
            )
        )
        return [], detail
    except httpx.HTTPError as exc:
        return [], redact_secrets(f"Google AI Studio model list failed: {exc}")
    return ids, ""


def _openrouter_chat_model(item: dict[str, Any]) -> bool:
    model_id = str(item.get("id") or "").strip()
    if not model_id or model_id.endswith(":batch"):
        return False
    endpoints = item.get("endpoints") or []
    if endpoints and "/api/v1/chat/completions" not in endpoints:
        return False
    outputs = ((item.get("architecture") or {}).get("output_modalities") or [])
    if outputs and "text" not in outputs:
        return False
    return True


def list_openrouter_models() -> tuple[list[dict[str, str]], str]:
    if not settings.openrouter_api_key.strip():
        return [], "OPENROUTER_API_KEY is not set"
    now = time.monotonic()
    cached_models = _OPENROUTER_CACHE.get("models") or []
    if cached_models and now - float(_OPENROUTER_CACHE.get("at") or 0) < OPENROUTER_CACHE_TTL:
        return list(cached_models), str(_OPENROUTER_CACHE.get("error") or "")
    url = settings.openrouter_base_url.rstrip("/") + "/models/user"
    headers = {"Authorization": f"Bearer {settings.openrouter_api_key.strip()}"}
    models: list[dict[str, str]] = []
    try:
        with httpx.Client(timeout=30.0) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            body = response.json()
    except httpx.HTTPStatusError as exc:
        detail = compact_llm_error(
            redact_secrets(
                f"OpenRouter HTTP {exc.response.status_code}: {(exc.response.text or '').strip() or exc.response.reason_phrase}"
            )
        )
        return [], detail
    except httpx.HTTPError as exc:
        return [], redact_secrets(f"OpenRouter model list failed: {exc}")
    for item in body.get("data") or []:
        if not isinstance(item, dict) or not _openrouter_chat_model(item):
            continue
        model_id = str(item.get("id") or "").strip()
        note = openrouter_pricing_note(item.get("pricing"))
        models.append({"id": model_id, "note": note, "name": str(item.get("name") or model_id)})
    _OPENROUTER_CACHE["at"] = now
    _OPENROUTER_CACHE["models"] = models
    _OPENROUTER_CACHE["error"] = ""
    return list(models), ""


def _choice(provider: str, model_id: str, note: str) -> dict[str, str]:
    return {
        "id": coach_choice_id(provider, model_id),
        "provider": provider,
        "model": model_id,
        "note": note,
        "label": f"{model_id} — {note}",
    }


def coach_model_choices(
    db: Session | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, Any]], list[str]]:
    current_provider, current_model = get_saved_coach_choice(db)
    default_provider = default_coach_provider()
    default_model = default_coach_model()
    notes: list[str] = []

    google_listed, google_error = list_google_generate_models()
    if google_error:
        notes.append(google_error)
    google_set = set(google_listed)
    google_ids: list[str] = []
    for model_id in PREFERRED_ORDER:
        if google_listed and model_id not in google_set:
            continue
        if not google_listed and not settings.google_key:
            continue
        google_ids.append(model_id)
    for model_id in (
        default_model if default_provider == "google" else "",
        current_model if current_provider == "google" else "",
    ):
        if model_id and model_id not in google_ids:
            google_ids.append(model_id)
    google_choices = [_choice("google", model_id, model_note(model_id, "google")) for model_id in google_ids]

    openrouter_listed, openrouter_error = list_openrouter_models()
    if openrouter_error:
        notes.append(openrouter_error)
    openrouter_by_id = {item["id"]: item for item in openrouter_listed}
    openrouter_ids: list[str] = []
    for model_id in OPENROUTER_PREFERRED:
        if model_id in openrouter_by_id and model_id not in openrouter_ids:
            openrouter_ids.append(model_id)
    free_ids = [
        item["id"]
        for item in openrouter_listed
        if item["id"] not in openrouter_ids and item["note"].startswith("Free:")
    ]
    paid_ids = [
        item["id"]
        for item in openrouter_listed
        if item["id"] not in openrouter_ids and item["id"] not in free_ids
    ]
    openrouter_ids.extend(sorted(free_ids))
    openrouter_ids.extend(sorted(paid_ids))
    if current_provider == "openrouter" and current_model and current_model not in openrouter_ids:
        openrouter_ids.append(current_model)
        openrouter_by_id.setdefault(
            current_model,
            {"id": current_model, "note": model_note(current_model, "openrouter")},
        )
    openrouter_choices = [
        _choice(
            "openrouter",
            model_id,
            (openrouter_by_id.get(model_id) or {}).get("note") or model_note(model_id, "openrouter"),
        )
        for model_id in openrouter_ids
    ]

    groups: list[dict[str, Any]] = []
    if google_choices:
        groups.append({"label": "Google AI Studio", "items": google_choices})
    if openrouter_choices:
        free_items = [item for item in openrouter_choices if item["note"].startswith("Free:")]
        paid_items = [item for item in openrouter_choices if not item["note"].startswith("Free:")]
        preferred_paid = [
            item
            for item in paid_items
            if item["model"] in OPENROUTER_PREFERRED
        ]
        other_paid = [item for item in paid_items if item["model"] not in OPENROUTER_PREFERRED]
        if preferred_paid:
            groups.append({"label": "OpenRouter stronger paid", "items": preferred_paid})
        if free_items:
            groups.append({"label": "OpenRouter free", "items": free_items})
        if other_paid:
            groups.append({"label": "OpenRouter paid", "items": other_paid})

    flat = [item for group in groups for item in group["items"]]
    current_id = coach_choice_id(current_provider, current_model)
    if current_id not in {item["id"] for item in flat}:
        extra = _choice(current_provider, current_model, model_note(current_model, current_provider))
        groups.append({"label": "Saved coach model", "items": [extra]})
        flat.append(extra)
    return flat, groups, notes
