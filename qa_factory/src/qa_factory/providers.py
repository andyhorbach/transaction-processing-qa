"""Provider boundary and an opt-in OpenAI Responses API adapter.

No network request is made unless the caller explicitly selects this provider.
"""
from __future__ import annotations

import json
import os
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class ProviderError(RuntimeError):
    """Raised when a model provider cannot return a usable structured result."""


def _redact_secret(message: str, secret: str | None) -> str:
    """Remove an exact credential value before an upstream error is surfaced."""
    if secret:
        return message.replace(secret, "[REDACTED]")
    return message


class StructuredProvider(Protocol):
    def generate(self, *, instructions: str, input_text: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Return a JSON object matching the supplied schema."""


class OpenAIResponsesProvider:
    """Minimal stdlib-only adapter for the OpenAI Responses API."""

    def __init__(self, *, api_key: str | None = None, model: str | None = None, timeout: int = 90) -> None:
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.model = model or os.getenv("OPENAI_MODEL", "gpt-6.3-astra")
        self.timeout = timeout
        if not self.api_key:
            raise ProviderError("OPENAI_API_KEY is required for the OpenAI provider")

    def generate(self, *, instructions: str, input_text: str, schema: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "instructions": instructions,
            "input": input_text,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "requirements_analysis",
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        request = Request(
            "https://api.openai.com/v1/responses",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:2000]
            detail = _redact_secret(detail, self.api_key)
            raise ProviderError(f"OpenAI API returned HTTP {exc.code}: {detail}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            detail = _redact_secret(str(exc), self.api_key)
            raise ProviderError(f"OpenAI request failed: {detail}") from exc

        if response_payload.get("status") == "incomplete":
            reason = response_payload.get("incomplete_details", {}).get("reason", "unknown")
            raise ProviderError(f"OpenAI response was incomplete: {reason}")

        text_parts: list[str] = []
        refusals: list[str] = []
        for item in response_payload.get("output", []):
            if item.get("type") != "message":
                continue
            for part in item.get("content", []):
                if part.get("type") == "refusal":
                    refusals.append(part.get("refusal", "Model refused the request"))
                elif part.get("type") == "output_text":
                    text_parts.append(part.get("text", ""))

        if refusals:
            raise ProviderError("Model refusal: " + "; ".join(refusals))
        if not text_parts:
            raise ProviderError("OpenAI response did not contain output_text")

        try:
            result = json.loads("".join(text_parts))
        except json.JSONDecodeError as exc:
            raise ProviderError(f"Provider returned invalid JSON: {exc}") from exc
        if not isinstance(result, dict):
            raise ProviderError("Provider output must be a JSON object")
        return result
