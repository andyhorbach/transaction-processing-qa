"""Deterministic, isolated end-to-end demo for every QA Factory workflow role.

The demo uses scripted StructuredProvider responses and a synthetic local Git
repository. It never instantiates the OpenAI provider and never runs product
Java tests. Its purpose is to exercise artifact validation, orchestration
gates, proposal/diff binding, audit evidence binding, and human-review flow.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

from qa_factory.engine import (
    FactoryError,
    advance,
    block_run,
    create_run,
    load_run,
)
from qa_factory.implementation_author import author_implementation
from qa_factory.providers import StructuredProvider
from qa_factory.quality_auditor import audit_implementation
from qa_factory.requirements_analyst import analyze_requirements
from qa_factory.risk_analyst import assess_risks
from qa_factory.test_designer import design_tests


DEMO_REQUEST = (
    "Add an explicit boundary validation that rejects transaction amounts below "
    "0.01 with HTTP 400 VALIDATION_ERROR. Preserve the existing string-only "
    "monetary transport contract and do not change transaction lifecycle behaviour."
)

PRODUCTION_CONTENT = """package demo;

import java.math.BigDecimal;

public final class TransactionAmountValidator {
    private static final BigDecimal MINIMUM_AMOUNT = new BigDecimal("0.01");

    public boolean isValid(String amount) {
        if (amount == null || !amount.matches("(0|[1-9]\\\\d*)\\\\.\\\\d{2}")) {
            return false;
        }
        try {
            return new BigDecimal(amount).compareTo(MINIMUM_AMOUNT) >= 0;
        } catch (NumberFormatException exception) {
            return false;
        }
    }
}
"""

TEST_CONTENT = """package demo;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;

class TransactionAmountValidatorTest {
    private final TransactionAmountValidator validator = new TransactionAmountValidator();

    @Test
    void rejectsZeroAmount() {
        assertFalse(validator.isValid("0.00"));
    }

    @Test
    void acceptsMinimumSupportedAmount() {
        assertTrue(validator.isValid("0.01"));
    }
}
"""


class DemoProvider:
    """Five scripted agent responses; deliberately contains no HTTP client."""

    _ROLE_ORDER = ("requirements", "risk", "test_design", "implementation", "audit")

    def __init__(self, *, audit_outcome: str, invocation: str) -> None:
        if audit_outcome not in {"pass", "fail"}:
            raise ValueError("audit_outcome must be 'pass' or 'fail'")
        self.audit_outcome = audit_outcome
        self.invocation = invocation
        self.calls: list[str] = []

    def generate(
        self,
        *,
        instructions: str,
        input_text: str,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        properties = set(schema.get("properties", {}))
        if {"requirements", "nfr_assessment", "nfrs"}.issubset(properties):
            role = "requirements"
            payload: dict[str, Any] = {
                "summary": "The minimum monetary amount is an explicit validation boundary.",
                "requirements": [{
                    "id": "REQ-001",
                    "statement": "Reject monetary amounts below the contract minimum of 0.01.",
                    "acceptance_criteria": [
                        'An amount of "0.00" returns HTTP 400 with error code VALIDATION_ERROR.',
                        "The amount remains a decimal JSON string and is not coerced through binary floating point.",
                    ],
                    "source_refs": ["API Contract §1 Conventions", "change-request.json"],
                    "risk_ids": ["R-12"],
                }],
                "nfr_assessment": {
                    "status": "not_applicable",
                    "rationale": "This narrowly scoped functional boundary change introduces no additional product-level NFR target.",
                },
                "nfrs": [],
                "ambiguities": [],
                "decision_required": False,
            }
        elif "nfr_risk_assessments" in properties:
            role = "risk"
            payload = {
                "summary": "R-12 is the relevant monetary precision and boundary risk.",
                "risks": [{
                    "risk_id": "R-12",
                    "description": "The minimum amount boundary must remain consistent with the API and database monetary scale.",
                    "impact": "medium",
                    "likelihood": "medium",
                    "mitigation": "Use decimal-string parsing and an explicit BigDecimal lower-bound comparison.",
                    "coverage": "automated",
                }],
                "nfr_risk_assessments": [],
            }
        elif "scenarios" in properties:
            role = "test_design"
            payload = {
                "summary": "Negative and lower-bound scenarios cover the requested amount boundary.",
                "scenarios": [
                    {
                        "id": "TC-001",
                        "title": "Reject zero amount",
                        "requirement_ids": ["REQ-001"],
                        "risk_ids": ["R-12"],
                        "nfr_checks": [],
                        "test_type": "negative",
                        "setup": "Use an authenticated synthetic account.",
                        "action": 'Submit a transaction with amount "0.00".',
                        "expected_result": "HTTP 400 with error code VALIDATION_ERROR; no transaction is accepted.",
                    },
                    {
                        "id": "TC-002",
                        "title": "Accept minimum amount",
                        "requirement_ids": ["REQ-001"],
                        "risk_ids": ["R-12"],
                        "nfr_checks": [],
                        "test_type": "boundary",
                        "setup": "Use an authenticated synthetic account.",
                        "action": 'Submit a transaction with amount "0.01".',
                        "expected_result": "The minimum contract-supported decimal amount passes amount validation.",
                    },
                ],
            }
        elif "files" in properties:
            role = "implementation"
            payload = {
                "summary": "Add explicit decimal-string lower-bound validation with focused Java tests.",
                "files": [
                    {
                        "path": "src/main/java/demo/TransactionAmountValidator.java",
                        "operation": "update",
                        "content": PRODUCTION_CONTENT,
                        "requirement_ids": ["REQ-001"],
                        "risk_ids": ["R-12"],
                        "rationale": "Enforces the documented minimum amount without binary floating-point conversion.",
                    },
                    {
                        "path": "src/test/java/demo/TransactionAmountValidatorTest.java",
                        "operation": "create",
                        "content": TEST_CONTENT,
                        "requirement_ids": ["REQ-001"],
                        "risk_ids": ["R-12"],
                        "rationale": "Covers the rejected zero-value boundary and the accepted minimum value.",
                    },
                ],
                "limitations": [
                    "Synthetic proposal for exercising the QA Factory workflow only.",
                    "The demo does not compile or execute these Java files.",
                ],
            }
        elif "findings" in properties and "nfr_results" in properties:
            role = "audit"
            if self.audit_outcome == "pass":
                payload = {
                    "summary": "The synthetic proposal, applied diff, commit identity, and fixture evidence are consistently bound.",
                    "outcome": "pass",
                    "commands": [self.invocation],
                    "findings": [],
                    "nfr_results": [],
                }
            else:
                payload = {
                    "summary": "A scripted critical finding demonstrates fail-closed verification gating.",
                    "outcome": "fail",
                    "commands": [self.invocation],
                    "findings": [{
                        "severity": "critical",
                        "description": "Scripted demo finding: the fixture represents a regression in the minimum-amount rejection path.",
                        "evidence": "This finding is preconfigured by the demo and is not a discovered defect in the product repository.",
                    }],
                    "nfr_results": [],
                }
        else:
            raise FactoryError("DemoProvider received an unknown agent response schema")

        expected_index = len(self.calls)
        if expected_index >= len(self._ROLE_ORDER) or role != self._ROLE_ORDER[expected_index]:
            expected = self._ROLE_ORDER[expected_index] if expected_index < len(self._ROLE_ORDER) else "no further calls"
            raise FactoryError(
                f"DemoProvider role order violation: expected {expected}, got {role}"
            )
        self.calls.append(role)
        return json.loads(json.dumps(payload))


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise FactoryError(f"Local demo Git command failed: {detail.strip()}") from exc


def _create_demo_repository(repo_root: Path, source_root: Path) -> str:
    """Copy only authoritative docs and a tiny synthetic Java fixture into a local Git repo."""
    for relative in ("docs/api-contract.md", "docs/risk-analysis.md"):
        source = source_root / relative
        if not source.is_file():
            raise FactoryError(f"Demo requires source document {source}")
        destination = repo_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)

    source_file = repo_root / "src/main/java/demo/TransactionAmountValidator.java"
    source_file.parent.mkdir(parents=True, exist_ok=True)
    source_file.write_text(
        "package demo;\n\n"
        "public final class TransactionAmountValidator {\n"
        "    public boolean isValid(String amount) { return true; }\n"
        "}\n",
        encoding="utf-8",
    )

    _git(repo_root, "init", "-q")
    _git(repo_root, "config", "user.name", "QA Factory Demo")
    _git(repo_root, "config", "user.email", "qa-factory-demo@example.invalid")
    _git(repo_root, "add", "docs", "src/main/java/demo/TransactionAmountValidator.java")
    _git(repo_root, "commit", "-q", "-m", "Create isolated QA Factory demo fixture")
    base_sha = _git(repo_root, "rev-parse", "HEAD").stdout.strip()
    if len(base_sha) != 40:
        raise FactoryError("Git did not return a full SHA for the demo fixture baseline")
    return base_sha


def _run_scenario(
    *,
    output_root: Path,
    source_root: Path,
    name: str,
    change_id: str,
    audit_outcome: str,
    invocation: str,
) -> dict[str, Any]:
    scenario_dir = output_root / name
    run_dir = scenario_dir / "run"
    repo_root = output_root / "workspaces" / name
    base_sha = _create_demo_repository(repo_root, source_root)

    create_run(
        run_dir,
        repository="demo/transaction-processing-qa",
        base_commit=base_sha,
        change_id=change_id,
        request_text=DEMO_REQUEST,
    )
    provider = DemoProvider(audit_outcome=audit_outcome, invocation=invocation)

    # Exercise the same state transitions and artifact gates used by normal runs.
    advance(run_dir)  # INTAKE -> ANALYSIS
    analyze_requirements(run_dir, repo_root=repo_root, provider=provider)
    advance(run_dir)  # ANALYSIS -> RISK_REVIEW
    assess_risks(run_dir, repo_root=repo_root, provider=provider)
    advance(run_dir)  # RISK_REVIEW -> TEST_DESIGN
    design_tests(run_dir, repo_root=repo_root, provider=provider)
    advance(run_dir)  # TEST_DESIGN -> IMPLEMENTATION
    proposal = author_implementation(run_dir, repo_root=repo_root, provider=provider)
    advance(run_dir)  # IMPLEMENTATION -> VERIFICATION

    # Apply the proposal only inside this synthetic repository, never to the user's checkout.
    for item in proposal["files"]:
        target = repo_root / item["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if item["operation"] == "create" and target.exists():
            raise FactoryError(f"Demo proposal unexpectedly targets an existing file: {item['path']}")
        if item["operation"] == "update" and not target.is_file():
            raise FactoryError(f"Demo proposal expects a missing update target: {item['path']}")
        target.write_text(item["content"], encoding="utf-8")

    proposed_paths = [item["path"] for item in proposal["files"]]
    _git(repo_root, "add", *proposed_paths)
    _git(repo_root, "commit", "-q", "-m", f"Apply synthetic proposal for {change_id}")
    audited_sha = _git(repo_root, "rev-parse", "HEAD").stdout.strip()
    diff = _git(repo_root, "diff", "--no-ext-diff", "--no-renames", base_sha, audited_sha).stdout
    if not diff.strip():
        raise FactoryError("Demo generated an empty applied diff")

    evidence_dir = run_dir / "demo-evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    diff_file = evidence_dir / "applied.diff"
    evidence_file = evidence_dir / "raw-evidence.txt"
    diff_file.write_text(diff, encoding="utf-8")
    evidence_file.write_text(
        "QA FACTORY DETERMINISTIC DEMO — SYNTHETIC FIXTURE EVIDENCE\n"
        f"Scenario: {name}\n"
        f"Command executed: {invocation}\n"
        f"Audited commit SHA: {audited_sha}\n"
        "Provider: DemoProvider (scripted StructuredProvider responses)\n"
        "Network/API calls: none\n"
        "Java compilation: NOT RUN\n"
        "Product Java tests: NOT RUN\n"
        "Scope of checks: artifact schemas, run context, state gates, proposal paths, "
        "applied file content, diff path equality, audited commit identity, and evidence binding.\n"
        "This file is intentionally synthetic evidence for exercising the orchestration; "
        "it is not evidence that the proposed Java code passed product tests.\n",
        encoding="utf-8",
    )

    audit = audit_implementation(
        run_dir,
        repo_root=repo_root,
        diff_file=diff_file,
        evidence_file=evidence_file,
        commit_sha=audited_sha,
        provider=provider,
    )
    if provider.calls != list(DemoProvider._ROLE_ORDER):
        raise FactoryError(f"Demo did not invoke every fake agent exactly once: {provider.calls}")

    if audit_outcome == "pass":
        advance(run_dir)  # VERIFICATION -> HUMAN_REVIEW
        human_decision = {
            "artifact_type": "human-decision",
            "schema_version": "1.0",
            "change_id": change_id,
            "repository": "demo/transaction-processing-qa",
            "base_commit": base_sha,
            "status": "complete",
            "summary": "DEMO ONLY: a scripted approval fixture exercises the COMPLETE transition.",
            "evidence": ["DEMO_ONLY: this is not a real human review or approval."],
            "decision": "approve",
            "rationale": "Synthetic fixture only; no real person reviewed or approved this proposal.",
            "decision_owner": "DEMO_FIXTURE_NOT_A_HUMAN",
        }
        (run_dir / "artifacts" / "human-decision.json").write_text(
            json.dumps(human_decision, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        final_run = advance(run_dir)  # HUMAN_REVIEW -> COMPLETE
    else:
        try:
            advance(run_dir)  # Expected to fail closed at the independent-audit gate.
        except FactoryError as exc:
            final_run = block_run(
                run_dir,
                "Scripted critical-finding demonstration; verification gate refused progression: "
                + str(exc),
            )
        else:
            raise FactoryError("Negative demo failed: a scripted critical finding passed verification")

    expected_state = "COMPLETE" if audit_outcome == "pass" else "BLOCKED"
    if final_run["current_state"] != expected_state:
        raise FactoryError(
            f"Demo scenario {name} ended in {final_run['current_state']}, expected {expected_state}"
        )

    return {
        "scenario": name,
        "change_id": change_id,
        "run_directory": str(run_dir),
        "workspace": str(repo_root),
        "final_state": final_run["current_state"],
        "run_status": final_run["status"],
        "audit_recommendation": audit["recommendation"],
        "finding_severities": [item["severity"] for item in audit["findings"]],
        "fake_provider_roles": provider.calls,
        "openai_api_calls": 0,
    }


def run_demo(
    run_dir: Path,
    *,
    repo_root: Path,
    invocation: str = "qa-factory demo",
) -> dict[str, Any]:
    """Run success and fail-closed scenarios without OpenAI or network access."""
    output_root = Path(run_dir).expanduser().resolve()
    source_root = Path(repo_root).expanduser().resolve()
    if output_root.exists() and any(output_root.iterdir()):
        raise FactoryError(
            f"Demo output directory is not empty: {output_root}. Choose a new directory or remove the old demo output."
        )
    for relative in ("docs/api-contract.md", "docs/risk-analysis.md"):
        if not (source_root / relative).is_file():
            raise FactoryError(f"Run the demo from the project checkout or pass --repo-root; missing {relative}")

    output_root.mkdir(parents=True, exist_ok=True)

    # A network attempt through the existing OpenAI adapter would fail immediately.
    with patch(
        "qa_factory.providers.urlopen",
        side_effect=AssertionError("The deterministic demo must never make an HTTP request"),
    ) as network_guard:
        success = _run_scenario(
            output_root=output_root,
            source_root=source_root,
            name="success",
            change_id="DEMO-SUCCESS",
            audit_outcome="pass",
            invocation=invocation,
        )
        blocked = _run_scenario(
            output_root=output_root,
            source_root=source_root,
            name="critical-finding",
            change_id="DEMO-BLOCKED",
            audit_outcome="fail",
            invocation=invocation,
        )
        if network_guard.call_count:
            raise FactoryError("Demo unexpectedly attempted an HTTP request")

    summary = {
        "mode": "DEMO_ONLY",
        "provider": "DemoProvider",
        "openai_api_calls": 0,
        "network_requests": 0,
        "product_java_compilation_executed": False,
        "product_java_tests_executed": False,
        "scenarios": [success, blocked],
        "limitations": [
            "All agent responses are deterministic fixtures; no model evaluates the change.",
            "The critical finding is scripted to demonstrate fail-closed gating; it is not discovered by an independent reasoning model.",
            "Generated Java files are applied only in isolated demo workspaces and are not compiled or executed.",
            "The COMPLETE transition uses an explicit DEMO-only approval fixture, not a real human approval.",
        ],
    }
    summary_path = output_root / "demo-summary.json"
    summary_path.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    summary["summary_file"] = str(summary_path)
    return summary
