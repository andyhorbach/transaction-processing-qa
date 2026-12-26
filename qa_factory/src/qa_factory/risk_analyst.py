"""Risk Analyst: maps requirements to the repository risk inventory."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from qa_factory.engine import FactoryError, _write_json, load_run, validate_artifact
from qa_factory.providers import StructuredProvider


INSTRUCTIONS = """You are the Risk Analyst for a financial transaction-processing QA project.
Map the approved requirements to the existing risk inventory. The risk analysis document is
authoritative for risk IDs, impact, likelihood, and accepted/deferred status.

Rules:
- Include only risks relevant to the supplied requirements; do not inflate scope.
- Use exact existing R-IDs from docs/risk-analysis.md. Never invent or renumber a risk.
- Explain the change-specific relevance and propose a validation/mitigation approach.
- R-21 is explicitly accepted, not mitigated, under D-11. If included, coverage MUST be accepted.
- R-20 / D-13 fault-injection work is deferred. If included, coverage MUST be deferred.
- Do not convert accepted/deferred risks into automated coverage or claim they are mitigated.
- Do not treat accepted risks as defects. Do not silently change contract decisions.
- Return only JSON matching the supplied schema.
"""


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "risks": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "risk_id": {"type": "string"},
                        "description": {"type": "string"},
                        "impact": {"enum": ["low", "medium", "high", "critical"]},
                        "likelihood": {"enum": ["low", "medium", "high"]},
                        "mitigation": {"type": "string"},
                        "coverage": {"enum": ["automated", "manual", "accepted", "deferred"]},
                    },
                    "required": ["risk_id", "description", "impact", "likelihood", "mitigation", "coverage"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["summary", "risks"],
        "additionalProperties": False,
    }


def assess_risks(run_dir: Path, *, repo_root: Path, provider: StructuredProvider) -> dict[str, Any]:
    run = load_run(run_dir)
    if run["current_state"] != "RISK_REVIEW":
        raise FactoryError(f"Risk assessment can run only in RISK_REVIEW, got {run['current_state']}")
    requirements = validate_artifact(run_dir, "requirements-analysis")
    if requirements["ambiguities"] or requirements["decision_required"]:
        raise FactoryError("Risk assessment blocked: requirements contain unresolved decisions")
    risk_path = repo_root / "docs" / "risk-analysis.md"
    contract_path = repo_root / "docs" / "api-contract.md"
    if not risk_path.is_file() or not contract_path.is_file():
        raise FactoryError("Required source documents are missing: docs/risk-analysis.md and/or docs/api-contract.md")
    risk_text = risk_path.read_text(encoding="utf-8")
    contract_text = contract_path.read_text(encoding="utf-8")
    known_ids = set(re.findall(r"\bR-\d{2}\b", risk_text))
    payload = provider.generate(
        instructions=INSTRUCTIONS,
        input_text=(
            "REQUIREMENTS ANALYSIS:\n" + json.dumps(requirements, ensure_ascii=False, indent=2)
            + "\n\nRISK INVENTORY (docs/risk-analysis.md):\n" + risk_text
            + "\n\nAPI CONTRACT (docs/api-contract.md):\n" + contract_text
        ),
        schema=_schema(),
    )
    try:
        Draft202012Validator(_schema()).validate(payload)
    except ValidationError as exc:
        raise FactoryError(f"Risk Analyst output failed response schema validation: {exc.message}") from exc
    seen: set[str] = set()
    requirement_risks = {rid for req in requirements["requirements"] for rid in req.get("risk_ids", [])}
    for risk in payload["risks"]:
        risk_id = risk["risk_id"]
        if risk_id not in known_ids:
            raise FactoryError(f"Risk Analyst used unknown risk ID: {risk_id}")
        if risk_id in seen:
            raise FactoryError(f"Risk Analyst returned duplicate risk ID: {risk_id}")
        seen.add(risk_id)
        if risk_id == "R-21" and risk["coverage"] != "accepted":
            raise FactoryError("R-21 must remain coverage=accepted under D-11")
        if risk_id == "R-20" and risk["coverage"] != "deferred":
            raise FactoryError("R-20 must remain coverage=deferred under D-13")
    missing_req_risks = requirement_risks - seen
    if missing_req_risks:
        raise FactoryError("Risk assessment omitted requirement-linked risks: " + ", ".join(sorted(missing_req_risks)))
    artifact = {
        "artifact_type": "risk-assessment",
        "schema_version": "1.0",
        "change_id": run["change_id"],
        "repository": run["repository"],
        "base_commit": run["base_commit"],
        "status": "complete",
        "summary": payload["summary"],
        "evidence": ["docs/risk-analysis.md", "docs/api-contract.md", "artifacts/requirements-analysis.json"],
        "risks": payload["risks"],
    }
    _write_json(run_dir / "artifacts" / "risk-assessment.json", artifact)
    return validate_artifact(run_dir, "risk-assessment")
