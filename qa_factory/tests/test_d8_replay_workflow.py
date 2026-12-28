from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from qa_factory.engine import advance, create_run, load_run
from qa_factory.implementation_author import author_implementation
from qa_factory.quality_auditor import audit_implementation
from qa_factory.requirements_analyst import analyze_requirements
from qa_factory.risk_analyst import assess_risks
from qa_factory.test_designer import design_tests


REPOSITORY = "andyhorbach/transaction-processing-qa"
BASE_COMMIT = "899982675c49b28fcece4bd58216126152a20c69"
MERGED_COMMIT = "40c6ff072066e913a4d44f583df33fce1a130649"
PR_URL = "https://github.com/andyhorbach/transaction-processing-qa/pull/8"
JAVA_TEST_COMMAND = "./mvnw --batch-mode --no-transfer-progress test"

IMPLEMENTATION_PATHS = (
    "src/main/java/io/github/andyhorbach/txnqa/transaction/IdempotencyService.java",
    "src/main/java/io/github/andyhorbach/txnqa/transaction/TransactionService.java",
    "src/main/java/io/github/andyhorbach/txnqa/transaction/TransactionController.java",
    "src/main/resources/db/migration/V3__idempotency_response_snapshot.sql",
    "src/test/java/io/github/andyhorbach/txnqa/api/IdempotencyTest.java",
)


class D8FixtureProvider:
    """Schema-valid scripted responses; deliberately performs no model or network calls."""

    def __init__(self, source_checkout: Path) -> None:
        self.source_checkout = source_checkout
        self.roles: list[str] = []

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
            assert "Snapshot replay" in input_text
            payload: dict[str, Any] = {
                "summary": "The approved D-8 contract requires immutable creation-response replay, current-state GET reads, and legacy compatibility.",
                "requirements": [
                    {
                        "id": "REQ-001",
                        "statement": "A same-key/same-payload POST retry returns the original transaction-creation response snapshot.",
                        "acceptance_criteria": [
                            "Create a transaction and retain the complete original HTTP 201 response body while its status is PENDING.",
                            "After the transaction advances to COMPLETED, retrying the same POST with the same key and payload returns the original body, including PENDING.",
                            "The replay response carries Idempotency-Replay: true."
                        ],
                        "source_refs": [
                            "docs/api-contract.md §2 — Resolved decisions (D-8)",
                            "docs/api-contract.md §5 — Idempotency semantics"
                        ],
                        "risk_ids": ["R-07", "R-18"]
                    },
                    {
                        "id": "REQ-002",
                        "statement": "The snapshot must not freeze the transaction resource; GET returns its current persisted state.",
                        "acceptance_criteria": [
                            "After lifecycle progression to COMPLETED, GET /transactions/{transactionId} returns COMPLETED even though a repeated creation POST returns the original PENDING snapshot."
                        ],
                        "source_refs": ["docs/api-contract.md §5 — Idempotency semantics"],
                        "risk_ids": ["R-18"]
                    },
                    {
                        "id": "REQ-003",
                        "statement": "A replay must not create another transaction or apply the original balance effect again.",
                        "acceptance_criteria": [
                            "After any number of same-key/same-payload replays, exactly one transaction row exists for the request.",
                            "The account balance reflects the transaction effect exactly once."
                        ],
                        "source_refs": [
                            "docs/api-contract.md §5 — Idempotency semantics",
                            "docs/risk-analysis.md §2.1 — Money integrity"
                        ],
                        "risk_ids": ["R-04", "R-07"]
                    },
                    {
                        "id": "REQ-004",
                        "statement": "A legacy idempotency record without a response snapshot retains the documented current-state replay fallback.",
                        "acceptance_criteria": [
                            "When response_snapshot is NULL for a previously bound key, a retry returns the currently persisted transaction state.",
                            "The system does not fabricate a historical PENDING response for a legacy record."
                        ],
                        "source_refs": ["docs/api-contract.md §5 — Idempotency semantics, Migration compatibility"],
                        "risk_ids": ["R-07", "R-18"]
                    }
                ],
                "nfr_assessment": {
                    "status": "not_applicable",
                    "rationale": "This bounded contract implementation introduces no additional measurable product-level NFR target."
                },
                "nfrs": [],
                "ambiguities": [],
                "decision_required": False
            }

        elif "nfr_risk_assessments" in properties:
            role = "risk"
            payload = {
                "summary": "The change concentrates on idempotency correctness, preventing duplicate money effects, and API/database state consistency.",
                "risks": [
                    {
                        "risk_id": "R-04",
                        "description": "A replay may accidentally create a second transaction or repeat the balance effect.",
                        "impact": "high",
                        "likelihood": "medium",
                        "mitigation": "Persist the response against the unique key binding and assert a single transaction row and single balance effect.",
                        "coverage": "automated"
                    },
                    {
                        "risk_id": "R-07",
                        "description": "A same-key/same-payload retry may create a second transaction or fail to replay the original response.",
                        "impact": "high",
                        "likelihood": "high",
                        "mitigation": "Persist the creation response snapshot and verify exact replay after the transaction advances.",
                        "coverage": "automated"
                    },
                    {
                        "risk_id": "R-18",
                        "description": "The POST replay response may disagree with the documented creation snapshot, or GET may incorrectly return the snapshot rather than current database state.",
                        "impact": "medium",
                        "likelihood": "medium",
                        "mitigation": "Assert POST replay and GET independently against the two distinct contract semantics.",
                        "coverage": "automated"
                    }
                ],
                "nfr_risk_assessments": []
            }

        elif "scenarios" in properties:
            role = "test_design"
            payload = {
                "summary": "Four targeted scenarios cover snapshot replay, current resource reads, exactly-once effects, and legacy compatibility.",
                "scenarios": [
                    {
                        "id": "TC-D8-001",
                        "title": "Replay original PENDING response after completion",
                        "requirement_ids": ["REQ-001"],
                        "risk_ids": ["R-07", "R-18"],
                        "nfr_checks": [],
                        "test_type": "state",
                        "setup": "Create an authenticated account and a transaction using a new idempotency key; retain the complete initial 201 response body.",
                        "action": "Advance the transaction from PENDING through PROCESSING to COMPLETED, then repeat the original POST with the same key and payload.",
                        "expected_result": "The repeated POST returns HTTP 201, the original body including PENDING, and Idempotency-Replay: true."
                    },
                    {
                        "id": "TC-D8-002",
                        "title": "GET reports current transaction state",
                        "requirement_ids": ["REQ-002"],
                        "risk_ids": ["R-18"],
                        "nfr_checks": [],
                        "test_type": "positive",
                        "setup": "Use the transaction created in the snapshot replay scenario after it has reached COMPLETED.",
                        "action": "GET /transactions/{transactionId}.",
                        "expected_result": "The GET response reports COMPLETED and current persisted fields, not the original PENDING snapshot."
                    },
                    {
                        "id": "TC-D8-003",
                        "title": "Replay does not duplicate transaction or balance effect",
                        "requirement_ids": ["REQ-003"],
                        "risk_ids": ["R-04", "R-07"],
                        "nfr_checks": [],
                        "test_type": "end_to_end",
                        "setup": "Record the account balance and transaction count before creating a deposit.",
                        "action": "Create the deposit, complete it, and replay the same POST several times.",
                        "expected_result": "Exactly one transaction row exists and the account balance increases exactly once."
                    },
                    {
                        "id": "TC-D8-004",
                        "title": "Legacy record without snapshot uses current state",
                        "requirement_ids": ["REQ-004"],
                        "risk_ids": ["R-07", "R-18"],
                        "nfr_checks": [],
                        "test_type": "compatibility",
                        "setup": "Create and complete a transaction, then simulate a pre-migration idempotency record by setting response_snapshot to NULL.",
                        "action": "Repeat the original POST with the same key and payload.",
                        "expected_result": "The replay returns the current COMPLETED state and does not invent an unavailable historical PENDING body."
                    }
                ]
            }

        elif "files" in properties:
            role = "implementation"
            traceability = {
                IMPLEMENTATION_PATHS[0]: (["REQ-001", "REQ-004"], ["R-07", "R-18"]),
                IMPLEMENTATION_PATHS[1]: (["REQ-001", "REQ-003", "REQ-004"], ["R-04", "R-07", "R-18"]),
                IMPLEMENTATION_PATHS[2]: (["REQ-001"], ["R-07"]),
                IMPLEMENTATION_PATHS[3]: (["REQ-001", "REQ-004"], ["R-07", "R-18"]),
                IMPLEMENTATION_PATHS[4]: (["REQ-001", "REQ-002", "REQ-003", "REQ-004"], ["R-04", "R-07", "R-18"]),
            }
            files = []
            for path in IMPLEMENTATION_PATHS:
                target = self.source_checkout / path
                if not target.is_file():
                    raise AssertionError(f"Expected merged D-8 implementation file is missing: {path}")
                requirement_ids, risk_ids = traceability[path]
                files.append({
                    "path": path,
                    "operation": "create" if path.endswith("V3__idempotency_response_snapshot.sql") else "update",
                    "content": target.read_text(encoding="utf-8"),
                    "requirement_ids": requirement_ids,
                    "risk_ids": risk_ids,
                    "rationale": "Reconstructs the merged D-8 implementation and its regression coverage from the approved change request."
                })
            payload = {
                "summary": "Reconstruct the D-8 snapshot implementation: immutable JSONB response storage, replay mapping, controller response handling, and API regression coverage.",
                "files": files,
                "limitations": [
                    "This fixture supplies the exact merged PR #8 source contents; the author stage is being exercised through a deterministic provider rather than model-generated code.",
                    "No production source is modified by the Implementation Author itself; the proposal is applied only to an isolated historical worktree by the test harness."
                ]
            }

        elif {"findings", "nfr_results"}.issubset(properties):
            role = "audit"
            command = JAVA_TEST_COMMAND
            payload = {
                "summary": "Scripted retrospective audit fixture: the applied file paths and contents match the proposal, and the supplied CI evidence identifies the successful merged D-8 implementation test run.",
                "outcome": "pass",
                "commands": [command],
                "findings": [],
                "nfr_results": []
            }
        else:
            raise AssertionError(f"Unknown QA Factory provider schema: {sorted(properties)}")

        expected_roles = ["requirements", "risk", "test_design", "implementation", "audit"]
        expected_role = expected_roles[len(self.roles)] if len(self.roles) < len(expected_roles) else "no further calls"
        if role != expected_role:
            raise AssertionError(f"Fixture provider call order mismatch: expected {expected_role}, got {role}")
        self.roles.append(role)
        return json.loads(json.dumps(payload))


def _git(repo_root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def test_qa_factory_runs_real_d8_change_request_end_to_end(tmp_path: Path) -> None:
    source_checkout = Path(__file__).resolve().parents[2]
    available = subprocess.run(
        ["git", "-C", str(source_checkout), "cat-file", "-e", f"{BASE_COMMIT}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if available.returncode != 0:
        pytest.skip("The historical D-8 base commit is unavailable; CI runs this test with full Git history.")

    run_override = os.environ.get("QA_FACTORY_D8_RUN_DIR")
    run_dir = Path(run_override).expanduser().resolve() if run_override else tmp_path / "qa-factory-d8" / "run"
    if run_dir.exists() and any(run_dir.iterdir()):
        raise AssertionError(f"Refusing to overwrite an existing QA Factory run: {run_dir}")
    run_dir.parent.mkdir(parents=True, exist_ok=True)

    workspace = tmp_path / "d8-historical-workspace"
    provider = D8FixtureProvider(source_checkout)
    worktree_added = False

    try:
        subprocess.run(
            ["git", "-C", str(source_checkout), "worktree", "add", "--detach", str(workspace), BASE_COMMIT],
            check=True,
            capture_output=True,
            text=True,
        )
        worktree_added = True

        request_text = (
            "Implement the approved D-8 snapshot replay decision for idempotent transaction creation. "
            "For a newly bound idempotency key, persist the original HTTP 201 response fields and return "
            "the exact creation response body on same-key/same-payload retries, including the original "
            "PENDING status after the transaction advances. GET /transactions/{transactionId} must still "
            "return the current persisted state. Preserve the documented legacy fallback for existing "
            "records whose response_snapshot is NULL. Replays must not create another transaction or "
            "apply a balance effect more than once."
        )
        create_run(
            run_dir,
            repository=REPOSITORY,
            base_commit=BASE_COMMIT,
            change_id="D8-SNAPSHOT-REPLAY-RETROSPECTIVE",
            request_text=request_text,
        )

        advance(run_dir)  # INTAKE -> ANALYSIS
        requirements = analyze_requirements(run_dir, repo_root=workspace, provider=provider)
        assert requirements["decision_required"] is False
        assert requirements["ambiguities"] == []
        advance(run_dir)  # ANALYSIS -> RISK_REVIEW

        risks = assess_risks(run_dir, repo_root=workspace, provider=provider)
        assert {item["risk_id"] for item in risks["risks"]} == {"R-04", "R-07", "R-18"}
        advance(run_dir)  # RISK_REVIEW -> TEST_DESIGN

        plan = design_tests(run_dir, repo_root=workspace, provider=provider)
        assert len(plan["scenarios"]) == 4
        advance(run_dir)  # TEST_DESIGN -> IMPLEMENTATION

        proposal = author_implementation(run_dir, repo_root=workspace, provider=provider)
        proposed_paths = {item["path"] for item in proposal["files"]}
        assert proposed_paths == set(IMPLEMENTATION_PATHS)
        advance(run_dir)  # IMPLEMENTATION -> VERIFICATION

        for item in proposal["files"]:
            target = workspace / item["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(item["content"], encoding="utf-8")

        _git(workspace, "add", "--", *sorted(proposed_paths))
        subprocess.run(
            [
                "git", "-C", str(workspace),
                "-c", "user.name=QA Factory Retrospective",
                "-c", "user.email=qa-factory-retro@example.invalid",
                "commit", "-m", "Reconstruct approved D-8 snapshot replay implementation"
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        audited_sha = _git(workspace, "rev-parse", "HEAD")
        diff = subprocess.run(
            ["git", "-C", str(workspace), "diff", "--no-ext-diff", "--no-renames", BASE_COMMIT, audited_sha],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert diff.strip()

        evidence_dir = run_dir / "evidence"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        diff_file = evidence_dir / "d8-implementation.diff"
        evidence_file = evidence_dir / "ci-evidence.txt"
        diff_file.write_text(diff, encoding="utf-8")
        evidence_file.write_text(
            "RETROSPECTIVE QA FACTORY EVIDENCE — D-8 SNAPSHOT REPLAY\n"
            f"Historical contract base: {BASE_COMMIT}\n"
            f"Reconstructed isolated worktree commit SHA: {audited_sha}\n"
            f"Original merged implementation commit: {MERGED_COMMIT}\n"
            f"Original pull request: {PR_URL}\n"
            f"Verified CI command: {JAVA_TEST_COMMAND}\n"
            "Verified result: GitHub Actions run #121 on the merged implementation completed successfully; "
            "Java API suite reported 74 tests run, 0 failures, 0 errors, BUILD SUCCESS. "
            "Python QA Factory suite reported 62 passed.\n"
            "The five proposed Java/SQL/test files are sourced byte-for-byte from the merged main checkout. "
            "The historical worktree replays those implementation files on top of the pre-implementation "
            "commit where D-8 was already resolved in the API contract.\n"
            "Provider limitation: D8FixtureProvider returns deterministic schema-valid fixtures; it makes "
            "no model calls and no network/API calls. The Auditor PASS is a scripted fixture demonstrating "
            "workflow, traceability, diff, and evidence gates; it is not an independent LLM judgment.\n",
            encoding="utf-8",
        )

        audit = audit_implementation(
            run_dir,
            repo_root=workspace,
            diff_file=diff_file,
            evidence_file=evidence_file,
            commit_sha=audited_sha,
            provider=provider,
        )
        assert audit["recommendation"] == "pass"
        assert audit["audited_commit"] == audited_sha
        assert len(audit["diff_sha256"]) == 64
        assert len(audit["evidence_sha256"]) == 64
        assert provider.roles == ["requirements", "risk", "test_design", "implementation", "audit"]

        advance(run_dir)  # VERIFICATION -> HUMAN_REVIEW
        human_decision = {
            "artifact_type": "human-decision",
            "schema_version": "1.0",
            "change_id": "D8-SNAPSHOT-REPLAY-RETROSPECTIVE",
            "repository": REPOSITORY,
            "base_commit": BASE_COMMIT,
            "status": "complete",
            "summary": "Retrospective approval is evidenced by the repository owner's merge of the original D-8 pull request.",
            "evidence": [
                PR_URL,
                f"Merge commit: {MERGED_COMMIT}",
                "GitHub Actions run #121 succeeded on the merged implementation."
            ],
            "decision": "approve",
            "rationale": "The original PR #8 was merged by the repository owner after the D-8 implementation and its API tests passed. This retrospective record reflects that already-completed human approval; it does not manufacture a new approval.",
            "decision_owner": "andyhorbach — repository owner; approval evidenced by merge of PR #8"
        }
        decision_path = run_dir / "artifacts" / "human-decision.json"
        decision_path.write_text(json.dumps(human_decision, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        final_run = advance(run_dir)  # HUMAN_REVIEW -> COMPLETE

        summary = {
            "mode": "RETROSPECTIVE_REAL_CHANGE_REQUEST_WITH_SCRIPTED_PROVIDER",
            "change_id": "D8-SNAPSHOT-REPLAY-RETROSPECTIVE",
            "repository": REPOSITORY,
            "historical_base_commit": BASE_COMMIT,
            "original_merged_commit": MERGED_COMMIT,
            "reconstructed_workspace_commit": audited_sha,
            "pull_request": PR_URL,
            "provider": "D8FixtureProvider",
            "provider_roles": provider.roles,
            "model_api_calls": 0,
            "network_requests": 0,
            "requirements_count": len(requirements["requirements"]),
            "risk_ids": sorted(item["risk_id"] for item in risks["risks"]),
            "test_scenarios_count": len(plan["scenarios"]),
            "proposed_files": sorted(proposed_paths),
            "audit_recommendation": audit["recommendation"],
            "audit_is_scripted_fixture": True,
            "actual_ci_evidence": {
                "run": 121,
                "result": "success",
                "java_tests": "74 tests run, 0 failures, 0 errors; BUILD SUCCESS",
                "python_tests": "62 passed",
                "command": JAVA_TEST_COMMAND
            },
            "human_decision_evidence": "Original PR #8 was merged by repository owner; recorded retrospectively.",
            "final_state": final_run["current_state"],
            "run_directory": str(run_dir)
        }
        (run_dir / "summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        assert final_run["current_state"] == "COMPLETE"
        assert final_run["status"] == "completed"
        assert load_run(run_dir)["current_state"] == "COMPLETE"

    finally:
        if worktree_added:
            subprocess.run(
                ["git", "-C", str(source_checkout), "worktree", "remove", "--force", str(workspace)],
                check=False,
                capture_output=True,
                text=True,
            )

