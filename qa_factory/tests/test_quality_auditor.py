from types import SimpleNamespace

import pytest

from qa_factory.engine import FactoryError
from qa_factory.quality_auditor import _schema, _validate_applied_files, _validate_checkout


def test_auditor_schema_requires_findings_commands_and_nfr_results():
    schema = _schema()
    assert set(schema["required"]) == {
        "summary", "outcome", "commands", "findings", "nfr_results"
    }


def test_auditor_findings_are_evidence_backed_and_severity_classified():
    finding = _schema()["properties"]["findings"]["items"]
    assert set(finding["required"]) == {"severity", "description", "evidence"}
    assert finding["properties"]["severity"]["enum"] == ["critical", "high", "medium", "low"]


def test_auditor_rejects_applied_content_that_differs_from_proposal(tmp_path):
    source = tmp_path / "src/main/java/Example.java"
    source.parent.mkdir(parents=True)
    source.write_text("class Example { }", encoding="utf-8")
    proposal = {"files": [{"path": "src/main/java/Example.java", "content": "class Example {}"}]}
    with pytest.raises(FactoryError, match="differs from the author proposal"):
        _validate_applied_files(proposal, tmp_path)


def test_auditor_accepts_an_applied_flyway_migration(tmp_path):
    migration = tmp_path / "src/main/resources/db/migration/V3__add_response_snapshot.sql"
    migration.parent.mkdir(parents=True)
    migration.write_text("ALTER TABLE idempotency_record ADD COLUMN response_snapshot JSONB;\\n", encoding="utf-8")
    proposal = {
        "files": [{
            "path": "src/main/resources/db/migration/V3__add_response_snapshot.sql",
            "content": "ALTER TABLE idempotency_record ADD COLUMN response_snapshot JSONB;\\n",
        }]
    }
    _validate_applied_files(proposal, tmp_path)


def test_auditor_requires_checkout_at_the_claimed_commit(tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "api-contract.md").write_text("contract", encoding="utf-8")
    (docs / "risk-analysis.md").write_text("risks", encoding="utf-8")
    monkeypatch.setattr(
        "qa_factory.quality_auditor.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(stdout=("d" * 40) + "\\n"),
    )
    with pytest.raises(FactoryError, match="Audited commit mismatch"):
        _validate_checkout(tmp_path, "e" * 40)
