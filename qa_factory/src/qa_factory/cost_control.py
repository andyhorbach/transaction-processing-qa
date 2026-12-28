"""Conservative per-run budget accounting for model-backed QA Factory agents."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4


class CostControlError(RuntimeError):
    """Raised when cost settings or the run ledger are invalid."""


class CostBudgetExceeded(CostControlError):
    """Raised when a request's maximum estimated cost exceeds the remaining budget."""

    def __init__(self, estimate: dict[str, Any]) -> None:
        self.estimate = estimate
        message = (
            "Cost guard blocked generation: estimated maximum $"
            + str(estimate["estimated_max_cost_usd"])
            + " exceeds remaining budget $"
            + str(estimate["remaining_before_usd"])
            + "."
        )
        super().__init__(message)


def _decimal(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise CostControlError(f"{label} must be a valid decimal number") from exc
    if not result.is_finite() or result < 0:
        raise CostControlError(f"{label} must be finite and non-negative")
    return result


def _money(value: Decimal) -> str:
    return format(value, "f")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _token_count(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CostControlError(f"{label} must be a non-negative integer")
    return value


class CostLedger:
    """Per-run token and cost accounting without storing prompts or responses."""

    SCHEMA_VERSION = "1.0"

    def __init__(
        self,
        path: Path,
        *,
        budget_usd: float | str | Decimal,
        input_usd_per_1m_tokens: float | str | Decimal,
        output_usd_per_1m_tokens: float | str | Decimal,
        max_output_tokens: int,
    ) -> None:
        self.path = Path(path)
        self.budget = _decimal(budget_usd, "budget_usd")
        self.input_rate = _decimal(input_usd_per_1m_tokens, "input_usd_per_1m_tokens")
        self.output_rate = _decimal(output_usd_per_1m_tokens, "output_usd_per_1m_tokens")
        if self.budget <= 0:
            raise CostControlError("budget_usd must be greater than zero")
        if self.input_rate == 0 and self.output_rate == 0:
            raise CostControlError("At least one token price must be greater than zero")
        if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int) or max_output_tokens <= 0:
            raise CostControlError("max_output_tokens must be a positive integer")
        self.max_output_tokens = max_output_tokens

    def _empty_ledger(self) -> dict[str, Any]:
        timestamp = _utc_now()
        return {
            "schema_version": self.SCHEMA_VERSION,
            "budget_usd": _money(self.budget),
            "created_at": timestamp,
            "updated_at": timestamp,
            "requests": [],
        }

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._empty_ledger()
        try:
            ledger = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CostControlError(f"Unable to read cost ledger {self.path}: {exc}") from exc
        if not isinstance(ledger, dict) or ledger.get("schema_version") != self.SCHEMA_VERSION:
            raise CostControlError("Cost ledger has an unsupported or invalid schema")
        existing_budget = _decimal(ledger.get("budget_usd"), "ledger budget_usd")
        if existing_budget != self.budget:
            raise CostControlError(
                "The run already has a cost ledger with a different budget. "
                "Use the original --budget-usd value or start a new run."
            )
        if not isinstance(ledger.get("requests"), list):
            raise CostControlError("Cost ledger requests must be a list")
        return ledger

    def _write(self, ledger: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        ledger["updated_at"] = _utc_now()
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(json.dumps(ledger, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(self.path)

    def _committed(self, ledger: dict[str, Any]) -> Decimal:
        committed = Decimal("0")
        for entry in ledger["requests"]:
            if not isinstance(entry, dict):
                raise CostControlError("Cost ledger contains an invalid request entry")
            committed += _decimal(entry.get("reserved_usd", "0"), "reserved_usd")
        return committed

    def _estimate(self, input_tokens: int) -> tuple[Decimal, Decimal]:
        inputs = _token_count(input_tokens, "input_tokens")
        input_cost = Decimal(inputs) * self.input_rate / Decimal(1_000_000)
        output_cost = Decimal(self.max_output_tokens) * self.output_rate / Decimal(1_000_000)
        return input_cost + output_cost, input_cost

    def preview(self, input_tokens: int) -> dict[str, Any]:
        ledger = self._load()
        estimated_max, input_cost = self._estimate(input_tokens)
        committed = self._committed(ledger)
        remaining = self.budget - committed
        return {
            "model_pricing_basis": "configured standard per-token rates; input priced at uncached rate",
            "input_tokens": input_tokens,
            "max_output_tokens": self.max_output_tokens,
            "input_cost_estimate_usd": _money(input_cost),
            "output_cost_ceiling_usd": _money(estimated_max - input_cost),
            "estimated_max_cost_usd": _money(estimated_max),
            "budget_usd": _money(self.budget),
            "already_reserved_usd": _money(committed),
            "remaining_before_usd": _money(remaining),
            "remaining_after_if_run_usd": _money(remaining - estimated_max),
            "within_budget": estimated_max <= remaining,
            "input_usd_per_1m_tokens": _money(self.input_rate),
            "output_usd_per_1m_tokens": _money(self.output_rate),
        }

    def reserve(self, *, input_tokens: int) -> tuple[str, dict[str, Any]]:
        ledger = self._load()
        estimated_max, input_cost = self._estimate(input_tokens)
        committed = self._committed(ledger)
        remaining = self.budget - committed
        estimate = {
            "model_pricing_basis": "configured standard per-token rates; input priced at uncached rate",
            "input_tokens": input_tokens,
            "max_output_tokens": self.max_output_tokens,
            "input_cost_estimate_usd": _money(input_cost),
            "output_cost_ceiling_usd": _money(estimated_max - input_cost),
            "estimated_max_cost_usd": _money(estimated_max),
            "budget_usd": _money(self.budget),
            "already_reserved_usd": _money(committed),
            "remaining_before_usd": _money(remaining),
            "remaining_after_if_run_usd": _money(remaining - estimated_max),
            "within_budget": estimated_max <= remaining,
            "input_usd_per_1m_tokens": _money(self.input_rate),
            "output_usd_per_1m_tokens": _money(self.output_rate),
        }
        if not estimate["within_budget"]:
            raise CostBudgetExceeded(estimate)

        request_id = uuid4().hex
        ledger["requests"].append({
            "request_id": request_id,
            "created_at": _utc_now(),
            "status": "reserved",
            "model": None,
            "input_tokens_estimate": input_tokens,
            "max_output_tokens": self.max_output_tokens,
            "input_usd_per_1m_tokens": _money(self.input_rate),
            "output_usd_per_1m_tokens": _money(self.output_rate),
            "estimated_max_cost_usd": estimate["estimated_max_cost_usd"],
            "reserved_usd": estimate["estimated_max_cost_usd"],
            "actual_usd": None,
            "usage": None,
            "response_id": None,
        })
        self._write(ledger)
        return request_id, estimate

    def set_model(self, request_id: str, model: str) -> None:
        ledger = self._load()
        entry = self._find(ledger, request_id)
        entry["model"] = model
        self._write(ledger)

    def _find(self, ledger: dict[str, Any], request_id: str) -> dict[str, Any]:
        for entry in ledger["requests"]:
            if entry.get("request_id") == request_id:
                return entry
        raise CostControlError("Reserved request was not found in the cost ledger")

    def mark_unknown(self, request_id: str, *, status: str = "failed_unknown") -> None:
        ledger = self._load()
        entry = self._find(ledger, request_id)
        entry["status"] = status
        entry["completed_at"] = _utc_now()
        # A timeout may happen after the provider has accepted and billed the request.
        # Keep the full maximum reservation rather than releasing it speculatively.
        self._write(ledger)

    def complete(self, request_id: str, *, usage: dict[str, Any], response_id: str | None) -> Decimal:
        input_tokens = _token_count(usage.get("input_tokens"), "usage.input_tokens")
        output_tokens = _token_count(usage.get("output_tokens"), "usage.output_tokens")
        ledger = self._load()
        entry = self._find(ledger, request_id)
        input_rate = _decimal(entry["input_usd_per_1m_tokens"], "input price")
        output_rate = _decimal(entry["output_usd_per_1m_tokens"], "output price")
        actual = (
            Decimal(input_tokens) * input_rate / Decimal(1_000_000)
            + Decimal(output_tokens) * output_rate / Decimal(1_000_000)
        )
        entry["status"] = "completed"
        entry["completed_at"] = _utc_now()
        entry["actual_usd"] = _money(actual)
        entry["reserved_usd"] = _money(actual)
        entry["usage"] = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": usage.get("total_tokens"),
            "cached_input_tokens": (usage.get("input_tokens_details") or {}).get("cached_tokens"),
            "reasoning_output_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
        }
        entry["response_id"] = response_id
        self._write(ledger)
        return actual

    def mark_usage_missing(self, request_id: str) -> None:
        self.mark_unknown(request_id, status="completed_usage_missing")
