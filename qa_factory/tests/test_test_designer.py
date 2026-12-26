import json
from pathlib import Path

import pytest

from qa_factory.engine import FactoryError, advance, create_run
from qa_factory.test_designer import design_tests


REPOSITORY = "andyhorbach/transaction-processing-qa"
BASE_COMMIT = "abcdef0123456789"


class FakeProvider:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def generate(self, *, instructions, input_text, schema):
        self.calls.append((instructions, input_text, schema))
        return self.payload


def make_test_design_run(tmp_path, repo_root):
    (repo_root / "docs").mkdir(parents=True)
    (repo_root / "docs" / "api-contract.md").write_text("# API Contract\nPOST /transactions returns 201.", encoding="utf-8")
    run_dir = tmp_path / "run"
    create_run(run_dir, repository=REPOSITORY, base_commit=BASE_COMMIT,
               change_id="CHANGE-TEST", request_text="Add valid transaction validation.")
    advance(run_dir)
    requirements = {
        "artifact_type": "requirements-analysis", "schema_version": "1.0",
        "change_id": "CHANGE-TEST", "repository": REPOSITORY, "base_commit": BASE_COMMIT,
        "status": "complete", "summary": "Requirements", "evidence": [],
        "requirements": [{"id": "REQ-1", "statement": "A valid transaction is accepted.",
                         "acceptance_criteria": ["Return 201."], "source_refs": ["API Contract"],
                         "risk_ids": ["R-07"]}], "ambiguities": [], "decision_required": False,
    }
    (run_dir / "artifacts" / "requirements-analysis.json").write_text(json.dumps(requirements))
    advance(run_dir)
    risks = {
        "artifact_type": "risk-assessment", "schema_version": "1.0",
        "change_id": "CHANGE-TEST", "repository": REPOSITORY, "base_commit": BASE_COMMIT,
        "status": "complete", "summary": "Risk mapping", "evidence": [],
        "risks": [{"risk_id": "R-07", "description": "Duplicate transaction risk.",
                   "impact": "high", "likelihood": "high", "mitigation": "Check idempotency.",
                   "coverage": "automated"}],
    }
    (run_dir / "artifacts" / "risk-assessment.json").write_text(json.dumps(risks))
    advance(run_dir)
    return run_dir


def scenario():
    return {"id": "TC-001", "title": "Create valid transaction", "requirement_ids": ["REQ-1"],
            "risk_ids": ["R-07"], "test_type": "positive", "setup": "Account exists.",
            "action": "POST a valid transaction.", "expected_result": "HTTP 201 and PENDING transaction."}


def test_test_designer_generates_traceable_test_plan(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root)
    fake = FakeProvider({"summary": "One positive scenario.", "scenarios": [scenario()]})

    result = design_tests(run_dir, repo_root=repo_root, provider=fake)

    assert result["scenarios"][0]["requirement_ids"] == ["REQ-1"]
    assert result["scenarios"][0]["risk_ids"] == ["R-07"]
    assert result["change_id"] == "CHANGE-TEST"


def test_test_designer_rejects_missing_requirement_coverage(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root)
    invalid = scenario()
    invalid["requirement_ids"] = []

    with pytest.raises(FactoryError, match="does not cover requirements"):
        design_tests(run_dir, repo_root=repo_root,
                     provider=FakeProvider({"summary": "No traceability.", "scenarios": [invalid]}))


def test_test_designer_rejects_unknown_risk_reference(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root)
    invalid = scenario()
    invalid["risk_ids"] = ["R-99"]

    with pytest.raises(FactoryError, match="unknown risks"):
        design_tests(run_dir, repo_root=repo_root,
                     provider=FakeProvider({"summary": "Unknown risk.", "scenarios": [invalid]}))


def test_test_designer_requires_every_automated_risk_to_be_covered(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root)
    invalid = scenario()
    invalid["risk_ids"] = []

    with pytest.raises(FactoryError, match="does not cover automated risks"):
        design_tests(run_dir, repo_root=repo_root,
                     provider=FakeProvider({"summary": "Risk omitted.", "scenarios": [invalid]}))
