from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import settings
from app.services.coach_models import supports_minimal_thinking
from app.services.llm_errors import LlmError, http_error_detail, redact_secrets, strip_fences

PROVIDER = "Google AI Studio"


def build_generate_content_request(
    *,
    system_prompt: str,
    user_prompt: str,
    schema_hint: dict[str, Any] | None = None,
    temperature: float = 0.1,
    model: str | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    user_content = user_prompt
    if schema_hint:
        user_content = (
            f"{user_prompt}\n\nReturn only valid JSON matching this schema:\n"
            f"{json.dumps(schema_hint, ensure_ascii=False)}"
        )
    chosen = (model or settings.google_model).strip() or "gemini-3.5-flash-lite"
    url = (
        settings.google_base_url.rstrip("/")
        + f"/models/{chosen}:generateContent"
    )
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": settings.google_key,
    }
    generation_config: dict[str, Any] = {
        "temperature": temperature,
        "responseMimeType": "application/json",
    }
    if supports_minimal_thinking(chosen):
        generation_config["thinkingConfig"] = {"thinkingLevel": "minimal"}
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_content}]}],
        "generationConfig": generation_config,
    }
    return url, headers, payload


def _candidate_text(body: dict[str, Any]) -> str:
    feedback = body.get("promptFeedback") or {}
    block_reason = str(feedback.get("blockReason") or "").strip()
    if block_reason:
        raise LlmError(f"{PROVIDER} blocked the prompt: {block_reason}")
    try:
        parts = body["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LlmError(f"{PROVIDER} response missing message content") from exc
    texts: list[str] = []
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        if part.get("thought"):
            continue
        text = str(part.get("text") or "").strip()
        if text:
            texts.append(text)
    if not texts:
        raise LlmError(f"{PROVIDER} response missing message content")
    return "\n".join(texts)


def complete_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema_hint: dict[str, Any] | None = None,
    temperature: float = 0.1,
    model: str | None = None,
) -> dict[str, Any]:
    """Call Google AI Studio generateContent and parse a JSON object response."""
    if not settings.google_key:
        raise LlmError("GOOGLE_API_KEY or GEMINI_API_KEY is not set")

    url, headers, payload = build_generate_content_request(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        schema_hint=schema_hint,
        temperature=temperature,
        model=model,
    )

    try:
        with httpx.Client(timeout=120.0) as client:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()
    except httpx.HTTPStatusError as exc:
        raise LlmError(http_error_detail(PROVIDER, exc.response)) from exc
    except httpx.HTTPError as exc:
        raise LlmError(redact_secrets(f"{PROVIDER} request failed: {exc}")) from exc

    if not isinstance(body, dict):
        raise LlmError(f"{PROVIDER} response was not a JSON object")

    content = _candidate_text(body)
    try:
        parsed = json.loads(strip_fences(content))
    except json.JSONDecodeError as exc:
        raise LlmError(f"{PROVIDER} did not return valid JSON") from exc

    if isinstance(parsed, list):
        return {"items": parsed}
    if not isinstance(parsed, dict):
        raise LlmError(f"{PROVIDER} JSON root must be an object")
    return parsed
