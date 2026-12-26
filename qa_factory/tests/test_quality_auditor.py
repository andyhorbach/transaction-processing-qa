from qa_factory.quality_auditor import _schema


def test_auditor_schema_requires_findings_commands_and_nfr_results():
    schema = _schema()
    assert set(schema["required"]) == {
        "summary", "outcome", "commands", "findings", "nfr_results"
    }


def test_auditor_findings_are_evidence_backed_and_severity_classified():
    finding = schema = _schema()["properties"]["findings"]["items"]
    assert set(finding["required"]) == {"severity", "description", "evidence"}
    assert finding["properties"]["severity"]["enum"] == ["critical", "high", "medium", "low"]
