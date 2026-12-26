"""Risk Analyst: maps functional and non-functional requirements to risks."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from qa_factory.engine import FactoryError, _write_json, load_run, validate_artifact
from qa_factory.providers import StructuredProvider


INSTRUCTIONS = """You are the Risk Analyst for a financial transaction-processing QA project.
Map approved functional requirements and each identified NFR to risk exposure. The risk analysis
document is authoritative for existing R-IDs, impact, likelihood, and accepted/deferred status.

Existing risk rules:
- Include only risks relevant to the supplied requirements; do not inflate scope.
- Use exact existing R-IDs from docs/risk-analysis.md. Never invent or renumber a risk.
- Explain change-specific relevance and propose a validation/mitigation approach.
- R-21 is explicitly accepted, not mitigated, under D-11. If included, coverage MUST be accepted.
- R-20 / D-13 fault-injection work is deferred. If included, coverage MUST be deferred.
- Do not convert accepted/deferred risks into automated coverage or claim they are mitigated.
- Do not treat accepted risks as defects. Do not silently change contract decisions.

NFR risk assessment:
- Return exactly one nfr_risk_assessments entry for every NFR ID in the requirements artifact.
- Explain a concrete failure mode for each NFR, its impact, likelihood, mitigation, and validation approach.
- related_risk_ids may contain only known inventory R-IDs already linked to that NFR by the Requirements Analyst.
- validation_approach must be automated, manual, or analysis. Use analysis only when a repeatable test is not meaningful; still explain the evidence needed.
- Do not silently omit an NFR because the risk appears low.
- The system derives a risk score and risk level from impact x likelihood after your response; do not invent a separate score.
- Return only JSON matching the supplied schema.
"""


def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "minLength": 1},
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
            "nfr_risk_assessments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "nfr_id": {"type": "string", "pattern": "^NFR-[0-9]{3}$"},
                        "failure_mode": {"type": "string", "minLength": 1},
                        "impact": {"enum": ["low", "medium", "high", "critical"]},
                        "likelihood": {"enum": ["low", "medium", "high"]},
                        "mitigation": {"type": "string", "minLength": 1},
                        "related_risk_ids": {"type": "array", "items": {"type": "string"}},
                        "validation_approach": {"enum": ["automated", "manual", "analysis"]},
                    },
                    "required": [
                        "nfr_id", "failure_mode", "impact", "likelihood", "mitigation",
                        "related_risk_ids", "validation_approach",
                    ],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["summary", "risks", "nfr_risk_assessments"],
        "additionalProperties": False,
    }


_IMPACT_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_LIKELIHOOD_RANK = {"low": 1, "medium": 2, "high": 3}


def _risk_level(impact: str, likelihood: str) -> tuple[int, str]:
    """Apply the documented deterministic impact x likelihood matrix."""
    score = _IMPACT_RANK[impact] * _LIKELIHOOD_RANK[likelihood]
    if score >= 9:
        return score, "critical"
    if score >= 5:
        return score, "high"
    if score >= 3:
        return score, "medium"
    return score, "low"


def assess_risks(run_dir: Path, *, repo_root: Path, provider: StructuredProvider) -> dict[str, Any]:
    run = load_run(run_dir)
    if run["current_state"] != "RISK_REVIEW":
        raise FactoryError(f"Risk assessment can run only in RISK_REVIEW, got {run['current_state']}")
    requirements = validate_artifact(run_dir, "requirements-analysis")
    if requirements["ambiguities"] or requirements["decision_required"]:
        raise FactoryError("Risk assessment blocked: requirements contain unresolved decisions")
    if requirements["nfr_assessment"]["status"] == "needs_clarification":
        raise FactoryError("Risk assessment blocked: NFR assessment needs clarification")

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

    nfr_by_id = {nfr["id"]: nfr for nfr in requirements["nfrs"]}
    seen_nfr_ids: set[str] = set()
    nfr_risk_assessments: list[dict[str, Any]] = []
    for assessment in payload["nfr_risk_assessments"]:
        nfr_id = assessment["nfr_id"]
        if nfr_id not in nfr_by_id:
            raise FactoryError(f"Risk Analyst used unknown NFR ID: {nfr_id}")
        if nfr_id in seen_nfr_ids:
            raise FactoryError(f"Risk Analyst returned duplicate NFR risk assessment: {nfr_id}")
        seen_nfr_ids.add(nfr_id)

        related_ids = set(assessment["related_risk_ids"])
        unknown_ids = related_ids - known_ids
        if unknown_ids:
            raise FactoryError(
                f"NFR {nfr_id} references unknown risk IDs: " + ", ".join(sorted(unknown_ids))
            )
        unsupported_ids = related_ids - set(nfr_by_id[nfr_id]["risk_ids"])
        if unsupported_ids:
            raise FactoryError(
                f"NFR {nfr_id} references risks not linked by Requirements Analyst: "
                + ", ".join(sorted(unsupported_ids))
            )

        score, level = _risk_level(assessment["impact"], assessment["likelihood"])
        nfr_risk_assessments.append({
            **assessment,
            "risk_score": score,
            "risk_level": level,
        })

    missing_nfrs = set(nfr_by_id) - seen_nfr_ids
    if missing_nfrs:
        raise FactoryError(
            "Risk assessment omitted NFRs: " + ", ".join(sorted(missing_nfrs))
        )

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
        "nfr_risk_assessments": nfr_risk_assessments,
    }
    _write_json(run_dir / "artifacts" / "risk-assessment.json", artifact)
    return validate_artifact(run_dir, "risk-assessment")
