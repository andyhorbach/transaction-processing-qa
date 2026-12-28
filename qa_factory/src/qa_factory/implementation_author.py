"""Implementation Author: produces a reviewable patch proposal, never writes source files."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, ValidationError

from qa_factory.engine import FactoryError, _write_json, load_run, validate_artifact
from qa_factory.providers import StructuredProvider

INSTRUCTIONS = """You are the Implementation Author for a financial transaction-processing QA project.
Implement only the approved requirements and test scenarios. The API contract and risk inventory
are authoritative; do not infer expected behaviour from implementation code. Follow resolved D-8
exactly as documented; do not reopen resolved decisions. Preserve accepted risk R-21 / D-11 and
deferred R-20 / D-13. Do not resolve any decision that remains open.
Return complete file contents as a patch proposal; do not claim files were written or tests executed.
Include production code and corresponding automated tests. Every file must be traceable to real
requirement and risk IDs. Do not change build files, CI, contracts, risk inventories, secrets,
configuration, generated files, or unrelated code. For a required database schema change, a new
Flyway migration is allowed only under src/main/resources/db/migration/V<version>__<description>.sql.
Return only JSON matching the schema.
"""

def _schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "minLength": 1},
            "files": {"type": "array", "minItems": 1, "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1},
                    "operation": {"enum": ["create", "update"]},
                    "content": {"type": "string", "minLength": 1},
                    "requirement_ids": {"type": "array", "items": {"type": "string"}},
                    "risk_ids": {"type": "array", "items": {"type": "string"}},
                    "rationale": {"type": "string", "minLength": 1}
                },
                "required": ["path", "operation", "content", "requirement_ids", "risk_ids", "rationale"],
                "additionalProperties": False
            }},
            "limitations": {"type": "array", "items": {"type": "string"}}
        },
        "required": ["summary", "files", "limitations"],
        "additionalProperties": False
    }

_ALLOWED = re.compile(
    r"^(?:src/(?:main|test)/java/[A-Za-z0-9_./-]+\.java|"
    r"src/main/resources/db/migration/V[0-9]+__[A-Za-z0-9_]+\.sql)$"
)
_SECRET_PATTERN = re.compile(
    r"""(?i)(?:api[_-]?key|client[_-]?secret|password|access[_-]?token)\s*[:=]\s*['"][^'"]{8,}['"]|-----BEGIN [A-Z ]*PRIVATE KEY-----"""
)

def _validate_proposal(payload: dict[str, Any], repo_root: Path, requirements: dict[str, Any],
                       risks: dict[str, Any]) -> None:
    requirement_ids = {item["id"] for item in requirements["requirements"]}
    risk_ids = {item["risk_id"] for item in risks["risks"]}
    seen: set[str] = set()
    has_test = False
    has_production = False
    for item in payload["files"]:
        path = item["path"]
        candidate = Path(path)
        if candidate.is_absolute() or ".." in candidate.parts or not _ALLOWED.fullmatch(path):
            raise FactoryError(f"Implementation proposal contains a disallowed path: {path}")
        if path in seen:
            raise FactoryError(f"Implementation proposal contains duplicate path: {path}")
        seen.add(path)
        exists = (repo_root / candidate).is_file()
        if item["operation"] == "create" and exists:
            raise FactoryError(f"Implementation proposal marks an existing file as create: {path}")
        if item["operation"] == "update" and not exists:
            raise FactoryError(f"Implementation proposal marks a missing file as update: {path}")
        unknown_requirements = set(item["requirement_ids"]) - requirement_ids
        unknown_risks = set(item["risk_ids"]) - risk_ids
        if not item["requirement_ids"] or unknown_requirements:
            raise FactoryError(f"File {path} must reference known requirements")
        if not item["risk_ids"] or unknown_risks:
            raise FactoryError(f"File {path} must reference known risks")
        has_test |= path.startswith("src/test/java/")
        has_production |= path.startswith("src/main/java/")
    if not has_test or not has_production:
        raise FactoryError("Proposal must include both production code and automated test files")

def author_implementation(run_dir: Path, *, repo_root: Path,
                          provider: StructuredProvider) -> dict[str, Any]:
    run = load_run(run_dir)
    if run["current_state"] != "IMPLEMENTATION":
        raise FactoryError(f"Implementation Author can run only in IMPLEMENTATION, got {run['current_state']}")
    change = validate_artifact(run_dir, "change-request")
    requirements = validate_artifact(run_dir, "requirements-analysis")
    risks = validate_artifact(run_dir, "risk-assessment")
    plan = validate_artifact(run_dir, "test-plan")
    if requirements["ambiguities"] or requirements["decision_required"]:
        raise FactoryError("Implementation blocked: unresolved requirements decisions")
    if requirements["nfr_assessment"]["status"] == "needs_clarification":
        raise FactoryError("Implementation blocked: NFR assessment needs clarification")
    contract_path = repo_root / "docs" / "api-contract.md"
    risk_path = repo_root / "docs" / "risk-analysis.md"
    if not contract_path.is_file() or not risk_path.is_file():
        raise FactoryError("Implementation requires docs/api-contract.md and docs/risk-analysis.md")
    source_files: list[dict[str, str]] = []
    source_locations = (
        (repo_root / "src" / "main" / "java", "*.java"),
        (repo_root / "src" / "test" / "java", "*.java"),
        (repo_root / "src" / "main" / "resources" / "db" / "migration", "*.sql"),
    )
    for base, pattern in source_locations:
        if base.exists():
            for path in sorted(base.rglob(pattern)):
                relative = path.relative_to(repo_root).as_posix()
                source = path.read_text(encoding="utf-8")
                if _SECRET_PATTERN.search(source):
                    raise FactoryError(f"Potential hard-coded secret detected; refusing to send {relative} to the provider")
                source_files.append({"path": relative, "content": source})
    if sum(len(item["content"]) for item in source_files) > 180_000:
        raise FactoryError("Java and migration source context exceeds the 180,000-character safety limit")
    payload = provider.generate(
        instructions=INSTRUCTIONS,
        input_text=(
            "CHANGE REQUEST:\n" + json.dumps(change, ensure_ascii=False)
            + "\nREQUIREMENTS:\n" + json.dumps(requirements, ensure_ascii=False)
            + "\nRISK ASSESSMENT:\n" + json.dumps(risks, ensure_ascii=False)
            + "\nTEST PLAN:\n" + json.dumps(plan, ensure_ascii=False)
            + "\nAPI CONTRACT:\n" + contract_path.read_text(encoding="utf-8")
            + "\nRISK INVENTORY:\n" + risk_path.read_text(encoding="utf-8")
            + "\nJAVA AND FLYWAY SOURCE INVENTORY:\n" + json.dumps(source_files, ensure_ascii=False)
        ),
        schema=_schema(),
    )
    try:
        Draft202012Validator(_schema()).validate(payload)
    except ValidationError as exc:
        raise FactoryError(f"Implementation Author output failed schema validation: {exc.message}") from exc
    _validate_proposal(payload, repo_root, requirements, risks)
    proposal = {
        "artifact_type": "implementation-proposal",
        "schema_version": "1.0",
        "change_id": run["change_id"],
        "repository": run["repository"],
        "base_commit": run["base_commit"],
        "summary": payload["summary"],
        "files": payload["files"],
        "limitations": payload["limitations"],
        "mode": "proposal_only",
    }
    _write_json(run_dir / "artifacts" / "implementation-proposal.json", proposal)
    report = {
        "artifact_type": "implementation-report",
        "schema_version": "1.0",
        "change_id": run["change_id"],
        "repository": run["repository"],
        "base_commit": run["base_commit"],
        "status": "complete",
        "summary": "Implementation proposal generated; no repository files were modified.",
        "evidence": ["artifacts/test-plan.json", "artifacts/implementation-proposal.json"],
        "changed_files": [item["path"] for item in payload["files"]],
        "commands": [],
        "limitations": payload["limitations"] + ["Proposal only: changes have not been applied or executed."],
    }
    _write_json(run_dir / "artifacts" / "implementation-report.json", report)
    return proposal
