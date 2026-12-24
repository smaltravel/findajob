from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.config import settings
from app.services.llm_errors import LlmError, http_error_detail, redact_secrets, strip_fences

PROVIDER = "OpenRouter"
AFFORD_RE = re.compile(r"can only afford (\d+)", re.IGNORECASE)


class OpenRouterError(LlmError):
    pass


def _affordable_max_tokens(response: httpx.Response) -> int | None:
    if response.status_code != 402:
        return None
    match = AFFORD_RE.search(response.text or "")
    if not match:
        return None
    try:
        value = int(match.group(1))
    except ValueError:
        return None
    return value if value > 0 else None


def complete_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema_hint: dict[str, Any] | None = None,
    temperature: float = 0.1,
    model: str | None = None,
) -> dict[str, Any]:
    """Call OpenRouter chat completions and parse a JSON object response."""
    if not settings.openrouter_api_key.strip():
        raise OpenRouterError("OPENROUTER_API_KEY is not set")

    user_content = user_prompt
    if schema_hint:
        user_content = (
            f"{user_prompt}\n\nReturn only valid JSON matching this schema:\n"
            f"{json.dumps(schema_hint, ensure_ascii=False)}"
        )

    payload = {
        "model": (model or settings.openrouter_model),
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
        with httpx.Client(timeout=120.0) as client:
            response = client.post(url, headers=headers, json=payload)
            affordable = _affordable_max_tokens(response)
            if affordable and "max_tokens" not in payload:
                payload = {**payload, "max_tokens": affordable}
                response = client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()
    except httpx.HTTPStatusError as exc:
        raise OpenRouterError(http_error_detail(PROVIDER, exc.response)) from exc
    except httpx.HTTPError as exc:
        raise OpenRouterError(redact_secrets(f"OpenRouter request failed: {exc}")) from exc

    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise OpenRouterError("OpenRouter response missing message content") from exc

    try:
        parsed = json.loads(strip_fences(content))
    except json.JSONDecodeError as exc:
        raise OpenRouterError("OpenRouter did not return valid JSON") from exc

    if isinstance(parsed, list):
        return {"items": parsed}
    if not isinstance(parsed, dict):
        raise OpenRouterError("OpenRouter JSON root must be an object")
    return parsed
