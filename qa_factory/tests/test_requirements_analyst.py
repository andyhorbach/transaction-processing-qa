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


def make_analysis_run(tmp_path: Path, repo_root: Path) -> Path:
    run_dir = tmp_path / "run"
    create_run(
        run_dir,
        repository=REPOSITORY,
        base_commit=BASE_COMMIT,
        change_id="CHANGE-ANALYST",
        request_text="Clarify the transaction replay response.",
    )
    advance(run_dir)
    return run_dir


def payload(*, ambiguities=None, decision_required=False):
    return {
        "summary": "The request concerns replay response semantics.",
        "requirements": [{
            "id": "REQ-1",
            "statement": "A retry with the same idempotency key and payload replays the original creation result.",
            "acceptance_criteria": ["The retry does not create a second transaction."],
            "source_refs": ["API Contract §5 — Idempotency semantics"],
            "risk_ids": ["R-07"],
        }],
        "ambiguities": ambiguities or [],
        "decision_required": decision_required,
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
    assert result["decision_required"] is True
    assert any("D-8" in item for item in result["ambiguities"])
    assert len(fake.calls) == 1
    assert "D-8" in fake.calls[0][0]
    assert "docs/api-contract.md" in fake.calls[0][1]
    assert (run_dir / "artifacts" / "requirements-analysis.json").is_file()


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
    from qa_factory.providers import OpenAIResponsesProvider

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ProviderError, match="OPENAI_API_KEY"):
        OpenAIResponsesProvider()
