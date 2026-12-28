from __future__ import annotations

import pytest

from qa_factory.engine import FactoryError
from qa_factory.implementation_author import _schema, _validate_proposal


def _proposal(paths):
    return {
        "summary": "Implement approved change",
        "files": [
            {
                "path": path,
                "operation": "update" if path.endswith("Existing.java") else "create",
                "content": "class Example {}",
                "requirement_ids": ["REQ-1"],
                "risk_ids": ["R-1"],
                "rationale": "Covers the approved behaviour",
            }
            for path in paths
        ],
        "limitations": [],
    }


def test_implementation_proposal_schema_requires_traceability():
    schema = _schema()
    assert "files" in schema["required"]
    assert "requirement_ids" in schema["properties"]["files"]["items"]["required"]
    assert "risk_ids" in schema["properties"]["files"]["items"]["required"]


def test_proposal_accepts_only_scoped_production_and_test_java_files(tmp_path):
    production = tmp_path / "src/main/java/Existing.java"
    test = tmp_path / "src/test/java/ExampleTest.java"
    production.parent.mkdir(parents=True)
    test.parent.mkdir(parents=True)
    production.write_text("class Example {}", encoding="utf-8")
    payload = _proposal(["src/main/java/Existing.java", "src/test/java/ExampleTest.java"])
    _validate_proposal(
        payload, tmp_path,
        {"requirements": [{"id": "REQ-1"}]},
        {"risks": [{"risk_id": "R-1"}]},
    )


@pytest.mark.parametrize("path", [
    "../pom.xml",
    "pom.xml",
    ".github/workflows/ci.yml",
    "src/main/resources/application.yml",
    "src/main/java/../../pom.xml",
])
def test_proposal_rejects_paths_outside_java_source_and_tests(tmp_path, path):
    with pytest.raises(FactoryError, match="disallowed path"):
        _validate_proposal(
            _proposal([path, "src/test/java/ExampleTest.java"]),
            tmp_path,
            {"requirements": [{"id": "REQ-1"}]},
            {"risks": [{"risk_id": "R-1"}]},
        )


def test_proposal_accepts_a_scoped_flyway_migration_with_java_production_and_test_files(tmp_path):
    production = tmp_path / "src/main/java/Existing.java"
    test = tmp_path / "src/test/java/ExampleTest.java"
    production.parent.mkdir(parents=True)
    test.parent.mkdir(parents=True)
    production.write_text("class Example {}", encoding="utf-8")
    payload = _proposal([
        "src/main/java/Existing.java",
        "src/test/java/ExampleTest.java",
        "src/main/resources/db/migration/V3__add_response_snapshot.sql",
    ])
    _validate_proposal(
        payload, tmp_path,
        {"requirements": [{"id": "REQ-1"}]},
        {"risks": [{"risk_id": "R-1"}]},
    )


def test_proposal_rejects_unknown_requirement_or_risk(tmp_path):
    payload = _proposal(["src/main/java/Example.java", "src/test/java/ExampleTest.java"])
    payload["files"][0]["requirement_ids"] = ["REQ-404"]
    with pytest.raises(FactoryError, match="known requirements"):
        _validate_proposal(
            payload, tmp_path,
            {"requirements": [{"id": "REQ-1"}]},
            {"risks": [{"risk_id": "R-1"}]},
        )
