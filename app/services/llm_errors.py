from __future__ import annotations

import re

import httpx

from app.config import settings

FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


class LlmError(RuntimeError):
    pass


def strip_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = FENCE_RE.sub("", cleaned).strip()
    return cleaned


def redact_secrets(text: str) -> str:
    redacted = text
    for secret in (
        settings.google_api_key,
        settings.gemini_api_key,
        settings.openrouter_api_key,
        settings.google_key,
    ):
        value = (secret or "").strip()
        if len(value) >= 8:
            redacted = redacted.replace(value, "[redacted]")
    return redacted


def http_error_detail(provider: str, response: httpx.Response) -> str:
    body = (response.text or "").strip()
    try:
        parsed = response.json()
    except ValueError:
        parsed = None
    message = ""
    extra = ""
    if isinstance(parsed, dict):
        error = parsed.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
            metadata = error.get("metadata")
            if isinstance(metadata, dict):
                extra = str(metadata.get("raw") or "").strip()
            status_name = str(error.get("status") or "").strip()
            if status_name and status_name not in message:
                message = f"{message} ({status_name})" if message else status_name
        elif error:
            message = str(error).strip()
        if not message:
            message = str(parsed.get("message") or "").strip()
    detail = message or body or (response.reason_phrase or "").strip()
    if extra and extra not in detail:
        detail = f"{detail}: {extra}" if detail else extra
    if len(detail) > 2000:
        detail = detail[:2000] + "…"
    status = response.status_code
    if detail:
        text = f"{provider} HTTP {status}: {detail}"
    else:
        text = f"{provider} HTTP {status}"
    return redact_secrets(text)
