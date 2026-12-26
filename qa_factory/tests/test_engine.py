import json
from pathlib import Path

import pytest

from qa_factory.engine import FactoryError, advance, block_run, create_run, load_run, validate_artifact


REPOSITORY = "andyhorbach/transaction-processing-qa"
BASE_COMMIT = "abcdef0123456789"
CHANGE_ID = "CHANGE-001"


def make_run(tmp_path: Path) -> Path:
    run_dir = tmp_path / "run"
    create_run(
        run_dir,
        repository=REPOSITORY,
        base_commit=BASE_COMMIT,
        change_id=CHANGE_ID,
        request_text="Add an example transaction validation rule.",
    )
    return run_dir


def artifact(artifact_type: str, **fields: object) -> dict:
    return {
        "artifact_type": artifact_type,
        "schema_version": "1.0",
        "change_id": CHANGE_ID,
        "repository": REPOSITORY,
        "base_commit": BASE_COMMIT,
        "status": "complete",
        "summary": f"Fixture for {artifact_type}",
        "evidence": [],
        **fields,
    }


def write_artifact(run_dir: Path, name: str, payload: dict) -> None:
    if name == "implementation-report":
        proposal = {
            "artifact_type": "implementation-proposal",
            "schema_version": "1.0",
            "change_id": CHANGE_ID,
            "repository": REPOSITORY,
            "base_commit": BASE_COMMIT,
            "mode": "proposal_only",
            "summary": "Test fixture proposal",
            "files": [],
            "limitations": [],
        }
        (run_dir / "artifacts" / "implementation-proposal.json").write_text(
            json.dumps(proposal), encoding="utf-8"
        )
    if name == "verification-report":
        diff_sha = "a" * 64
        evidence_sha = "b" * 64
        audit = {
            "artifact_type": "independent-audit",
            "schema_version": "1.0",
            "change_id": CHANGE_ID,
            "repository": REPOSITORY,
            "base_commit": BASE_COMMIT,
            "recommendation": "pass",
            "audited_commit": "c" * 40,
            "diff_sha256": diff_sha,
            "evidence_sha256": evidence_sha,
            "findings": [],
        }
        (run_dir / "artifacts" / "independent-audit.json").write_text(
            json.dumps(audit), encoding="utf-8"
        )
        payload["evidence"] = [
            *payload.get("evidence", []),
            f"sha256:diff:{diff_sha}",
            f"sha256:evidence:{evidence_sha}",
        ]
    path = run_dir / "artifacts" / f"{name}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")


def requirements_fields(*, with_nfr=False):
    nfr = {
        "id": "NFR-001",
        "category": "performance",
        "statement": "The API meets its latency objective.",
        "metric": "p95 response time at 100 requests per second",
        "target": "below 250 ms",
        "acceptance_criteria": ["p95 remains below 250 ms at 100 requests per second."],
        "priority": "P1",
        "source_refs": ["change-request.json §request_text"],
        "risk_ids": [],
    }
    return {
        "requirements": [{
            "id": "REQ-1",
            "statement": "A valid transaction is accepted.",
            "acceptance_criteria": ["The API returns 201."],
        }],
        "nfr_assessment": {
            "status": "identified" if with_nfr else "not_applicable",
            "rationale": "A performance NFR applies." if with_nfr else "No change-specific NFR applies.",
        },
        "nfrs": [nfr] if with_nfr else [],
        "ambiguities": [],
        "decision_required": False,
    }


def nfr_risk_assessment():
    return {
        "nfr_id": "NFR-001",
        "failure_mode": "The API exceeds its latency objective under the specified load.",
        "impact": "high",
        "likelihood": "medium",
        "risk_score": 6,
        "risk_level": "high",
        "mitigation": "Run a controlled load test.",
        "related_risk_ids": [],
        "validation_approach": "automated",
    }


def nfr_check():
    return {
        "nfr_id": "NFR-001",
        "metric": "p95 response time at 100 requests per second",
        "target": "below 250 ms",
        "measurement_method": "Five-minute load test at 100 requests per second; compare p95 to target.",
    }


def complete_to_human_review(run_dir: Path) -> None:
    write_artifact(run_dir, "requirements-analysis", artifact(
        "requirements-analysis", **requirements_fields()
    ))
    advance(run_dir)
    write_artifact(run_dir, "risk-assessment", artifact(
        "risk-assessment", risks=[], nfr_risk_assessments=[]
    ))
    advance(run_dir)
    write_artifact(run_dir, "test-plan", artifact(
        "test-plan",
        scenarios=[{"id": "TC-1", "title": "Valid transaction", "requirement_ids": ["REQ-1"],
                    "risk_ids": [], "nfr_checks": [], "test_type": "positive", "setup": "Account exists",
                    "action": "Submit a valid transaction", "expected_result": "API returns 201"}],
    ))
    advance(run_dir)
    write_artifact(run_dir, "implementation-report", artifact(
        "implementation-report", changed_files=[], commands=[], limitations=[]
    ))
    advance(run_dir)
    write_artifact(run_dir, "verification-report", artifact(
        "verification-report", outcome="pass", commands=["python -m pytest"], findings=[],
        nfr_results=[],
    ))
    advance(run_dir)


def make_run_at_test_design_with_nfr(tmp_path: Path) -> Path:
    run_dir = make_run(tmp_path)
    advance(run_dir)
    write_artifact(run_dir, "requirements-analysis", artifact(
        "requirements-analysis", **requirements_fields(with_nfr=True)
    ))
    advance(run_dir)
    write_artifact(run_dir, "risk-assessment", artifact(
        "risk-assessment", risks=[], nfr_risk_assessments=[nfr_risk_assessment()]
    ))
    advance(run_dir)
    return run_dir


def advance_nfr_run_to_verification(run_dir: Path) -> None:
    write_artifact(run_dir, "test-plan", artifact(
        "test-plan",
        scenarios=[{
            "id": "TC-NFR-1", "title": "Measure p95 latency", "requirement_ids": ["REQ-1"],
            "risk_ids": [], "nfr_checks": [nfr_check()], "test_type": "performance",
            "setup": "Controlled environment and stable test data.",
            "action": "Run a five-minute load test at 100 requests per second.",
            "expected_result": "Measured p95 response time is below 250 ms.",
        }],
    ))
    advance(run_dir)
    write_artifact(run_dir, "implementation-report", artifact(
        "implementation-report", changed_files=[], commands=[], limitations=[]
    ))
    advance(run_dir)


def test_create_run_starts_at_intake_and_creates_change_request(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    run = load_run(run_dir)

    assert run["current_state"] == "INTAKE"
    assert run["status"] == "in_progress"
    assert (run_dir / "artifacts" / "change-request.json").exists()
    assert validate_artifact(run_dir, "change-request")["request_text"].startswith("Add an example")


def test_cannot_advance_without_required_artifact(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)

    with pytest.raises(FactoryError, match="does not exist"):
        advance(run_dir)


def test_requirements_with_ambiguity_cannot_pass_gate(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)
    fields = requirements_fields()
    fields["ambiguities"] = ["Replay response is unclear."]
    fields["decision_required"] = True
    write_artifact(run_dir, "requirements-analysis", artifact("requirements-analysis", **fields))

    with pytest.raises(FactoryError, match="unresolved ambiguities"):
        advance(run_dir)

    assert load_run(run_dir)["current_state"] == "ANALYSIS"


def test_artifact_from_another_run_is_rejected(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)
    fields = requirements_fields()
    write_artifact(run_dir, "requirements-analysis", artifact(
        "requirements-analysis", change_id="OTHER-CHANGE", **fields
    ))

    with pytest.raises(FactoryError, match="does not belong to this run"):
        validate_artifact(run_dir, "requirements-analysis")


def test_test_design_gate_rejects_missing_nfr_test_coverage(tmp_path: Path) -> None:
    run_dir = make_run_at_test_design_with_nfr(tmp_path)
    write_artifact(run_dir, "test-plan", artifact(
        "test-plan",
        scenarios=[{
            "id": "TC-1", "title": "Functional-only", "requirement_ids": ["REQ-1"],
            "risk_ids": [], "nfr_checks": [], "test_type": "positive", "setup": "",
            "action": "Submit transaction", "expected_result": "HTTP 201",
        }],
    ))

    with pytest.raises(FactoryError, match="test plan does not cover NFRs"):
        advance(run_dir)

    assert load_run(run_dir)["current_state"] == "TEST_DESIGN"


def test_test_design_gate_rejects_metric_or_target_drift(tmp_path: Path) -> None:
    run_dir = make_run_at_test_design_with_nfr(tmp_path)
    invalid_check = nfr_check()
    invalid_check["target"] = "below 100 ms"
    write_artifact(run_dir, "test-plan", artifact(
        "test-plan",
        scenarios=[{
            "id": "TC-1", "title": "Performance check", "requirement_ids": ["REQ-1"],
            "risk_ids": [], "nfr_checks": [invalid_check], "test_type": "performance",
            "setup": "", "action": "Run load test", "expected_result": "p95 below 100 ms",
        }],
    ))

    with pytest.raises(FactoryError, match="target differs"):
        advance(run_dir)


def test_verification_gate_requires_passing_evidence_for_every_nfr(tmp_path: Path) -> None:
    run_dir = make_run_at_test_design_with_nfr(tmp_path)
    advance_nfr_run_to_verification(run_dir)
    write_artifact(run_dir, "verification-report", artifact(
        "verification-report", outcome="pass", commands=["k6 run load.js"], findings=[],
        nfr_results=[],
    ))

    with pytest.raises(FactoryError, match="missing NFR results"):
        advance(run_dir)

    assert load_run(run_dir)["current_state"] == "VERIFICATION"


def test_verification_gate_rejects_failed_nfr_even_when_overall_outcome_passes(tmp_path: Path) -> None:
    run_dir = make_run_at_test_design_with_nfr(tmp_path)
    advance_nfr_run_to_verification(run_dir)
    write_artifact(run_dir, "verification-report", artifact(
        "verification-report", outcome="pass", commands=["k6 run load.js"], findings=[],
        nfr_results=[{
            "nfr_id": "NFR-001", "outcome": "fail",
            "evidence": "p95 was 310 ms at 100 requests per second.",
        }],
    ))

    with pytest.raises(FactoryError, match="NFR NFR-001 verification outcome must be 'pass'"):
        advance(run_dir)


def test_full_approved_lifecycle_reaches_complete(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)
    complete_to_human_review(run_dir)
    write_artifact(run_dir, "human-decision", artifact(
        "human-decision", decision="approve", rationale="Reviewed evidence.", decision_owner="human"
    ))

    run = advance(run_dir)

    assert run["current_state"] == "COMPLETE"
    assert run["status"] == "completed"
    assert len(run["history"]) == 8


def test_failed_verification_cannot_reach_human_review(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)
    write_artifact(run_dir, "requirements-analysis", artifact(
        "requirements-analysis", **requirements_fields()
    ))
    advance(run_dir)
    write_artifact(run_dir, "risk-assessment", artifact(
        "risk-assessment", risks=[], nfr_risk_assessments=[]
    ))
    advance(run_dir)
    write_artifact(run_dir, "test-plan", artifact(
        "test-plan", scenarios=[{
            "id": "TC-1", "title": "Scenario", "requirement_ids": ["REQ-1"],
            "risk_ids": [], "nfr_checks": [], "test_type": "positive", "setup": "",
            "action": "Run", "expected_result": "Pass",
        }]
    ))
    advance(run_dir)
    write_artifact(run_dir, "implementation-report", artifact(
        "implementation-report", changed_files=[], commands=[], limitations=[]
    ))
    advance(run_dir)
    write_artifact(run_dir, "verification-report", artifact(
        "verification-report", outcome="fail", commands=["pytest"], findings=[], nfr_results=[]
    ))

    with pytest.raises(FactoryError, match="outcome must be 'pass'"):
        advance(run_dir)


def test_human_rejection_blocks_run(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)
    complete_to_human_review(run_dir)
    write_artifact(run_dir, "human-decision", artifact(
        "human-decision", decision="reject", rationale="High risk remains.", decision_owner="reviewer"
    ))

    run = advance(run_dir)

    assert run["current_state"] == "BLOCKED"
    assert run["status"] == "blocked"


def test_manual_block_records_reason(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    run = block_run(run_dir, "Contract decision is unresolved.")

    assert run["current_state"] == "BLOCKED"
    assert run["history"][-1]["reason"] == "Contract decision is unresolved."
