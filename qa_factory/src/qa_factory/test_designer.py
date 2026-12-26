"""Test Designer: turns requirements and risk assessment into test scenarios."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from qa_factory.engine import FactoryError, _write_json, load_run, validate_artifact
from qa_factory.providers import StructuredProvider


INSTRUCTIONS = """You are the Test Designer for a financial transaction-processing QA project.
Create concrete, independently verifiable test scenarios from the supplied requirements and
risk assessment. The API contract is the oracle for expected behaviour; implementation code
is not supplied and must never be treated as an oracle.

Rules:
- Every requirement must be covered by at least one scenario.
- Every automated risk in the risk assessment must be covered by at least one scenario.
- Link each scenario only to real requirement IDs and risk IDs from the supplied artifacts.
- Use observable outcomes: HTTP status/body, persisted state, balance, transaction history, or
  concurrency outcome, as explicitly defined by the contract.
- Do not invent endpoints, statuses, error codes, permissions, limits, or business decisions.
- Do not design tests that assert either interpretation of open D-8.
- R-21 is accepted, not mitigated; do not represent it as an automated pass or silently redesign it.
- R-20 / D-13 fault injection is deferred; do not claim a fault-injection test exists.
- Prefer risk-focused positive, negative, boundary, state, concurrency, security, and end-to-end cases.
- Return only JSON matching the supplied schema.
"""


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "scenarios": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "title": {"type": "string"},
                        "requirement_ids": {"type": "array", "items": {"type": "string"}},
                        "risk_ids": {"type": "array", "items": {"type": "string"}},
                        "test_type": {"enum": ["positive", "negative", "boundary", "state", "concurrency", "security", "end_to_end"]},
                        "setup": {"type": "string"},
                        "action": {"type": "string"},
                        "expected_result": {"type": "string"},
                    },
                    "required": ["id", "title", "requirement_ids", "risk_ids", "test_type", "setup", "action", "expected_result"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["summary", "scenarios"],
        "additionalProperties": False,
    }


def design_tests(run_dir: Path, *, repo_root: Path, provider: StructuredProvider) -> dict[str, Any]:
    run = load_run(run_dir)
    if run["current_state"] != "TEST_DESIGN":
        raise FactoryError(f"Test design can run only in TEST_DESIGN, got {run['current_state']}")
    requirements = validate_artifact(run_dir, "requirements-analysis")
    risks = validate_artifact(run_dir, "risk-assessment")
    if requirements["ambiguities"] or requirements["decision_required"]:
        raise FactoryError("Test design blocked: requirements contain unresolved decisions")
    contract_path = repo_root / "docs" / "api-contract.md"
    if not contract_path.is_file():
        raise FactoryError("Required source document is missing: docs/api-contract.md")
    contract = contract_path.read_text(encoding="utf-8")
    payload = provider.generate(
        instructions=INSTRUCTIONS,
        input_text=(
            "REQUIREMENTS ANALYSIS:\n" + json.dumps(requirements, ensure_ascii=False, indent=2)
            + "\n\nRISK ASSESSMENT:\n" + json.dumps(risks, ensure_ascii=False, indent=2)
            + "\n\nAUTHORITATIVE API CONTRACT (docs/api-contract.md):\n" + contract
        ),
        schema=_schema(),
    )
    try:
        Draft202012Validator(_schema()).validate(payload)
    except ValidationError as exc:
        raise FactoryError(f"Test Designer output failed response schema validation: {exc.message}") from exc
    requirement_ids = {item["id"] for item in requirements["requirements"]}
    risk_by_id = {item["risk_id"]: item for item in risks["risks"]}
    seen_requirements: set[str] = set()
    seen_automated_risks: set[str] = set()
    scenario_ids: set[str] = set()
    for scenario in payload["scenarios"]:
        if scenario["id"] in scenario_ids:
            raise FactoryError(f"Test Designer returned duplicate scenario ID: {scenario['id']}")
        scenario_ids.add(scenario["id"])
        unknown_requirements = set(scenario["requirement_ids"]) - requirement_ids
        unknown_risks = set(scenario["risk_ids"]) - set(risk_by_id)
        if unknown_requirements:
            raise FactoryError("Test scenario references unknown requirements: " + ", ".join(sorted(unknown_requirements)))
        if unknown_risks:
            raise FactoryError("Test scenario references unknown risks: " + ", ".join(sorted(unknown_risks)))
        seen_requirements.update(scenario["requirement_ids"])
        seen_automated_risks.update(rid for rid in scenario["risk_ids"] if risk_by_id[rid]["coverage"] == "automated")
    missing_requirements = requirement_ids - seen_requirements
    if missing_requirements:
        raise FactoryError("Test plan does not cover requirements: " + ", ".join(sorted(missing_requirements)))
    required_risks = {rid for rid, risk in risk_by_id.items() if risk["coverage"] == "automated"}
    missing_risks = required_risks - seen_automated_risks
    if missing_risks:
        raise FactoryError("Test plan does not cover automated risks: " + ", ".join(sorted(missing_risks)))
    artifact = {
        "artifact_type": "test-plan",
        "schema_version": "1.0",
        "change_id": run["change_id"],
        "repository": run["repository"],
        "base_commit": run["base_commit"],
        "status": "complete",
        "summary": payload["summary"],
        "evidence": ["docs/api-contract.md", "artifacts/requirements-analysis.json", "artifacts/risk-assessment.json"],
        "scenarios": payload["scenarios"],
    }
    _write_json(run_dir / "artifacts" / "test-plan.json", artifact)
    return validate_artifact(run_dir, "test-plan")
