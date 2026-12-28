"""Provider boundary and an opt-in, budget-aware OpenAI Responses API adapter."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from qa_factory.cost_control import CostBudgetExceeded, CostControlError, CostLedger


class ProviderError(RuntimeError):
    """Raised when a model provider cannot return a usable structured result."""


class EstimateOnlyError(RuntimeError):
    """Carries a preflight estimate without creating a model response."""

    def __init__(self, estimate: dict[str, Any]) -> None:
        self.estimate = estimate
        super().__init__("Estimate-only mode: no model generation request was sent.")


def _redact_secret(message: str, secret: str | None) -> str:
    """Remove an exact credential value before an upstream error is surfaced."""
    if secret:
        return message.replace(secret, "[REDACTED]")
    return message


class StructuredProvider(Protocol):
    def generate(self, *, instructions: str, input_text: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Return a JSON object matching the supplied schema."""


class OpenAIResponsesProvider:
    """Stdlib-only adapter with exact input token preflight and per-run budget guard.

    Token prices are configured by the caller instead of hard-coded because model,
    context-length, and service-tier pricing can change.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        timeout: int = 90,
        budget_usd: float | str | None = None,
        input_usd_per_1m_tokens: float | str | None = None,
        output_usd_per_1m_tokens: float | str | None = None,
        max_output_tokens: int | None = None,
        ledger_path: Path | None = None,
        estimate_only: bool = False,
    ) -> None:
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.model = model or os.getenv("OPENAI_MODEL", "gpt-6.3-astra")
        self.timeout = timeout
        self.estimate_only = estimate_only
        if not self.api_key:
            raise ProviderError("OPENAI_API_KEY is required for the OpenAI provider")

        budget = budget_usd if budget_usd is not None else os.getenv("QA_FACTORY_BUDGET_USD")
        input_rate = input_usd_per_1m_tokens
        if input_rate is None:
            input_rate = os.getenv("QA_FACTORY_INPUT_USD_PER_1M_TOKENS")
        output_rate = output_usd_per_1m_tokens
        if output_rate is None:
            output_rate = os.getenv("QA_FACTORY_OUTPUT_USD_PER_1M_TOKENS")
        output_limit = max_output_tokens
        if output_limit is None:
            output_limit = int(os.getenv("QA_FACTORY_MAX_OUTPUT_TOKENS", "2048"))
        if budget is None or input_rate is None or output_rate is None:
            raise ProviderError(
                "Cost guard configuration is required: set QA_FACTORY_BUDGET_USD, "
                "QA_FACTORY_INPUT_USD_PER_1M_TOKENS, and QA_FACTORY_OUTPUT_USD_PER_1M_TOKENS "
                "or pass the matching CLI options."
            )
        try:
            self.ledger = CostLedger(
                ledger_path or Path(".qa-factory") / "cost-ledger.json",
                budget_usd=budget,
                input_usd_per_1m_tokens=input_rate,
                output_usd_per_1m_tokens=output_rate,
                max_output_tokens=output_limit,
            )
        except (CostControlError, ValueError) as exc:
            raise ProviderError(str(exc)) from exc

    def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        request = Request(
            f"https://api.openai.com/v1{path}",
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
        if not isinstance(response_payload, dict):
            raise ProviderError("OpenAI API returned a non-object JSON response")
        return response_payload

    def generate(self, *, instructions: str, input_text: str, schema: dict[str, Any]) -> dict[str, Any]:
        request_body = {
            "model": self.model,
            "instructions": instructions,
            "input": input_text,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "qa_factory_output",
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        token_count_response = self._post_json("/responses/input_tokens", request_body)
        input_tokens = token_count_response.get("input_tokens")
        if isinstance(input_tokens, bool) or not isinstance(input_tokens, int) or input_tokens < 0:
            raise ProviderError("OpenAI input token count response did not contain a valid input_tokens integer")

        try:
            estimate = self.ledger.preview(input_tokens)
        except CostControlError as exc:
            raise ProviderError(str(exc)) from exc

        if self.estimate_only:
            raise EstimateOnlyError({
                "estimate_only": True,
                "generation_request_sent": False,
                "model": self.model,
                **estimate,
            })
        if not estimate["within_budget"]:
            raise CostBudgetExceeded(estimate)

        try:
            reservation_id, _ = self.ledger.reserve(input_tokens=input_tokens)
            self.ledger.set_model(reservation_id, self.model)
        except CostControlError as exc:
            raise ProviderError(str(exc)) from exc

        response_body = {**request_body, "max_output_tokens": self.ledger.max_output_tokens}
        try:
            result = self._post_json("/responses", response_body)
        except ProviderError:
            self.ledger.mark_unknown(reservation_id)
            raise

        usage = result.get("usage")
        if isinstance(usage, dict):
            try:
                self.ledger.complete(
                    reservation_id,
                    usage=usage,
                    response_id=result.get("id"),
                )
            except CostControlError as exc:
                self.ledger.mark_usage_missing(reservation_id)
                raise ProviderError(f"Unable to record response usage in cost ledger: {exc}") from exc
        else:
            self.ledger.mark_usage_missing(reservation_id)

        if result.get("status") == "incomplete":
            reason = result.get("incomplete_details", {}).get("reason", "unknown")
            raise ProviderError(f"OpenAI response was incomplete: {reason}")

        text_parts: list[str] = []
        refusals: list[str] = []
        for item in result.get("output", []):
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
            parsed = json.loads("".join(text_parts))
        except json.JSONDecodeError as exc:
            raise ProviderError(f"Provider returned invalid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ProviderError("Provider output must be a JSON object")
        return parsed
