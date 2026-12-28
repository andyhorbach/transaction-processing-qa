"""Executable checks for the QA Factory non-functional requirements baseline."""

import ast
import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

from qa_factory.engine import (
    FactoryError,
    _write_json,
    advance,
    block_run,
    create_run,
    validate_artifact,
)
from qa_factory.providers import OpenAIResponsesProvider, ProviderError


ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = "andyhorbach/transaction-processing-qa"
BASE_COMMIT = "abcdef0123456789"


def _make_run(tmp_path: Path) -> Path:
    run_dir = tmp_path / "run"
    create_run(
        run_dir,
        repository=REPOSITORY,
        base_commit=BASE_COMMIT,
        change_id="NFR-CHANGE-001",
        request_text="Exercise QA Factory NFR controls.",
    )
    return run_dir


def _requirements_artifact(**overrides: object) -> dict:
    artifact = {
        "artifact_type": "requirements-analysis",
        "schema_version": "1.0",
        "change_id": "NFR-CHANGE-001",
        "repository": REPOSITORY,
        "base_commit": BASE_COMMIT,
        "status": "complete",
        "summary": "NFR test fixture",
        "evidence": [],
        "requirements": [],
        "nfr_assessment": {"status": "not_applicable", "rationale": "No product NFR applies in this fixture."},
        "nfrs": [],
        "ambiguities": [],
        "decision_required": False,
    }
    artifact.update(overrides)
    return artifact


def test_nfr_baseline_has_unique_ids_and_existing_test_references() -> None:
    baseline_path = ROOT / "docs" / "qa-factory" / "nfr-baseline.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    nfrs = baseline["nfrs"]

    ids = [item["id"] for item in nfrs]
    assert ids
    assert len(ids) == len(set(ids))

    for item in nfrs:
        assert item["priority"] in {"P1", "P2", "P3"}
        assert item["requirement"].strip()
        assert item["acceptance_criteria"]
        assert item["gate"] == "Python QA Factory CI test suite"
        verification = item["verification"]
        assert verification["type"] == "automated"
        test_path, test_name = verification["test_ref"].split("::", maxsplit=1)
        source_path = ROOT / test_path
        assert source_path.is_file()
        test_source = source_path.read_text(encoding="utf-8")
        defined_tests = {
            node.name
            for node in ast.walk(ast.parse(test_source))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert test_name in defined_tests


def test_provider_redacts_api_key_from_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-test-secret-sentinel"
    body = json.dumps({"error": {"message": f"Rejected credential {secret}"}}).encode("utf-8")
    upstream_error = HTTPError(
        "https://api.openai.com/v1/responses",
        401,
        "Unauthorized",
        {},
        io.BytesIO(body),
    )
    captured = {}

    def raise_http_error(request, timeout):
        captured["request"] = request
        raise upstream_error

    monkeypatch.setattr("qa_factory.providers.urlopen", raise_http_error)
    provider = OpenAIResponsesProvider(api_key=secret, model="test-model", budget_usd=1, input_usd_per_1m_tokens=1, output_usd_per_1m_tokens=1)

    with pytest.raises(ProviderError) as error:
        provider.generate(instructions="test", input_text="test", schema={"type": "object"})

    request = captured["request"]
    assert request.get_header("Authorization") == f"Bearer {secret}"
    assert secret.encode("utf-8") not in request.data
    assert secret not in str(error.value)
    assert "[REDACTED]" in str(error.value)


def test_provider_network_is_blocked_by_default() -> None:
    provider = OpenAIResponsesProvider(api_key="sk-test-only", model="test-model", budget_usd=1, input_usd_per_1m_tokens=1, output_usd_per_1m_tokens=1)

    with pytest.raises(AssertionError, match="Live provider network requests are blocked"):
        provider.generate(instructions="test", input_text="test", schema={"type": "object"})


def test_failed_gate_does_not_mutate_run_manifest(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    advance(run_dir)  # INTAKE -> ANALYSIS
    _write_json(
        run_dir / "artifacts" / "requirements-analysis.json",
        _requirements_artifact(
            ambiguities=["A product decision is still required."],
            decision_required=True,
        ),
    )
    manifest = run_dir / "run.json"
    before = manifest.read_bytes()

    with pytest.raises(FactoryError, match="unresolved ambiguities"):
        advance(run_dir)

    assert manifest.read_bytes() == before


def test_artifact_write_is_complete_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    target = tmp_path / "artifacts" / "nfr-fixture.json"
    expected = {"status": "complete", "items": [1, 2, 3]}

    _write_json(target, expected)

    assert json.loads(target.read_text(encoding="utf-8")) == expected
    assert not target.with_suffix(target.suffix + ".tmp").exists()


def test_state_changes_are_recorded_in_history(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)

    advanced = advance(run_dir)
    advance_event = advanced["history"][-1]
    assert advance_event["from"] == "INTAKE"
    assert advance_event["to"] == "ANALYSIS"
    assert advance_event["at"]
    assert advance_event["event"] == "gate_passed"
    assert advance_event["artifact"] == "artifacts/change-request.json"

    blocked = block_run(run_dir, "NFR test block reason.")
    block_event = blocked["history"][-1]
    assert block_event["from"] == "ANALYSIS"
    assert block_event["to"] == "BLOCKED"
    assert block_event["at"]
    assert block_event["event"] == "manually_blocked"
    assert block_event["reason"] == "NFR test block reason."
    persisted = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert persisted["current_state"] == "BLOCKED"
    assert persisted["history"] == blocked["history"]


def test_validation_is_repeatable_without_mutating_run_manifest(tmp_path: Path) -> None:
    run_dir = _make_run(tmp_path)
    advance(run_dir)
    _write_json(
        run_dir / "artifacts" / "requirements-analysis.json",
        _requirements_artifact(),
    )
    manifest = run_dir / "run.json"
    before = manifest.read_bytes()

    first = validate_artifact(run_dir, "requirements-analysis")
    second = validate_artifact(run_dir, "requirements-analysis")

    assert first == second
    assert manifest.read_bytes() == before


def test_ci_python_version_matches_package_requirement() -> None:
    pyproject = (ROOT / "qa_factory" / "pyproject.toml").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert 'requires-python = ">=3.12"' in pyproject
    assert 'python-version: "3.12"' in workflow
