import json
from pathlib import Path

import pytest

from qa_factory.engine import FactoryError, advance, create_run
from qa_factory.risk_analyst import assess_risks


REPOSITORY = "andyhorbach/transaction-processing-qa"
BASE_COMMIT = "abcdef0123456789"


class FakeProvider:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def generate(self, *, instructions, input_text, schema):
        self.calls.append((instructions, input_text, schema))
        return self.payload


def make_risk_run(tmp_path, repo_root):
    run_dir = tmp_path / "run"
    create_run(run_dir, repository=REPOSITORY, base_commit=BASE_COMMIT,
               change_id="CHANGE-RISK", request_text="Add transaction validation.")
    advance(run_dir)
    requirements = {
        "artifact_type": "requirements-analysis", "schema_version": "1.0",
        "change_id": "CHANGE-RISK", "repository": REPOSITORY, "base_commit": BASE_COMMIT,
        "status": "complete", "summary": "Requirements", "evidence": [],
        "requirements": [{"id": "REQ-1", "statement": "Reject an invalid amount.",
                         "acceptance_criteria": ["Return 400 VALIDATION_ERROR."],
                         "source_refs": ["API Contract §2"], "risk_ids": ["R-22"]}],
        "ambiguities": [], "decision_required": False,
    }
    (run_dir / "artifacts" / "requirements-analysis.json").write_text(json.dumps(requirements))
    advance(run_dir)
    return run_dir


def write_sources(repo_root):
    (repo_root / "docs").mkdir(parents=True)
    (repo_root / "docs" / "risk-analysis.md").write_text(
        "| R-22 | Input handling | malformed input | High |\n| R-21 | Lifecycle | owner settles | High |\n| R-20 | DB consistency | partial update | Medium |",
        encoding="utf-8")
    (repo_root / "docs" / "api-contract.md").write_text("# API Contract\n400 VALIDATION_ERROR", encoding="utf-8")


def valid_payload(coverage="automated"):
    return {"summary": "Input validation risk mapping.", "risks": [{
        "risk_id": "R-22", "description": "Malformed amount can escape validation.",
        "impact": "high", "likelihood": "high",
        "mitigation": "Assert malformed values return 400 before persistence.",
        "coverage": coverage,
    }]}


def test_risk_analyst_writes_run_bound_assessment(tmp_path):
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_risk_run(tmp_path, repo_root)
    fake = FakeProvider(valid_payload())

    result = assess_risks(run_dir, repo_root=repo_root, provider=fake)

    assert result["risks"][0]["risk_id"] == "R-22"
    assert result["change_id"] == "CHANGE-RISK"
    assert "docs/risk-analysis.md" in fake.calls[0][1]


def test_risk_analyst_rejects_unknown_risk_ids(tmp_path):
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_risk_run(tmp_path, repo_root)
    payload = valid_payload()
    payload["risks"][0]["risk_id"] = "R-99"

    with pytest.raises(FactoryError, match="unknown risk ID"):
        assess_risks(run_dir, repo_root=repo_root, provider=FakeProvider(payload))


def test_risk_analyst_preserves_accepted_r21_policy(tmp_path):
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_risk_run(tmp_path, repo_root)
    payload = valid_payload()
    payload["risks"].append({
        "risk_id": "R-21", "description": "Lifecycle owner authorization.",
        "impact": "high", "likelihood": "high", "mitigation": "Accepted synthetic simplification.",
        "coverage": "automated",
    })

    with pytest.raises(FactoryError, match="R-21 must remain coverage=accepted"):
        assess_risks(run_dir, repo_root=repo_root, provider=FakeProvider(payload))
