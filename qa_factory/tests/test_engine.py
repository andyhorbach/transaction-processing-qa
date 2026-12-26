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
    path = run_dir / "artifacts" / f"{name}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")


def complete_to_human_review(run_dir: Path) -> None:
    write_artifact(run_dir, "requirements-analysis", artifact(
        "requirements-analysis",
        requirements=[{"id": "REQ-1", "statement": "A valid transaction is accepted.",
                       "acceptance_criteria": ["The API returns 201."]}],
        ambiguities=[],
        decision_required=False,
    ))
    advance(run_dir)
    write_artifact(run_dir, "risk-assessment", artifact("risk-assessment", risks=[]))
    advance(run_dir)
    write_artifact(run_dir, "test-plan", artifact(
        "test-plan",
        scenarios=[{"id": "TC-1", "title": "Valid transaction", "requirement_ids": ["REQ-1"],
                    "risk_ids": [], "test_type": "positive", "setup": "Account exists",
                    "action": "Submit a valid transaction", "expected_result": "API returns 201"}],
    ))
    advance(run_dir)
    write_artifact(run_dir, "implementation-report", artifact(
        "implementation-report", changed_files=[], commands=[], limitations=[]
    ))
    advance(run_dir)
    write_artifact(run_dir, "verification-report", artifact(
        "verification-report", outcome="pass", commands=["python -m pytest"], findings=[]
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
    advance(run_dir)  # The initial change-request artifact passes INTAKE.

    with pytest.raises(FactoryError, match="does not exist"):
        advance(run_dir)  # ANALYSIS requires requirements-analysis.json.


def test_requirements_with_ambiguity_cannot_pass_gate(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)
    write_artifact(run_dir, "requirements-analysis", artifact(
        "requirements-analysis", requirements=[], ambiguities=["Replay response is unclear."],
        decision_required=True,
    ))

    with pytest.raises(FactoryError, match="unresolved ambiguities"):
        advance(run_dir)

    assert load_run(run_dir)["current_state"] == "ANALYSIS"


def test_artifact_from_another_run_is_rejected(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)
    write_artifact(run_dir, "requirements-analysis", artifact(
        "requirements-analysis", change_id="OTHER-CHANGE", requirements=[],
        ambiguities=[], decision_required=False,
    ))

    with pytest.raises(FactoryError, match="does not belong to this run"):
        validate_artifact(run_dir, "requirements-analysis")


def test_full_approved_lifecycle_reaches_complete(tmp_path: Path) -> None:
    run_dir = make_run(tmp_path)
    advance(run_dir)  # INTAKE -> ANALYSIS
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
    # Move deterministically through analysis, risk, test design, implementation.
    write_artifact(run_dir, "requirements-analysis", artifact(
        "requirements-analysis", requirements=[], ambiguities=[], decision_required=False
    ))
    advance(run_dir)
    write_artifact(run_dir, "risk-assessment", artifact("risk-assessment", risks=[]))
    advance(run_dir)
    write_artifact(run_dir, "test-plan", artifact(
        "test-plan", scenarios=[{"id": "TC-1", "title": "Scenario", "requirement_ids": [],
        "risk_ids": [], "test_type": "positive", "setup": "", "action": "Run", "expected_result": "Pass"}]
    ))
    advance(run_dir)
    write_artifact(run_dir, "implementation-report", artifact(
        "implementation-report", changed_files=[], commands=[], limitations=[]
    ))
    advance(run_dir)
    write_artifact(run_dir, "verification-report", artifact(
        "verification-report", outcome="fail", commands=["pytest"], findings=[]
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
