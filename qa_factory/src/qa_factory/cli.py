"""Command-line interface for the QA Factory."""

from __future__ import annotations

import argparse
import json
import sys
import shlex
import os
from pathlib import Path

from qa_factory.engine import FactoryError, advance, block_run, create_run, load_run, validate_artifact
from qa_factory.cost_control import CostBudgetExceeded
from qa_factory.providers import EstimateOnlyError, OpenAIResponsesProvider, ProviderError
from qa_factory.requirements_analyst import analyze_requirements
from qa_factory.risk_analyst import assess_risks
from qa_factory.test_designer import design_tests
from qa_factory.implementation_author import author_implementation
from qa_factory.quality_auditor import audit_implementation
from qa_factory.demo import run_demo


def _add_cost_options(command: argparse.ArgumentParser) -> None:
    """Require explicit prices and a per-run budget for every live model call."""
    command.add_argument("--budget-usd", type=float, default=os.getenv("QA_FACTORY_BUDGET_USD"),
                         help="maximum cumulative USD budget for this run (or QA_FACTORY_BUDGET_USD)")
    command.add_argument("--input-usd-per-1m-tokens", type=float,
                         default=os.getenv("QA_FACTORY_INPUT_USD_PER_1M_TOKENS"),
                         help="uncached input price per 1M tokens for the selected model/tier")
    command.add_argument("--output-usd-per-1m-tokens", type=float,
                         default=os.getenv("QA_FACTORY_OUTPUT_USD_PER_1M_TOKENS"),
                         help="output price per 1M tokens for the selected model/tier")
    command.add_argument("--max-output-tokens", type=int,
                         default=int(os.getenv("QA_FACTORY_MAX_OUTPUT_TOKENS", "2048")),
                         help="hard cap for generated output tokens (default: 2048)")
    command.add_argument("--estimate-only", action="store_true",
                         help="count input tokens and print an estimate; do not generate or write an artifact")


def _create_provider(args: argparse.Namespace) -> OpenAIResponsesProvider:
    return OpenAIResponsesProvider(
        model=args.model,
        budget_usd=args.budget_usd,
        input_usd_per_1m_tokens=args.input_usd_per_1m_tokens,
        output_usd_per_1m_tokens=args.output_usd_per_1m_tokens,
        max_output_tokens=args.max_output_tokens,
        ledger_path=args.run_dir / "cost-ledger.json",
        estimate_only=args.estimate_only,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qa-factory", description="QA Factory workflow runner")
    commands = parser.add_subparsers(dest="command", required=True)

    demo = commands.add_parser("demo", help="run a full deterministic workflow with fake providers; no API calls")
    demo.add_argument("--run-dir", type=Path, default=Path(".qa-factory/runs/DEMO-001"))
    demo.add_argument("--repo-root", type=Path, default=Path.cwd(), help="project checkout containing docs/api-contract.md and docs/risk-analysis.md")

    init = commands.add_parser("init", help="create a new QA Factory run")
    init.add_argument("--run-dir", type=Path, required=True)
    init.add_argument("--repository", required=True, help="owner/repository")
    init.add_argument("--base-commit", required=True)
    init.add_argument("--change-id", required=True)
    init.add_argument("--request", required=True, help="short change request")

    status = commands.add_parser("status", help="show current run state")
    status.add_argument("run_dir", type=Path)

    validate = commands.add_parser("validate", help="validate an artifact against its JSON Schema")
    validate.add_argument("run_dir", type=Path)
    validate.add_argument("artifact_type", choices=[
        "change-request", "requirements-analysis", "risk-assessment", "test-plan",
        "implementation-report", "verification-report", "human-decision",
    ])

    analyst = commands.add_parser(
        "analyze-requirements",
        help="run the Requirements Analyst (makes a paid API call when OpenAI is selected)",
    )
    analyst.add_argument("run_dir", type=Path)
    analyst.add_argument("--repo-root", type=Path, required=True, help="local repository checkout")
    analyst.add_argument("--provider", choices=["openai"], default="openai")
    analyst.add_argument("--model", help="OpenAI model; defaults to OPENAI_MODEL or gpt-6.3-astra")
    _add_cost_options(analyst)

    risk = commands.add_parser("assess-risks", help="run the Risk Analyst (makes a paid API call)")
    risk.add_argument("run_dir", type=Path)
    risk.add_argument("--repo-root", type=Path, required=True)
    risk.add_argument("--provider", choices=["openai"], default="openai")
    risk.add_argument("--model", help="OpenAI model; defaults to OPENAI_MODEL")
    _add_cost_options(risk)

    designer = commands.add_parser("design-tests", help="run the Test Designer (makes a paid API call)")
    designer.add_argument("run_dir", type=Path)
    designer.add_argument("--repo-root", type=Path, required=True)
    designer.add_argument("--provider", choices=["openai"], default="openai")
    designer.add_argument("--model", help="OpenAI model; defaults to OPENAI_MODEL")
    _add_cost_options(designer)

    author = commands.add_parser("author-implementation", help="generate a reviewable patch proposal (paid API call with OpenAI)")
    author.add_argument("run_dir", type=Path)
    author.add_argument("--repo-root", type=Path, required=True)
    author.add_argument("--provider", choices=["openai"], default="openai")
    author.add_argument("--model", help="OpenAI model; defaults to OPENAI_MODEL")
    _add_cost_options(author)

    auditor = commands.add_parser("audit-implementation", help="independently audit an applied diff and raw test evidence (paid API call with OpenAI)")
    auditor.add_argument("run_dir", type=Path)
    auditor.add_argument("--repo-root", type=Path, required=True, help="applied Git checkout at the audited commit")
    auditor.add_argument("--diff-file", type=Path, required=True)
    auditor.add_argument("--evidence-file", type=Path, required=True)
    auditor.add_argument("--commit-sha", required=True, help="full SHA of the commit represented by the diff")
    auditor.add_argument("--provider", choices=["openai"], default="openai")
    auditor.add_argument("--model", help="OpenAI model; defaults to OPENAI_MODEL")
    _add_cost_options(auditor)

    step = commands.add_parser("advance", help="pass the current gate and advance one state")
    step.add_argument("run_dir", type=Path)

    block = commands.add_parser("block", help="block a run with a recorded reason")
    block.add_argument("run_dir", type=Path)
    block.add_argument("--reason", required=True)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "demo":
            result = run_demo(args.run_dir, repo_root=args.repo_root, invocation=shlex.join(sys.argv))
        elif args.command == "init":
            result = create_run(
                args.run_dir, repository=args.repository, base_commit=args.base_commit,
                change_id=args.change_id, request_text=args.request,
            )
        elif args.command == "status":
            result = load_run(args.run_dir)
        elif args.command == "validate":
            result = validate_artifact(args.run_dir, args.artifact_type)
        elif args.command == "analyze-requirements":
            provider = _create_provider(args)
            result = analyze_requirements(args.run_dir, repo_root=args.repo_root, provider=provider)
        elif args.command == "assess-risks":
            provider = OpenAIResponsesProvider(model=args.model)
            result = assess_risks(args.run_dir, repo_root=args.repo_root, provider=provider)
        elif args.command == "design-tests":
            provider = OpenAIResponsesProvider(model=args.model)
            result = design_tests(args.run_dir, repo_root=args.repo_root, provider=provider)
        elif args.command == "author-implementation":
            provider = OpenAIResponsesProvider(model=args.model)
            result = author_implementation(args.run_dir, repo_root=args.repo_root, provider=provider)
        elif args.command == "audit-implementation":
            provider = OpenAIResponsesProvider(model=args.model)
            result = audit_implementation(
                args.run_dir, repo_root=args.repo_root, diff_file=args.diff_file, evidence_file=args.evidence_file,
                commit_sha=args.commit_sha, provider=provider
            )
        elif args.command == "advance":
            result = advance(args.run_dir)
        elif args.command == "block":
            result = block_run(args.run_dir, args.reason)
        else:  # pragma: no cover - argparse enforces known commands
            parser.error("unknown command")
            return 2
    except EstimateOnlyError as exc:
        print(json.dumps(exc.estimate, indent=2, ensure_ascii=False))
        return 0
    except (FactoryError, ProviderError, CostBudgetExceeded, OSError, ValueError) as exc:
        print(f"qa-factory: error: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
