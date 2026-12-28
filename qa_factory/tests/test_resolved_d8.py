from __future__ import annotations

from pathlib import Path

import pytest

from qa_factory.engine import advance, create_run
from qa_factory.requirements_analyst import analyze_requirements


REPOSITORY = "andyhorbach/transaction-processing-qa"
BASE_COMMIT = "899982675c49b28fcece4bd58216126152a20c69"


class SnapshotReplayProvider:
    def __init__(self) -> None:
        self.instructions = ""

    def generate(self, *, instructions: str, input_text: str, schema: dict) -> dict:
        self.instructions = instructions
        assert "Snapshot replay" in input_text
        return {
            "summary": "The contract explicitly resolves D-8 as immutable snapshot replay.",
            "requirements": [{
                "id": "REQ-001",
                "statement": "A same-key/same-payload POST retry returns the original creation response snapshot.",
                "acceptance_criteria": [
                    "After the created transaction advances to COMPLETED, a retry of the original POST still returns the original PENDING response body.",
                    "The replay includes Idempotency-Replay: true and does not create another transaction."
                ],
                "source_refs": ["API Contract §2 — Resolved decisions (D-8)", "API Contract §5 — Idempotency semantics"],
                "risk_ids": ["R-07", "R-18"]
            }],
            "nfr_assessment": {
                "status": "not_applicable",
                "rationale": "The bounded contract clarification introduces no change-specific measurable NFR target."
            },
            "nfrs": [],
            "ambiguities": [],
            "decision_required": False
        }


def test_requirements_analyst_does_not_reopen_resolved_d8(tmp_path: Path) -> None:
    repo_root = tmp_path / "repo"
    docs = repo_root / "docs"
    docs.mkdir(parents=True)
    (docs / "api-contract.md").write_text(
        "# API Contract\n\n## 2. Resolved decisions\n"
        "| D-8 | Idempotency replay content | **Snapshot replay.** Same-key retry returns original PENDING body. |\n\n"
        "## 5. Idempotency semantics\nGET returns current resource state.\n",
        encoding="utf-8",
    )
    (docs / "risk-analysis.md").write_text(
        "# Risk Analysis\n\nR-07 Idempotency duplicate transaction.\nR-18 API and database state disagreement.\n",
        encoding="utf-8",
    )
    run_dir = tmp_path / "run"
    create_run(
        run_dir,
        repository=REPOSITORY,
        base_commit=BASE_COMMIT,
        change_id="D8-RESOLVED-TEST",
        request_text="Implement snapshot replay for same-key transaction-creation retries.",
    )
    advance(run_dir)
    provider = SnapshotReplayProvider()

    result = analyze_requirements(run_dir, repo_root=repo_root, provider=provider)

    assert result["ambiguities"] == []
    assert result["decision_required"] is False
    assert "Do not reopen a resolved decision" in provider.instructions
    assert advance(run_dir)["current_state"] == "RISK_REVIEW"
