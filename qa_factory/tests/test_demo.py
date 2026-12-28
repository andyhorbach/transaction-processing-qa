from __future__ import annotations

import json
from pathlib import Path

import pytest

from qa_factory.demo import DemoProvider, run_demo
from qa_factory.engine import FactoryError, load_run


def _source_checkout(root: Path) -> Path:
    docs = root / "docs"
    docs.mkdir(parents=True)
    (docs / "api-contract.md").write_text(
        "# API Contract\n\n## 1. Conventions\n"
        "Amounts are decimal strings with two fraction digits and a minimum of 0.01.\n",
        encoding="utf-8",
    )
    (docs / "risk-analysis.md").write_text(
        "# Risk Analysis\n\n"
        "| R-12 | Currency & precision | Precision/scale of amounts undefined or inconsistent | Medium | P2 |\n",
        encoding="utf-8",
    )
    return root


def test_demo_exercises_full_lifecycle_and_fail_closed_path(tmp_path, monkeypatch):
    def forbid_network(*args, **kwargs):
        raise AssertionError("The demo must not make HTTP requests")

    monkeypatch.setattr("qa_factory.providers.urlopen", forbid_network)
    source_root = _source_checkout(tmp_path / "source")
    output_root = tmp_path / "runs" / "DEMO-001"

    result = run_demo(
        output_root,
        repo_root=source_root,
        invocation="python -m pytest -q qa_factory/tests/test_demo.py",
    )

    assert result["provider"] == "DemoProvider"
    assert result["openai_api_calls"] == 0
    assert result["network_requests"] == 0
    assert result["product_java_compilation_executed"] is False
    assert result["product_java_tests_executed"] is False

    success = result["scenarios"][0]
    blocked = result["scenarios"][1]
    assert success["final_state"] == "COMPLETE"
    assert success["run_status"] == "completed"
    assert success["audit_recommendation"] == "pass"
    assert success["fake_provider_roles"] == [
        "requirements", "risk", "test_design", "implementation", "audit"
    ]
    assert blocked["final_state"] == "BLOCKED"
    assert blocked["run_status"] == "blocked"
    assert blocked["audit_recommendation"] == "fail"
    assert blocked["finding_severities"] == ["critical"]

    success_run = load_run(Path(success["run_directory"]))
    blocked_run = load_run(Path(blocked["run_directory"]))
    assert [item["to"] for item in success_run["history"]] == [
        "INTAKE", "ANALYSIS", "RISK_REVIEW", "TEST_DESIGN",
        "IMPLEMENTATION", "VERIFICATION", "HUMAN_REVIEW", "COMPLETE",
    ]
    assert blocked_run["history"][-1]["to"] == "BLOCKED"
    assert "Scripted critical-finding demonstration" in blocked_run["history"][-1]["reason"]

    summary_file = Path(result["summary_file"])
    assert json.loads(summary_file.read_text(encoding="utf-8"))["mode"] == "DEMO_ONLY"


def test_demo_provider_rejects_unexpected_agent_order():
    provider = DemoProvider(audit_outcome="pass", invocation="qa-factory demo")
    with pytest.raises(FactoryError, match="role order violation"):
        provider.generate(
            instructions="",
            input_text="",
            schema={"type": "object", "properties": {"findings": {}, "nfr_results": {}}},
        )


def test_demo_refuses_to_overwrite_non_empty_output_directory(tmp_path):
    source_root = _source_checkout(tmp_path / "source")
    output_root = tmp_path / "existing"
    output_root.mkdir()
    (output_root / "keep.txt").write_text("do not overwrite", encoding="utf-8")

    with pytest.raises(FactoryError, match="not empty"):
        run_demo(output_root, repo_root=source_root)

    assert (output_root / "keep.txt").read_text(encoding="utf-8") == "do not overwrite"



def test_cli_demo_subcommand_runs_full_fake_workflow(tmp_path, monkeypatch, capsys):
    import sys

    from qa_factory.cli import main

    source_root = _source_checkout(tmp_path / "source")
    output_root = tmp_path / "cli-runs" / "DEMO-CLI"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "qa-factory",
            "demo",
            "--run-dir",
            str(output_root),
            "--repo-root",
            str(source_root),
        ],
    )

    assert main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["provider"] == "DemoProvider"
    assert result["scenarios"][0]["final_state"] == "COMPLETE"
    assert result["scenarios"][1]["final_state"] == "BLOCKED"
