"""Requirements Analyst: extracts functional and non-functional requirements."""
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

Functional requirements:
- Extract atomic, testable functional requirements and concrete observable acceptance criteria.
- Every requirement must cite source_refs using exact document names and section headings present in
  the supplied context. Use risk_ids only when the mapping is directly supported by the risk inventory.
- Never invent endpoints, statuses, roles, error codes, limits, or business rules.

Non-functional requirements (NFRs):
- Explicitly assess whether the requested change has relevant quality attributes, including performance,
  scalability, availability, reliability, security, privacy, usability, accessibility, maintainability,
  compatibility, portability, observability, recoverability, data integrity, and cost efficiency.
- Return nfr_assessment.status="identified" and one or more NFR entries when the request contains
  explicit, source-supported quality constraints.
- Return status="not_applicable" with a specific rationale only when no change-specific NFR is in scope.
- Return status="needs_clarification" when a quality expectation is implied but its target, measurement,
  scope, or verification condition is missing or contradictory. Add an "NFR: ..." item to ambiguities
  and set decision_required=true. Do not invent numeric thresholds or service-level objectives.
- Every NFR entry must have a stable NFR-### ID, category, atomic statement, metric, explicit target,
  measurable acceptance_criteria, priority, source_refs, and known risk_ids.
- A qualitative target is allowed only when it is objectively observable and pass/fail testable.
  Explain how it is measured; do not disguise "fast", "secure", or "reliable" as a testable target.
- Use only existing R-IDs present in docs/risk-analysis.md. An empty risk_ids array is valid when no
  direct inventory mapping is supported.
- NFR source_refs must refer to the change request or authoritative documents actually supplied.

General rules:
- Explicitly flag conflicts, missing information, or ambiguity that affects observable behaviour.
- D-8 is a contract decision, not a permanently open question. Read the supplied
  docs/api-contract.md and follow its current status. When it explicitly resolves D-8 as snapshot
  replay, use that rule: POST replay returns the original creation response snapshot, while GET
  returns current resource state. Do not reopen a resolved decision. If the supplied contract
  explicitly leaves D-8 unresolved or omits a resolution and the request touches replay semantics,
  flag it and require a human decision.
- R-21 is an explicitly accepted, not mitigated synthetic-system risk under D-11. Do not relabel it
  as a defect or silently change its policy.
- D-13 / R-20 fault-injection work is deferred. Do not claim it is implemented or covered.
- An empty or underspecified request is not permission to invent requirements: return an ambiguity.
- Return only the JSON object matching the supplied schema. No markdown or surrounding prose.
"""


NFR_SIGNAL_PATTERN = re.compile(
    r"\b(latency|throughput|response time|p95|p99|performance|load|scale|scalability|"
    r"availability|uptime|reliability|resilien\w*|failover|recovery|security|secure|"
    r"privacy|personal data|accessibility|screen reader|auditability|encryption|"
    r"retention|observability|monitoring|rate limit|requests per second)\b",
    flags=re.IGNORECASE,
)

NFR_NUMERIC_TOKEN_PATTERN = re.compile(r"\d+(?:\.\d+)?%?")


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
    nfr_categories = [
        "performance", "scalability", "availability", "reliability", "security", "privacy",
        "usability", "accessibility", "maintainability", "compatibility", "portability",
        "observability", "recoverability", "data_integrity", "cost_efficiency", "other",
    ]
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "minLength": 1},
            "requirements": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "minLength": 1},
                        "statement": {"type": "string", "minLength": 1},
                        "acceptance_criteria": {
                            "type": "array", "minItems": 1,
                            "items": {"type": "string", "minLength": 1},
                        },
                        "source_refs": {"type": "array", "items": {"type": "string"}},
                        "risk_ids": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["id", "statement", "acceptance_criteria", "source_refs", "risk_ids"],
                    "additionalProperties": False,
                },
            },
            "nfr_assessment": {
                "type": "object",
                "properties": {
                    "status": {"enum": ["identified", "not_applicable", "needs_clarification"]},
                    "rationale": {"type": "string", "minLength": 1},
                },
                "required": ["status", "rationale"],
                "additionalProperties": False,
            },
            "nfrs": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "pattern": "^NFR-[0-9]{3}$"},
                        "category": {"enum": nfr_categories},
                        "statement": {"type": "string", "minLength": 1},
                        "metric": {"type": "string", "minLength": 1},
                        "target": {"type": "string", "minLength": 1},
                        "acceptance_criteria": {
                            "type": "array", "minItems": 1,
                            "items": {"type": "string", "minLength": 1},
                        },
                        "priority": {"enum": ["P1", "P2", "P3"]},
                        "source_refs": {
                            "type": "array", "minItems": 1,
                            "items": {"type": "string", "minLength": 1},
                        },
                        "risk_ids": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": [
                        "id", "category", "statement", "metric", "target",
                        "acceptance_criteria", "priority", "source_refs", "risk_ids",
                    ],
                    "additionalProperties": False,
                },
            },
            "ambiguities": {"type": "array", "items": {"type": "string"}},
            "decision_required": {"type": "boolean"},
        },
        "required": [
            "summary", "requirements", "nfr_assessment", "nfrs",
            "ambiguities", "decision_required",
        ],
        "additionalProperties": False,
    }


def _validate_nfr_assessment(
    payload: dict[str, Any],
    *,
    request_text: str,
    authoritative_text: str,
    known_risk_ids: set[str],
) -> None:
    assessment = payload["nfr_assessment"]
    nfrs = payload["nfrs"]
    status = assessment["status"]

    if status == "identified" and not nfrs:
        raise FactoryError("NFR assessment is identified but contains no NFR entries")
    if status == "not_applicable" and nfrs:
        raise FactoryError("NFR assessment is not_applicable but NFR entries were returned")
    if status == "needs_clarification":
        nfr_ambiguities = [
            item for item in payload["ambiguities"]
            if item.strip().lower().startswith("nfr:")
        ]
        if not payload["decision_required"] or not nfr_ambiguities:
            raise FactoryError(
                "NFR assessment needs_clarification: add an 'NFR:' ambiguity and set decision_required=true"
            )

    if NFR_SIGNAL_PATTERN.search(request_text) and status == "not_applicable":
        raise FactoryError(
            "Change request contains an explicit NFR signal; the NFR assessment cannot be not_applicable"
        )

    seen_ids: set[str] = set()
    for nfr in nfrs:
        nfr_id = nfr["id"]
        if nfr_id in seen_ids:
            raise FactoryError(f"Requirements Analyst returned duplicate NFR ID: {nfr_id}")
        seen_ids.add(nfr_id)

        source_numbers = set(NFR_NUMERIC_TOKEN_PATTERN.findall(authoritative_text))
        for field_name in ("metric", "target"):
            invented_numbers = set(NFR_NUMERIC_TOKEN_PATTERN.findall(nfr[field_name])) - source_numbers
            if invented_numbers:
                raise FactoryError(
                    f"NFR {nfr_id} {field_name} introduces numeric values not present in the request "
                    "or authoritative sources: " + ", ".join(sorted(invented_numbers))
                )
        for criterion in nfr["acceptance_criteria"]:
            invented_numbers = set(NFR_NUMERIC_TOKEN_PATTERN.findall(criterion)) - source_numbers
            if invented_numbers:
                raise FactoryError(
                    f"NFR {nfr_id} acceptance criteria introduce numeric values not present in the "
                    "request or authoritative sources: " + ", ".join(sorted(invented_numbers))
                )

        unknown_risks = set(nfr["risk_ids"]) - known_risk_ids
        if unknown_risks:
            raise FactoryError(
                f"NFR {nfr_id} references unknown risk IDs: " + ", ".join(sorted(unknown_risks))
            )


def analyze_requirements(
    run_dir: Path,
    *,
    repo_root: Path,
    provider: StructuredProvider,
) -> dict[str, Any]:
    """Generate, validate, and persist functional and non-functional requirements."""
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
    d8_row = next(
        (line for line in contract.splitlines() if re.search(r"^\\s*\\|\\s*D-8\\s*\\|", line, re.IGNORECASE)),
        "",
    )
    d8_heading = re.search(r"(?im)^###\\s*D-8\\b([^\\n]*)", contract)
    d8_resolved_as_snapshot = bool(
        re.search(r"\\bsnapshot replay\\b", d8_row, re.IGNORECASE)
        or (
            d8_heading
            and "resolved" in d8_heading.group(1).lower()
            and "snapshot" in d8_heading.group(1).lower()
        )
    )
    if (
        touches_replay_semantics
        and not d8_resolved_as_snapshot
        and not any("D-8" in item for item in payload.get("ambiguities", []))
    ):
        payload.setdefault("ambiguities", []).append(
            "D-8 is unresolved in the authoritative API contract: a human decision is required before replay semantics can be tested."
        )
        payload["decision_required"] = True

    try:
        Draft202012Validator(_response_schema()).validate(payload)
    except ValidationError as exc:
        raise FactoryError(f"Requirements Analyst output failed response schema validation: {exc.message}") from exc

    known_risk_ids = set(re.findall(r"\bR-\d{2}\b", risks))
    _validate_nfr_assessment(
        payload,
        request_text=request_text,
        authoritative_text="\n".join((request_text, contract, risks)),
        known_risk_ids=known_risk_ids,
    )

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
        "nfr_assessment": payload["nfr_assessment"],
        "nfrs": payload["nfrs"],
        "ambiguities": payload["ambiguities"],
        "decision_required": payload["decision_required"],
    }
    artifact_path = run_dir / "artifacts" / "requirements-analysis.json"
    _write_json(artifact_path, artifact)

    # Validate the final persisted artifact using the same gate schema as the orchestrator.
    return validate_artifact(run_dir, "requirements-analysis")
