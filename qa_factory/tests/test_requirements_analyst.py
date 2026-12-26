import json
from pathlib import Path

import pytest

from qa_factory.engine import FactoryError, advance, create_run
from qa_factory.requirements_analyst import analyze_requirements
from qa_factory.providers import ProviderError


REPOSITORY = "andyhorbach/transaction-processing-qa"
BASE_COMMIT = "abcdef0123456789"


class FakeProvider:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls = []

    def generate(self, *, instructions: str, input_text: str, schema: dict) -> dict:
        self.calls.append((instructions, input_text, schema))
        return self.payload


def make_analysis_run(
    tmp_path: Path,
    repo_root: Path,
    request_text: str = "Clarify the transaction replay response.",
) -> Path:
    run_dir = tmp_path / "run"
    create_run(
        run_dir,
        repository=REPOSITORY,
        base_commit=BASE_COMMIT,
        change_id="CHANGE-ANALYST",
        request_text=request_text,
    )
    advance(run_dir)
    return run_dir


def payload(*, ambiguities=None, decision_required=False, nfrs=None, nfr_status="not_applicable"):
    return {
        "summary": "The request concerns transaction replay semantics.",
        "requirements": [{
            "id": "REQ-1",
            "statement": "A retry with the same idempotency key and payload does not create a second transaction.",
            "acceptance_criteria": ["The retry does not create a second transaction."],
            "source_refs": ["API Contract §5 — Idempotency semantics"],
            "risk_ids": ["R-07"],
        }],
        "nfr_assessment": {
            "status": nfr_status,
            "rationale": "No change-specific quality target is introduced by this request."
            if nfr_status == "not_applicable"
            else "The request contains a measurable quality constraint.",
        },
        "nfrs": nfrs or [],
        "ambiguities": ambiguities or [],
        "decision_required": decision_required,
    }


def performance_nfr():
    return {
        "id": "NFR-001",
        "category": "performance",
        "statement": "The transaction API must meet the specified latency target under the requested load.",
        "metric": "p95 HTTP response time at 100 requests per second",
        "target": "below 250 ms",
        "acceptance_criteria": [
            "At a sustained 100 requests per second, p95 response time remains below 250 ms."
        ],
        "priority": "P1",
        "source_refs": ["change-request.json §request_text"],
        "risk_ids": ["R-07"],
    }


def write_sources(repo_root: Path) -> None:
    (repo_root / "docs").mkdir(parents=True)
    (repo_root / "docs" / "api-contract.md").write_text(
        "# API Contract\n\n## 5. Idempotency semantics\nD-8 remains open.", encoding="utf-8"
    )
    (repo_root / "docs" / "risk-analysis.md").write_text(
        "# Risk Analysis\n\n## 2.3 Idempotency (R-07 … R-09)\n", encoding="utf-8"
    )


def test_analyst_writes_context_bound_artifact(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_analysis_run(tmp_path, repo_root)
    fake = FakeProvider(payload())

    result = analyze_requirements(run_dir, repo_root=repo_root, provider=fake)

    assert result["change_id"] == "CHANGE-ANALYST"
    assert result["requirements"][0]["risk_ids"] == ["R-07"]
    assert result["nfr_assessment"]["status"] == "not_applicable"
    assert result["nfrs"] == []
    assert result["decision_required"] is True
    assert any("D-8" in item for item in result["ambiguities"])
    assert len(fake.calls) == 1
    assert "D-8" in fake.calls[0][0]
    assert "docs/api-contract.md" in fake.calls[0][1]
    assert (run_dir / "artifacts" / "requirements-analysis.json").is_file()


def test_analyst_extracts_quantified_nfr_with_metric_and_target(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_analysis_run(
        tmp_path, repo_root,
        "Keep transaction API p95 latency below 250 ms at 100 requests per second.",
    )
    fake = FakeProvider(payload(nfr_status="identified", nfrs=[performance_nfr()]))

    result = analyze_requirements(run_dir, repo_root=repo_root, provider=fake)

    assert result["nfr_assessment"]["status"] == "identified"
    assert result["nfrs"][0]["id"] == "NFR-001"
    assert result["nfrs"][0]["metric"] == "p95 HTTP response time at 100 requests per second"
    assert result["nfrs"][0]["target"] == "below 250 ms"
    assert result["nfrs"][0]["risk_ids"] == ["R-07"]
    assert "nfr_assessment" in fake.calls[0][2]["properties"]
    assert "nfrs" in fake.calls[0][2]["properties"]


def test_analyst_rejects_numeric_nfr_target_not_present_in_sources(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_analysis_run(
        tmp_path, repo_root,
        "Keep transaction API p95 latency below 250 ms at 100 requests per second.",
    )
    unsupported = performance_nfr()
    unsupported["target"] = "below 50 ms"
    unsupported["acceptance_criteria"] = [
        "At a sustained 100 requests per second, p95 response time remains below 50 ms."
    ]

    with pytest.raises(FactoryError, match="numeric values not present"):
        analyze_requirements(
            run_dir, repo_root=repo_root,
            provider=FakeProvider(payload(nfr_status="identified", nfrs=[unsupported])),
        )


def test_analyst_blocks_unclear_nfr_target_for_human_decision(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_analysis_run(tmp_path, repo_root, "Improve transaction API latency.")
    fake = FakeProvider(payload(
        nfr_status="needs_clarification",
        ambiguities=["NFR: the latency target, workload, and measurement window are unspecified."],
        decision_required=True,
    ))

    result = analyze_requirements(run_dir, repo_root=repo_root, provider=fake)

    assert result["nfr_assessment"]["status"] == "needs_clarification"
    with pytest.raises(FactoryError, match="unresolved ambiguities"):
        advance(run_dir)


def test_analyst_rejects_not_applicable_when_request_has_nfr_signal(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_analysis_run(tmp_path, repo_root, "Keep p95 latency below 250 ms.")
    fake = FakeProvider(payload())

    with pytest.raises(FactoryError, match="explicit NFR signal"):
        analyze_requirements(run_dir, repo_root=repo_root, provider=fake)


def test_analyst_rejects_unknown_nfr_risk_id(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_analysis_run(
        tmp_path, repo_root,
        "Keep transaction API p95 latency below 250 ms at 100 requests per second.",
    )
    nfr = performance_nfr()
    nfr["risk_ids"] = ["R-99"]

    with pytest.raises(FactoryError, match="unknown risk IDs"):
        analyze_requirements(
            run_dir, repo_root=repo_root,
            provider=FakeProvider(payload(nfr_status="identified", nfrs=[nfr])),
        )


def test_analyst_preserves_open_decision_and_gate_blocks(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_analysis_run(tmp_path, repo_root)
    fake = FakeProvider(payload(
        ambiguities=["D-8 is unresolved: replay may return the original PENDING snapshot or current state."],
        decision_required=True,
    ))

    result = analyze_requirements(run_dir, repo_root=repo_root, provider=fake)

    assert result["decision_required"] is True
    assert any("D-8" in item for item in result["ambiguities"])
    with pytest.raises(FactoryError, match="unresolved ambiguities"):
        advance(run_dir)


def test_analyst_requires_authoritative_source_documents(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    run_dir = make_analysis_run(tmp_path, repo_root)

    with pytest.raises(FactoryError, match="source documents are missing"):
        analyze_requirements(run_dir, repo_root=repo_root, provider=FakeProvider(payload()))


def test_provider_output_missing_required_fields_is_rejected(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    write_sources(repo_root)
    run_dir = make_analysis_run(tmp_path, repo_root)
    invalid = payload()
    invalid["requirements"][0].pop("source_refs")

    with pytest.raises(Exception):
        analyze_requirements(run_dir, repo_root=repo_root, provider=FakeProvider(invalid))


def test_openai_provider_requires_explicit_api_key(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="OPENAI_API_KEY"):
        from qa_factory.providers import OpenAIResponsesProvider
        OpenAIResponsesProvider()
