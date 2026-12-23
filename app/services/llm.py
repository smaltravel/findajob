from __future__ import annotations

from typing import Any

from app.config import settings
from app.services import google_ai, openrouter
from app.services.llm_errors import LlmError

__all__ = ["LlmError", "complete_json"]


def complete_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema_hint: dict[str, Any] | None = None,
    temperature: float = 0.1,
    model: str | None = None,
) -> dict[str, Any]:
    """Call the selected LLM provider and parse a JSON object response."""
    if not settings.llm_enabled:
        if settings.resolved_llm_provider == "google":
            raise LlmError("GOOGLE_API_KEY or GEMINI_API_KEY is not set")
        raise LlmError("OPENROUTER_API_KEY is not set")
    try:
        if settings.resolved_llm_provider == "google":
            return google_ai.complete_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema_hint=schema_hint,
                temperature=temperature,
                model=model,
            )
        return openrouter.complete_json(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema_hint=schema_hint,
            temperature=temperature,
            model=model,
        )
    except LlmError:
        raise
    except Exception as exc:
        raise LlmError(str(exc)) from exc
