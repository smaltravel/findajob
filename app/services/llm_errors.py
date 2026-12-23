from __future__ import annotations

import re

import httpx

from app.config import settings

FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)
QUOTA_METRIC_RE = re.compile(
    r"Quota exceeded for metric:\s*[^,]+,\s*limit:\s*([^,]+),\s*model:\s*([A-Za-z0-9._:-]+)",
    re.IGNORECASE,
)
HTTP_PREFIX_RE = re.compile(r"^(.+ HTTP \d+):\s*(.*)$")
STATUS_NAME_RE = re.compile(r"\(([A-Z0-9_]+)\)")
URL_RE = re.compile(r"https?://\S+")
RETRY_RE = re.compile(r"Please retry in [0-9.]+m?[0-9.]*s\.?", re.IGNORECASE)
COMPACT_ERROR_LIMIT = 280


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
    status = response.status_code
    if detail:
        text = f"{provider} HTTP {status}: {detail}"
    else:
        text = f"{provider} HTTP {status}"
    return compact_llm_error(text)


def compact_llm_error(text: str) -> str:
    """Keep one status line; drop repeated Google quota bullets and long URLs."""
    line = " ".join(redact_secrets(text or "").split())
    if not line:
        return line
    prefix_match = HTTP_PREFIX_RE.match(line)
    prefix = prefix_match.group(1) if prefix_match else ""
    rest = prefix_match.group(2) if prefix_match else line
    names = STATUS_NAME_RE.findall(line)
    status_name = names[-1] if names else ""
    quota = QUOTA_METRIC_RE.search(line)
    if quota:
        bits = [
            "Quota exceeded",
            f"limit {quota.group(1).strip()}",
            f"model {quota.group(2).strip()}",
        ]
        message = ", ".join(bits)
        if status_name:
            message = f"{message} ({status_name})"
        return f"{prefix}: {message}" if prefix else message
    rest = URL_RE.sub("", rest)
    rest = RETRY_RE.sub("", rest)
    rest = " ".join(rest.split()).strip(" .")
    if status_name and f"({status_name})" not in rest:
        rest = f"{rest} ({status_name})" if rest else f"({status_name})"
    compact = f"{prefix}: {rest}" if prefix and rest else (prefix or rest or line)
    if len(compact) > COMPACT_ERROR_LIMIT:
        compact = compact[: COMPACT_ERROR_LIMIT - 1].rstrip() + "…"
    return compact
