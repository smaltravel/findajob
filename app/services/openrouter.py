from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.config import settings

FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


class OpenRouterError(RuntimeError):
    pass


def _strip_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = FENCE_RE.sub("", cleaned).strip()
    return cleaned


def _http_error_detail(response: httpx.Response) -> str:
    body = (response.text or "").strip()
    try:
        parsed = response.json()
    except ValueError:
        parsed = None
    message = ""
    if isinstance(parsed, dict):
        error = parsed.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
        elif error:
            message = str(error).strip()
        if not message:
            message = str(parsed.get("message") or "").strip()
    detail = message or body or (response.reason_phrase or "").strip()
    if len(detail) > 2000:
        detail = detail[:2000] + "…"
    status = response.status_code
    if detail:
        return f"OpenRouter HTTP {status}: {detail}"
    return f"OpenRouter HTTP {status}"


def complete_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema_hint: dict[str, Any] | None = None,
    temperature: float = 0.1,
) -> dict[str, Any]:
    """Call OpenRouter chat completions and parse a JSON object response."""
    if not settings.llm_enabled:
        raise OpenRouterError("OPENROUTER_API_KEY is not set")

    user_content = user_prompt
    if schema_hint:
        user_content = (
            f"{user_prompt}\n\nReturn only valid JSON matching this schema:\n"
            f"{json.dumps(schema_hint, ensure_ascii=False)}"
        )

    payload = {
        "model": settings.openrouter_model,
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    headers = {
        "Authorization": f"Bearer {settings.openrouter_api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://127.0.0.1:8000",
        "X-Title": "Findajob local MVP",
    }
    url = settings.openrouter_base_url.rstrip("/") + "/chat/completions"

    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()
    except httpx.HTTPStatusError as exc:
        raise OpenRouterError(_http_error_detail(exc.response)) from exc
    except httpx.HTTPError as exc:
        raise OpenRouterError(f"OpenRouter request failed: {exc}") from exc

    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise OpenRouterError("OpenRouter response missing message content") from exc

    try:
        parsed = json.loads(_strip_fences(content))
    except json.JSONDecodeError as exc:
        raise OpenRouterError("OpenRouter did not return valid JSON") from exc

    if not isinstance(parsed, dict):
        raise OpenRouterError("OpenRouter JSON root must be an object")
    return parsed
