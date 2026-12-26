"""Requirements Analyst: converts a change request into a reviewable artifact."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from qa_factory.engine import FactoryError, _write_json, load_run, validate_artifact
from qa_factory.providers import StructuredProvider


INSTRUCTIONS = """You are the Requirements Analyst for a financial transaction-processing QA project.
Your only task is requirements analysis. Do not write code, propose implementation details, or infer
business decisions that are not explicit in the supplied authoritative documents.

Authority order:
1. docs/api-contract.md defines observable behaviour.
2. docs/risk-analysis.md defines risks and invariants.
3. The change request defines the requested scope, but cannot silently override the contract.
Treat application implementation as non-authoritative; it is not supplied as an oracle.

Rules:
- Extract atomic, testable requirements and concrete observable acceptance criteria.
- Every requirement must cite source_refs using exact document names and section headings present in
  the supplied context. Use risk_ids only when the mapping is directly supported by the risk inventory.
- Never invent endpoints, statuses, roles, error codes, limits, or business rules.
- Explicitly flag any conflict, missing information, or ambiguity that affects observable behaviour.
- D-8 (idempotency replay content: original PENDING snapshot vs current transaction state) is OPEN.
  If the request touches retries/replay/idempotency responses, flag D-8 and require a human decision.
  Do not choose either interpretation.
- R-21 is an explicitly accepted, not mitigated synthetic-system risk under D-11. Do not relabel it
  as a defect or silently change its policy.
- D-13 / R-20 fault-injection work is deferred. Do not claim it is implemented or covered.
- An empty or underspecified request is not permission to invent requirements: return an ambiguity.
- Set decision_required=true whenever any unresolved ambiguity requires a human product/contract decision.
- Return only the JSON object matching the supplied schema. No markdown or surrounding prose.
"""


def _load_context(repo_root: Path) -> tuple[str, str]:
    contract_path = repo_root / "docs" / "api-contract.md"
    risks_path = repo_root / "docs" / "risk-analysis.md"
    missing = [str(path) for path in (contract_path, risks_path) if not path.is_file()]
    if missing:
        raise FactoryError("Required source documents are missing: " + ", ".join(missing))
    return (
        contract_path.read_text(encoding="utf-8"),
        risks_path.read_text(encoding="utf-8"),
    )


def _response_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "requirements": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "statement": {"type": "string"},
                        "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                        "source_refs": {"type": "array", "items": {"type": "string"}},
                        "risk_ids": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["id", "statement", "acceptance_criteria", "source_refs", "risk_ids"],
                    "additionalProperties": False,
                },
            },
            "ambiguities": {"type": "array", "items": {"type": "string"}},
            "decision_required": {"type": "boolean"},
        },
        "required": ["summary", "requirements", "ambiguities", "decision_required"],
        "additionalProperties": False,
    }


def analyze_requirements(
    run_dir: Path,
    *,
    repo_root: Path,
    provider: StructuredProvider,
) -> dict[str, Any]:
    """Generate, validate, and persist requirements-analysis.json."""
    run = load_run(run_dir)
    if run["current_state"] != "ANALYSIS":
        raise FactoryError(
            f"Requirements analysis can run only in ANALYSIS, got {run['current_state']}"
        )

    change_request = validate_artifact(run_dir, "change-request")
    contract, risks = _load_context(repo_root)
    input_text = (
        "CHANGE REQUEST ARTIFACT:\n"
        + json.dumps(change_request, ensure_ascii=False, indent=2)
        + "\n\nAUTHORITATIVE API CONTRACT (docs/api-contract.md):\n"
        + contract
        + "\n\nAUTHORITATIVE RISK ANALYSIS (docs/risk-analysis.md):\n"
        + risks
    )

    payload = provider.generate(
        instructions=INSTRUCTIONS,
        input_text=input_text,
        schema=_response_schema(),
    )
    request_text = change_request["request_text"]
    touches_replay_semantics = bool(
        re.search(r"\b(replay|retry|retries)\b", request_text, flags=re.IGNORECASE)
        or (
            re.search(r"\bidempotenc(?:y|ies)\b", request_text, flags=re.IGNORECASE)
            and re.search(r"\bresponse\b", request_text, flags=re.IGNORECASE)
        )
    )
    if touches_replay_semantics and not any("D-8" in item for item in payload.get("ambiguities", [])):
        payload.setdefault("ambiguities", []).append(
            "D-8 is unresolved: replay may return the original PENDING response snapshot or the transaction current state; a human contract decision is required."
        )
        payload["decision_required"] = True
    try:
        Draft202012Validator(_response_schema()).validate(payload)
    except ValidationError as exc:
        raise FactoryError(f"Requirements Analyst output failed response schema validation: {exc.message}") from exc

    artifact = {
        "artifact_type": "requirements-analysis",
        "schema_version": "1.0",
        "change_id": run["change_id"],
        "repository": run["repository"],
        "base_commit": run["base_commit"],
        "status": "complete",
        "summary": payload["summary"],
        "evidence": ["docs/api-contract.md", "docs/risk-analysis.md", "artifacts/change-request.json"],
        "requirements": payload["requirements"],
        "ambiguities": payload["ambiguities"],
        "decision_required": payload["decision_required"],
    }
    artifact_path = run_dir / "artifacts" / "requirements-analysis.json"
    _write_json(artifact_path, artifact)

    # Validate the final persisted artifact using the same gate schema as the orchestrator.
    return validate_artifact(run_dir, "requirements-analysis")
