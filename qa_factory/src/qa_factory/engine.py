"""Deterministic workflow state machine and artifact validation."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "artifact.schema.json"

STATES = (
    "INTAKE",
    "ANALYSIS",
    "RISK_REVIEW",
    "TEST_DESIGN",
    "IMPLEMENTATION",
    "VERIFICATION",
    "HUMAN_REVIEW",
    "COMPLETE",
    "BLOCKED",
)

REQUIRED_ARTIFACTS = {
    "INTAKE": "change-request",
    "ANALYSIS": "requirements-analysis",
    "RISK_REVIEW": "risk-assessment",
    "TEST_DESIGN": "test-plan",
    "IMPLEMENTATION": "implementation-report",
    "VERIFICATION": "verification-report",
    "HUMAN_REVIEW": "human-decision",
}

NEXT_STATE = {
    "INTAKE": "ANALYSIS",
    "ANALYSIS": "RISK_REVIEW",
    "RISK_REVIEW": "TEST_DESIGN",
    "TEST_DESIGN": "IMPLEMENTATION",
    "IMPLEMENTATION": "VERIFICATION",
    "VERIFICATION": "HUMAN_REVIEW",
    "HUMAN_REVIEW": "COMPLETE",
}


class FactoryError(Exception):
    """Expected, user-correctable QA Factory error."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FactoryError(f"Required file does not exist: {path}") from exc
    except json.JSONDecodeError as exc:
        raise FactoryError(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise FactoryError(f"Expected a JSON object in {path}")
    return payload


def create_run(
    run_dir: Path,
    *,
    repository: str,
    base_commit: str,
    change_id: str,
    request_text: str,
) -> dict[str, Any]:
    """Create a run and its initial change-request artifact."""
    if run_dir.exists() and any(run_dir.iterdir()):
        raise FactoryError(f"Run directory is not empty: {run_dir}")

    for field_name, value in {
        "repository": repository,
        "base_commit": base_commit,
        "change_id": change_id,
        "request_text": request_text,
    }.items():
        if not value.strip():
            raise FactoryError(f"{field_name} must not be empty")

    timestamp = utc_now()
    run = {
        "schema_version": "1.0",
        "run_id": uuid4().hex[:12],
        "repository": repository,
        "base_commit": base_commit,
        "change_id": change_id,
        "request_text": request_text,
        "status": "in_progress",
        "current_state": "INTAKE",
        "created_at": timestamp,
        "updated_at": timestamp,
        "history": [
            {
                "from": None,
                "to": "INTAKE",
                "at": timestamp,
                "event": "run_created",
            }
        ],
    }
    artifact = {
        "artifact_type": "change-request",
        "schema_version": "1.0",
        "change_id": change_id,
        "repository": repository,
        "base_commit": base_commit,
        "status": "complete",
        "summary": request_text,
        "evidence": [],
        "request_text": request_text,
        "in_scope": [],
        "out_of_scope": [],
    }
    _write_json(run_dir / "run.json", run)
    _write_json(run_dir / "artifacts" / "change-request.json", artifact)
    return run


def load_run(run_dir: Path) -> dict[str, Any]:
    run = _read_json(run_dir / "run.json")
    required = {"run_id", "repository", "base_commit", "change_id", "status", "current_state", "history"}
    missing = required.difference(run)
    if missing:
        raise FactoryError(f"Run manifest is missing fields: {', '.join(sorted(missing))}")
    if run["current_state"] not in STATES:
        raise FactoryError(f"Unknown workflow state: {run['current_state']}")
    return run


def validate_artifact(run_dir: Path, artifact_name: str) -> dict[str, Any]:
    """Validate one known artifact against JSON Schema and its run context."""
    if artifact_name not in set(REQUIRED_ARTIFACTS.values()):
        raise FactoryError(f"Unknown artifact type: {artifact_name}")

    artifact_path = run_dir / "artifacts" / f"{artifact_name}.json"
    artifact = _read_json(artifact_path)
    schema = _read_json(SCHEMA_PATH)
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(artifact), key=lambda error: list(error.path))
    if errors:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
            for error in errors
        )
        raise FactoryError(f"Artifact {artifact_name} failed schema validation: {details}")

    run = load_run(run_dir)
    expected_context = {
        "change_id": run["change_id"],
        "repository": run["repository"],
        "base_commit": run["base_commit"],
        "artifact_type": artifact_name,
    }
    mismatches = [
        f"{key} expected {expected!r}, got {artifact.get(key)!r}"
        for key, expected in expected_context.items()
        if artifact.get(key) != expected
    ]
    if mismatches:
        raise FactoryError("Artifact does not belong to this run: " + "; ".join(mismatches))
    return artifact


def _validate_test_plan_nfr_gate(run_dir: Path, test_plan: dict[str, Any]) -> None:
    """Require each identified NFR to have a source-aligned, measurable planned check."""
    requirements = validate_artifact(run_dir, "requirements-analysis")
    risk_assessment = validate_artifact(run_dir, "risk-assessment")
    nfr_by_id = {item["id"]: item for item in requirements["nfrs"]}
    assessed_nfr_ids = {item["nfr_id"] for item in risk_assessment["nfr_risk_assessments"]}
    if assessed_nfr_ids != set(nfr_by_id):
        raise FactoryError("Gate blocked: NFR risk assessments do not match identified NFRs")

    covered: set[str] = set()
    for scenario in test_plan["scenarios"]:
        scenario_nfrs: set[str] = set()
        for check in scenario["nfr_checks"]:
            nfr_id = check["nfr_id"]
            if nfr_id not in nfr_by_id:
                raise FactoryError(f"Gate blocked: test plan references unknown NFR ID {nfr_id}")
            if nfr_id in scenario_nfrs:
                raise FactoryError(f"Gate blocked: scenario contains duplicate NFR check {nfr_id}")
            scenario_nfrs.add(nfr_id)
            source_nfr = nfr_by_id[nfr_id]
            if check["metric"] != source_nfr["metric"]:
                raise FactoryError(f"Gate blocked: NFR {nfr_id} metric differs from the requirement")
            if check["target"] != source_nfr["target"]:
                raise FactoryError(f"Gate blocked: NFR {nfr_id} target differs from the requirement")
            if not check["measurement_method"].strip():
                raise FactoryError(f"Gate blocked: NFR {nfr_id} has no measurement method")
            covered.add(nfr_id)

    missing = set(nfr_by_id) - covered
    if missing:
        raise FactoryError("Gate blocked: test plan does not cover NFRs: " + ", ".join(sorted(missing)))


def _validate_verification_nfr_gate(run_dir: Path, verification: dict[str, Any]) -> None:
    """Require one passing evidence result for every identified NFR."""
    requirements = validate_artifact(run_dir, "requirements-analysis")
    expected = {item["id"] for item in requirements["nfrs"]}
    seen: set[str] = set()
    for result in verification["nfr_results"]:
        nfr_id = result["nfr_id"]
        if nfr_id not in expected:
            raise FactoryError(f"Gate blocked: verification references unknown NFR ID {nfr_id}")
        if nfr_id in seen:
            raise FactoryError(f"Gate blocked: duplicate NFR verification result {nfr_id}")
        seen.add(nfr_id)
        if result["outcome"] != "pass":
            raise FactoryError(
                f"Gate blocked: NFR {nfr_id} verification outcome must be 'pass', got {result['outcome']!r}"
            )

    missing = expected - seen
    if missing:
        raise FactoryError(
            "Gate blocked: verification is missing NFR results: " + ", ".join(sorted(missing))
        )


def advance(run_dir: Path) -> dict[str, Any]:
    """Advance exactly one state when its required artifact passes all gates."""
    run = load_run(run_dir)
    current = run["current_state"]
    if current not in NEXT_STATE:
        raise FactoryError(f"Run is terminal and cannot advance from {current}")

    artifact_name = REQUIRED_ARTIFACTS[current]
    artifact = validate_artifact(run_dir, artifact_name)

    if artifact["status"] != "complete":
        raise FactoryError(
            f"Gate blocked: {artifact_name}.status must be 'complete', got {artifact['status']!r}"
        )

    if artifact_name == "requirements-analysis":
        if artifact["ambiguities"] or artifact["decision_required"]:
            raise FactoryError("Gate blocked: requirements contain unresolved ambiguities or human decisions")
        assessment_status = artifact["nfr_assessment"]["status"]
        if assessment_status == "needs_clarification":
            raise FactoryError("Gate blocked: NFR assessment needs clarification")
        if assessment_status == "identified" and not artifact["nfrs"]:
            raise FactoryError("Gate blocked: NFR assessment is identified but no NFRs were supplied")
        if assessment_status == "not_applicable" and artifact["nfrs"]:
            raise FactoryError("Gate blocked: NFR assessment is not_applicable but NFRs were supplied")

    if artifact_name == "test-plan":
        _validate_test_plan_nfr_gate(run_dir, artifact)

    if artifact_name == "implementation-report":
        proposal = _read_json(run_dir / "artifacts" / "implementation-proposal.json")
        run_context = load_run(run_dir)
        for field in ("change_id", "repository", "base_commit"):
            if proposal.get(field) != run_context[field]:
                raise FactoryError(f"Gate blocked: implementation proposal {field} does not match the run")
        if proposal.get("artifact_type") != "implementation-proposal" or proposal.get("mode") != "proposal_only":
            raise FactoryError("Gate blocked: a valid proposal-only implementation artifact is required")

    if artifact_name == "verification-report":
        audit = _read_json(run_dir / "artifacts" / "independent-audit.json")
        run_context = load_run(run_dir)
        for field in ("change_id", "repository", "base_commit"):
            if audit.get(field) != run_context[field]:
                raise FactoryError(f"Gate blocked: independent audit {field} does not match the run")
        if audit.get("artifact_type") != "independent-audit" or audit.get("recommendation") != "pass":
            raise FactoryError("Gate blocked: independent auditor recommendation must be 'pass'")
        findings = audit.get("findings", [])
        if any(item.get("severity") in {"critical", "high"} for item in findings):
            raise FactoryError("Gate blocked: independent audit contains critical/high findings")
        import re
        if not re.fullmatch(r"[0-9a-f]{40}", audit.get("audited_commit", "")):
            raise FactoryError("Gate blocked: independent audit is missing a full audited commit SHA")
        for digest_field in ("diff_sha256", "evidence_sha256"):
            if not re.fullmatch(r"[0-9a-f]{64}", audit.get(digest_field, "")):
                raise FactoryError(f"Gate blocked: independent audit has invalid {digest_field}")
        required_evidence = {
            f"sha256:diff:{audit['diff_sha256']}",
            f"sha256:evidence:{audit['evidence_sha256']}",
        }
        if not required_evidence.issubset(set(artifact.get("evidence", []))):
            raise FactoryError("Gate blocked: verification report evidence does not match the audited inputs")
        if artifact["outcome"] != "pass":
            raise FactoryError("Gate blocked: verification outcome must be 'pass'")
        _validate_verification_nfr_gate(run_dir, artifact)

    next_state = NEXT_STATE[current]
    if artifact_name == "human-decision":
        if artifact["decision"] == "reject":
            next_state = "BLOCKED"
            run["status"] = "blocked"
        elif artifact["decision"] != "approve":
            raise FactoryError("Gate blocked: human decision must be 'approve' or 'reject'")
        else:
            run["status"] = "completed"

    timestamp = utc_now()
    run["history"].append(
        {
            "from": current,
            "to": next_state,
            "at": timestamp,
            "event": "gate_passed" if next_state != "BLOCKED" else "human_rejected",
            "artifact": f"artifacts/{artifact_name}.json",
        }
    )
    run["current_state"] = next_state
    run["updated_at"] = timestamp
    _write_json(run_dir / "run.json", run)
    return run


def block_run(run_dir: Path, reason: str) -> dict[str, Any]:
    """Explicitly block a run and preserve the reason in its history."""
    if not reason.strip():
        raise FactoryError("A non-empty block reason is required")
    run = load_run(run_dir)
    if run["current_state"] in ("COMPLETE", "BLOCKED"):
        raise FactoryError(f"Run is terminal and cannot be blocked from {run['current_state']}")
    timestamp = utc_now()
    previous = run["current_state"]
    run["current_state"] = "BLOCKED"
    run["status"] = "blocked"
    run["updated_at"] = timestamp
    run["history"].append(
        {
            "from": previous,
            "to": "BLOCKED",
            "at": timestamp,
            "event": "manually_blocked",
            "reason": reason,
        }
    )
    _write_json(run_dir / "run.json", run)
    return run
