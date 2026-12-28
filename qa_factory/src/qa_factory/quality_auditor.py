"""Independent Quality Auditor: evaluates an applied diff and raw verification evidence."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from qa_factory.engine import FactoryError, _write_json, load_run, validate_artifact
from qa_factory.providers import StructuredProvider

INSTRUCTIONS = """You are the Independent Quality Auditor. You did not author the implementation.
Independently inspect the original request, approved requirements, risk assessment, test plan,
author proposal, complete applied diff, and raw CI/test evidence, including any narrowly scoped Flyway migration. Treat the API contract and risk
inventory as authoritative; never infer expected behaviour from implementation code.
Check requirement and risk traceability, test-oracle independence, negative/boundary/state/
concurrency coverage, NFR measurement evidence, migration safety, regressions, scope creep, weakened/deleted tests,
and consistency between the diff and the proposal. Missing or ambiguous evidence is not a pass.
Do not edit files, suggest that you ran commands, or approve work based only on the author's summary.
Return outcome=fail for any critical/high finding. Return only JSON matching the schema.
"""

def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "minLength": 1},
            "outcome": {"enum": ["pass", "fail"]},
            "commands": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "findings": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "severity": {"enum": ["critical", "high", "medium", "low"]},
                    "description": {"type": "string", "minLength": 1},
                    "evidence": {"type": "string", "minLength": 1}
                },
                "required": ["severity", "description", "evidence"],
                "additionalProperties": False
            }},
            "nfr_results": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "nfr_id": {"type": "string", "pattern": "^NFR-[0-9]{3}$"},
                    "outcome": {"enum": ["pass", "fail", "not_run"]},
                    "evidence": {"type": "string", "minLength": 1}
                },
                "required": ["nfr_id", "outcome", "evidence"],
                "additionalProperties": False
            }}
        },
        "required": ["summary", "outcome", "commands", "findings", "nfr_results"],
        "additionalProperties": False
    }

def _validate_checkout(repo_root: Path, commit_sha: str) -> tuple[str, str]:
    root = repo_root.resolve()
    try:
        actual_sha = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise FactoryError(f"Unable to identify the audited Git checkout: {exc}") from exc
    if actual_sha != commit_sha:
        raise FactoryError(f"Audited commit mismatch: checkout is {actual_sha}, requested {commit_sha}")
    contract_path = root / "docs" / "api-contract.md"
    risk_path = root / "docs" / "risk-analysis.md"
    if not contract_path.is_file() or not risk_path.is_file():
        raise FactoryError("Auditor requires docs/api-contract.md and docs/risk-analysis.md")
    return contract_path.read_text(encoding="utf-8"), risk_path.read_text(encoding="utf-8")


def _validate_applied_files(proposal: dict[str, Any], repo_root: Path) -> None:
    root = repo_root.resolve()
    allowed = re.compile(
        r"^(?:src/(?:main|test)/java/[A-Za-z0-9_./-]+\.java|"
        r"src/main/resources/db/migration/V[0-9]+__[A-Za-z0-9_]+\.sql)$"
    )
    for item in proposal.get("files", []):
        relative = item.get("path", "")
        candidate = Path(relative)
        if candidate.is_absolute() or ".." in candidate.parts or not allowed.fullmatch(relative):
            raise FactoryError(f"Auditor rejected a disallowed proposal path: {relative}")
        actual_path = (root / candidate).resolve()
        if root not in actual_path.parents or not actual_path.is_file():
            raise FactoryError(f"Applied implementation file is missing or outside the checkout: {relative}")
        actual_content = actual_path.read_text(encoding="utf-8")
        if actual_content != item.get("content"):
            raise FactoryError(f"Applied file content differs from the author proposal: {relative}")


def audit_implementation(run_dir: Path, *, repo_root: Path, diff_file: Path, evidence_file: Path,
                         commit_sha: str, provider: StructuredProvider) -> dict[str, Any]:
    run = load_run(run_dir)
    if run["current_state"] != "VERIFICATION":
        raise FactoryError(f"Independent Auditor can run only in VERIFICATION, got {run['current_state']}")
    change = validate_artifact(run_dir, "change-request")
    requirements = validate_artifact(run_dir, "requirements-analysis")
    risks = validate_artifact(run_dir, "risk-assessment")
    plan = validate_artifact(run_dir, "test-plan")
    validate_artifact(run_dir, "implementation-report")
    proposal_path = run_dir / "artifacts" / "implementation-proposal.json"
    try:
        proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FactoryError(f"Implementation proposal is missing or invalid: {exc}") from exc
    for field in ("change_id", "repository", "base_commit"):
        if proposal.get(field) != run[field]:
            raise FactoryError(f"Implementation proposal {field} does not match this run")
    if proposal.get("mode") != "proposal_only":
        raise FactoryError("Auditor requires a proposal-only implementation artifact")
    if not diff_file.is_file() or not evidence_file.is_file():
        raise FactoryError("Auditor requires both an applied diff file and raw test evidence file")
    diff = diff_file.read_text(encoding="utf-8")
    evidence = evidence_file.read_text(encoding="utf-8")
    if not diff.strip() or not evidence.strip():
        raise FactoryError("Auditor refuses empty diff or test evidence")
    if commit_sha not in evidence:
        raise FactoryError("Raw test evidence must explicitly identify the audited commit SHA")
    if not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        raise FactoryError("Audited commit must be a full 40-character Git SHA")
    contract, risk_inventory = _validate_checkout(repo_root, commit_sha)
    _validate_applied_files(proposal, repo_root)
    proposed_paths = {item["path"] for item in proposal.get("files", [])}
    diff_paths = set(re.findall(r"^\x2b\x2b\x2b b/(.+)$", diff, flags=re.MULTILINE))
    if not diff_paths or diff_paths != proposed_paths:
        raise FactoryError("Applied diff paths must exactly match the Implementation Author proposal")
    diff_sha = hashlib.sha256(diff.encode("utf-8")).hexdigest()
    evidence_sha = hashlib.sha256(evidence.encode("utf-8")).hexdigest()
    payload = provider.generate(
        instructions=INSTRUCTIONS,
        input_text=(
            "ORIGINAL CHANGE REQUEST:\n" + json.dumps(change, ensure_ascii=False)
            + "\nAPPROVED REQUIREMENTS:\n" + json.dumps(requirements, ensure_ascii=False)
            + "\nRISK ASSESSMENT:\n" + json.dumps(risks, ensure_ascii=False)
            + "\nTEST PLAN:\n" + json.dumps(plan, ensure_ascii=False)
            + "\nAUTHORITATIVE API CONTRACT:\n" + contract
            + "\nAUTHORITATIVE RISK INVENTORY:\n" + risk_inventory
            + "\nIMPLEMENTATION PROPOSAL:\n" + json.dumps(proposal, ensure_ascii=False)
            + "\nAPPLIED DIFF (inspect directly):\n" + diff
            + "\nRAW TEST/CI EVIDENCE (inspect directly):\n" + evidence
        ),
        schema=_schema(),
    )
    try:
        Draft202012Validator(_schema()).validate(payload)
    except ValidationError as exc:
        raise FactoryError(f"Independent Auditor output failed schema validation: {exc.message}") from exc
    if not payload["commands"]:
        raise FactoryError("Auditor must cite at least one command from the supplied raw test evidence")
    uncited_commands = [command for command in payload["commands"] if command not in evidence]
    if uncited_commands:
        raise FactoryError("Auditor cited commands that do not appear in the supplied raw test evidence")
    expected_nfrs = {item["id"] for item in requirements["nfrs"]}
    result_ids = [item["nfr_id"] for item in payload["nfr_results"]]
    if len(result_ids) != len(set(result_ids)) or set(result_ids) != expected_nfrs:
        raise FactoryError("Auditor NFR results must contain exactly one result per identified NFR")
    if any(item["outcome"] != "pass" for item in payload["nfr_results"]):
        payload["outcome"] = "fail"
    if any(item["severity"] in {"critical", "high"} for item in payload["findings"]):
        payload["outcome"] = "fail"
    audit = {
        "artifact_type": "independent-audit",
        "schema_version": "1.0",
        "change_id": run["change_id"],
        "repository": run["repository"],
        "base_commit": run["base_commit"],
        "recommendation": payload["outcome"],
        "audited_commit": commit_sha,
        "summary": payload["summary"],
        "diff_sha256": diff_sha,
        "evidence_sha256": evidence_sha,
        "findings": payload["findings"],
        "auditor_commands": payload["commands"],
        "evidence_files": [str(diff_file), str(evidence_file)],
    }
    _write_json(run_dir / "artifacts" / "independent-audit.json", audit)
    report = {
        "artifact_type": "verification-report",
        "schema_version": "1.0",
        "change_id": run["change_id"],
        "repository": run["repository"],
        "base_commit": run["base_commit"],
        "status": "complete",
        "summary": payload["summary"],
        "evidence": [
            "artifacts/implementation-proposal.json",
            "artifacts/independent-audit.json",
            f"sha256:diff:{diff_sha}",
            f"sha256:evidence:{evidence_sha}",
        ],
        "outcome": payload["outcome"],
        "commands": payload["commands"],
        "findings": payload["findings"],
        "nfr_results": payload["nfr_results"],
    }
    _write_json(run_dir / "artifacts" / "verification-report.json", report)
    return audit
