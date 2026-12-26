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


def nfr_requirement():
    return {
        "id": "NFR-001",
        "category": "performance",
        "statement": "The transaction API meets the specified latency target.",
        "metric": "p95 HTTP response time at 100 requests per second",
        "target": "below 250 ms",
        "acceptance_criteria": ["p95 response time remains below 250 ms at 100 requests per second."],
        "priority": "P1",
        "source_refs": ["change-request.json §request_text"],
        "risk_ids": ["R-07"],
    }


def make_test_design_run(tmp_path, repo_root, with_nfr=False):
    (repo_root / "docs").mkdir(parents=True)
    (repo_root / "docs" / "api-contract.md").write_text(
        "# API Contract\nPOST /transactions returns 201.", encoding="utf-8"
    )
    run_dir = tmp_path / "run"
    create_run(run_dir, repository=REPOSITORY, base_commit=BASE_COMMIT,
               change_id="CHANGE-TEST", request_text="Add valid transaction validation.")
    advance(run_dir)
    requirements = {
        "artifact_type": "requirements-analysis", "schema_version": "1.0",
        "change_id": "CHANGE-TEST", "repository": REPOSITORY, "base_commit": BASE_COMMIT,
        "status": "complete", "summary": "Requirements", "evidence": [],
        "requirements": [{
            "id": "REQ-1", "statement": "A valid transaction is accepted.",
            "acceptance_criteria": ["Return 201."], "source_refs": ["API Contract"],
            "risk_ids": ["R-07"],
        }],
        "nfr_assessment": {
            "status": "identified" if with_nfr else "not_applicable",
            "rationale": "A performance NFR is in scope." if with_nfr else "No NFR is in scope.",
        },
        "nfrs": [nfr_requirement()] if with_nfr else [],
        "ambiguities": [], "decision_required": False,
    }
    (run_dir / "artifacts" / "requirements-analysis.json").write_text(json.dumps(requirements))
    advance(run_dir)
    risks = {
        "artifact_type": "risk-assessment", "schema_version": "1.0",
        "change_id": "CHANGE-TEST", "repository": REPOSITORY, "base_commit": BASE_COMMIT,
        "status": "complete", "summary": "Risk mapping", "evidence": [],
        "risks": [{
            "risk_id": "R-07", "description": "Duplicate transaction risk.",
            "impact": "high", "likelihood": "high", "mitigation": "Check idempotency.",
            "coverage": "automated",
        }],
        "nfr_risk_assessments": [{
            "nfr_id": "NFR-001", "failure_mode": "The endpoint exceeds its latency target.",
            "impact": "high", "likelihood": "medium", "risk_score": 6, "risk_level": "high",
            "mitigation": "Execute a controlled load test.",
            "related_risk_ids": ["R-07"], "validation_approach": "automated",
        }] if with_nfr else [],
    }
    (run_dir / "artifacts" / "risk-assessment.json").write_text(json.dumps(risks))
    advance(run_dir)
    return run_dir


def scenario():
    return {
        "id": "TC-001", "title": "Create valid transaction", "requirement_ids": ["REQ-1"],
        "risk_ids": ["R-07"], "nfr_checks": [], "test_type": "positive",
        "setup": "Account exists.", "action": "POST a valid transaction.",
        "expected_result": "HTTP 201 and PENDING transaction.",
    }


def performance_scenario():
    result = scenario()
    result.update({
        "nfr_checks": [{
            "nfr_id": "NFR-001",
            "metric": "p95 HTTP response time at 100 requests per second",
            "target": "below 250 ms",
            "measurement_method": (
                "Run a five-minute k6 load test at 100 requests per second; "
                "compare reported p95 HTTP response time with the below-250-ms target."
            ),
        }],
        "test_type": "performance",
        "title": "Measure transaction API p95 latency under 100 RPS",
        "expected_result": "Measured p95 HTTP response time is below 250 ms.",
    })
    return result


def test_test_designer_generates_traceable_functional_test_plan(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root)
    fake = FakeProvider({"summary": "One positive scenario.", "scenarios": [scenario()]})

    result = design_tests(run_dir, repo_root=repo_root, provider=fake)

    assert result["scenarios"][0]["requirement_ids"] == ["REQ-1"]
    assert result["scenarios"][0]["risk_ids"] == ["R-07"]
    assert result["scenarios"][0]["nfr_checks"] == []
    assert result["change_id"] == "CHANGE-TEST"


def test_test_designer_carries_nfr_metric_target_and_measurement_into_plan(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root, with_nfr=True)
    fake = FakeProvider({"summary": "Functional and performance coverage.", "scenarios": [performance_scenario()]})

    result = design_tests(run_dir, repo_root=repo_root, provider=fake)

    check = result["scenarios"][0]["nfr_checks"][0]
    assert check["nfr_id"] == "NFR-001"
    assert check["metric"] == nfr_requirement()["metric"]
    assert check["target"] == nfr_requirement()["target"]
    assert "k6" in check["measurement_method"]
    assert "NFR-001" in fake.calls[0][1]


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


def test_test_designer_rejects_missing_nfr_coverage(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root, with_nfr=True)

    with pytest.raises(FactoryError, match="does not cover NFRs"):
        design_tests(run_dir, repo_root=repo_root,
                     provider=FakeProvider({"summary": "NFR omitted.", "scenarios": [scenario()]}))


def test_test_designer_rejects_unknown_nfr_reference(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root, with_nfr=True)
    invalid = performance_scenario()
    invalid["nfr_checks"][0]["nfr_id"] = "NFR-999"

    with pytest.raises(FactoryError, match="unknown NFR ID"):
        design_tests(run_dir, repo_root=repo_root,
                     provider=FakeProvider({"summary": "Unknown NFR.", "scenarios": [invalid]}))


def test_test_designer_rejects_metric_or_target_drift(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root, with_nfr=True)
    invalid = performance_scenario()
    invalid["nfr_checks"][0]["target"] = "below 100 ms"

    with pytest.raises(FactoryError, match="target does not match"):
        design_tests(run_dir, repo_root=repo_root,
                     provider=FakeProvider({"summary": "Target drift.", "scenarios": [invalid]}))


def test_test_designer_requires_nfr_linked_risks_in_scenario(tmp_path):
    repo_root = tmp_path / "repo"
    run_dir = make_test_design_run(tmp_path, repo_root, with_nfr=True)
    invalid = performance_scenario()
    invalid["risk_ids"] = []

    with pytest.raises(FactoryError, match="omits risks linked to NFR"):
        design_tests(run_dir, repo_root=repo_root,
                     provider=FakeProvider({"summary": "NFR risk link omitted.", "scenarios": [invalid]}))
