# QA Factory — Phase 1

A deterministic workflow runner with opt-in structured model-backed analysis agents. The orchestrator owns validation and state transitions; agents produce run-bound artifacts and cannot write application code, operate Git, or merge pull requests.

## Requirements

- Python 3.12+
- pip

## Install

From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e "./qa_factory[dev]"
```

On Windows, activate with `.venv\\Scripts\\activate`.

## Start a run

```bash
qa-factory init \
  --run-dir .qa-factory/runs/CHANGE-001 \
  --repository andyhorbach/transaction-processing-qa \
  --base-commit <full-git-commit-sha> \
  --change-id CHANGE-001 \
  --request "Add a new transaction validation rule"
```

The command creates a run manifest and the initial `artifacts/change-request.json`.

## Workflow

The orchestrator enforces this sequence:

```text
INTAKE -> ANALYSIS -> RISK_REVIEW -> TEST_DESIGN
       -> IMPLEMENTATION -> VERIFICATION -> HUMAN_REVIEW
       -> COMPLETE
```

Any non-terminal state can be explicitly moved to `BLOCKED`. A human rejection also moves the run to `BLOCKED`.

For each stage, place the corresponding JSON file in the run's `artifacts/` directory:

| Stage being left | Required artifact |
|---|---|
| INTAKE | `change-request.json` |
| ANALYSIS | `requirements-analysis.json` |
| RISK_REVIEW | `risk-assessment.json` |
| TEST_DESIGN | `test-plan.json` |
| IMPLEMENTATION | `implementation-report.json` |
| VERIFICATION | `verification-report.json` |
| HUMAN_REVIEW | `human-decision.json` |

Every artifact must match the run's `change_id`, `repository`, and `base_commit`. All artifacts are validated against `schemas/artifact.schema.json`.

Additional gates:
- Requirements with unresolved ambiguities or a required human decision cannot pass the ANALYSIS gate.
- Verification must have `outcome: "pass"`.
- Only an explicit human `decision: "approve"` can complete a run.
- A human `decision: "reject"` blocks a run.

## Commands

```bash
qa-factory status .qa-factory/runs/CHANGE-001
qa-factory validate .qa-factory/runs/CHANGE-001 requirements-analysis
qa-factory advance .qa-factory/runs/CHANGE-001
qa-factory block .qa-factory/runs/CHANGE-001 --reason "D-8 needs a product decision"
```

`advance` passes exactly one gate. It never skips a state. Failed validation leaves the run unchanged.

## Tests

```bash
cd qa_factory
python -m pip install -e ".[dev]"
python -m pytest
```

The tests cover required artifacts, schema and run-context validation, ambiguity blocking, verification gating, human approval/rejection, terminal states, the QA Factory NFR baseline, and a retrospective end-to-end D-8 change-request run using deterministic fixtures.

## Deliberate limitations

- No automatic artifact authoring.
- No application-code modification.
- No Git operations or branch writes by the orchestrator.
- No automatic PR approval or merge.
- No secrets or production data handling.

This phase validates orchestration mechanics before introducing probabilistic agent behaviour. The CLI records a human-decision artifact but does not authenticate the person who created it; approval must therefore be supplied and reviewed through the repository's normal human review process.

## Requirements Analyst (Phase 2)

The first agent reads the run change-request artifact plus the authoritative
API contract and risk analysis, then writes artifacts/requirements-analysis.json.
It does not read application code as an oracle and cannot modify source code,
Git branches, or pull requests.

The OpenAI provider is opt-in and makes a billable API request. No API call is
made by init, status, validate, advance, or the test suite.

```bash
export OPENAI_API_KEY="..."
# Optional: export OPENAI_MODEL="..."
# Supply the current standard token prices for the selected model and service tier.
# Values below are examples only; copy the current prices from the official pricing page.
export QA_FACTORY_BUDGET_USD="0.10"
export QA_FACTORY_INPUT_USD_PER_1M_TOKENS="<uncached-input-price>"
export QA_FACTORY_OUTPUT_USD_PER_1M_TOKENS="<output-price>"
export QA_FACTORY_MAX_OUTPUT_TOKENS="2048"

# First count the exact input tokens and inspect the maximum estimated cost.
# This calls /v1/responses/input_tokens but does not generate a model response.
qa-factory analyze-requirements .qa-factory/runs/CHANGE-001 \
  --repo-root . \
  --provider openai \
  --estimate-only

# After reviewing the estimate, run the agent without --estimate-only.
qa-factory analyze-requirements .qa-factory/runs/CHANGE-001 \
  --repo-root . \
  --provider openai
qa-factory analyze-requirements .qa-factory/runs/CHANGE-001 \
  --repo-root . \
  --provider openai
```

The agent output is validated against a strict response schema and then the
existing run-bound artifact schema. The orchestrator blocks the ANALYSIS
gate when ambiguities or human decisions remain. D-8 is resolved in the current API
contract as snapshot replay; the analyst follows the supplied contract and only raises
D-8 when that specific contract still leaves the decision unresolved. R-21 remains
accepted under D-11; D-13/R-20 remains deferred.

Model refusals, incomplete responses, transport failures, and invalid JSON are
reported as errors; they are not converted into successful artifacts.


## Cost guard and request accounting

Every OpenAI-backed stage requires a per-run budget and explicit input/output prices.
Configure these with \`QA_FACTORY_BUDGET_USD\`, \`QA_FACTORY_INPUT_USD_PER_1M_TOKENS\`,
\`QA_FACTORY_OUTPUT_USD_PER_1M_TOKENS\`, or pass the corresponding CLI options:
\`--budget-usd\`, \`--input-usd-per-1m-tokens\`, and \`--output-usd-per-1m-tokens\`.
The rates must match the chosen model, context-length band, and service tier. They are
intentionally not hard-coded; consult the current [OpenAI API pricing page](https://openai.com/api/pricing/).

Before every generation, the provider calls the Responses input-token-count endpoint with
the same model, instructions, input, and JSON schema. The estimate prices all input at the
configured uncached rate and reserves the full \`--max-output-tokens\` allowance (default
2048). This is a conservative estimate based on the configured rates, not an invoice or a
substitute for the Platform usage dashboard. The response's actual input/output token usage
replaces the reservation in the ledger after a completed response. Reasoning tokens are
included in output token usage.

Use \`--estimate-only\` to print the preflight estimate without sending a generation request,
reserving budget, or creating the stage artifact. The input-token-count endpoint is still
called, so this mode requires \`OPENAI_API_KEY\` and network access. Remove \`--estimate-only\`
only after reviewing \`within_budget\` and the estimated maximum cost.

Each run stores a \`cost-ledger.json\` in its run directory. It records model IDs, token counts,
configured rates, estimated reservations, response IDs, request status, and actual calculated
costs; it never stores prompts, model output, or API keys. All paid stages in that run share
the same cumulative budget. Keep stages sequential for a run. If a request times out or fails
after reservation, the full reservation remains counted because the provider may already
have accepted and billed it; review the provider usage dashboard before manually reconciling
such an entry. A ledger rejects attempts to silently change the run budget.

A completed response's calculated cost uses the configured uncached input rate even when
some input tokens were cached, which is conservative. Incorrect prices, a different service
tier, regional/FedRAMP surcharges, or later pricing changes can make the ledger estimate
differ from the invoice. The cost guard blocks a request when its configured maximum estimate
would exceed the remaining run budget. It does not set an account-level OpenAI spending limit.

## Risk Analyst and Test Designer

After the Requirements Analyst has produced a decision-complete artifact and the run
has advanced to RISK_REVIEW, run:

```bash
qa-factory assess-risks .qa-factory/runs/CHANGE-001 --repo-root . --provider openai
```

This maps requirements to existing R-IDs and classifies coverage as automated, manual,
accepted, or deferred. Unknown risk IDs are rejected. R-21 must remain accepted when
present; R-20 must remain deferred when present. Requirement-linked risks cannot be omitted.

After advancing to TEST_DESIGN, run:

```bash
qa-factory design-tests .qa-factory/runs/CHANGE-001 --repo-root . --provider openai
```

The Test Designer consumes requirements, risk assessment, and the API contract. The
orchestrator rejects unknown traceability IDs, missing requirement coverage, and any
automated risk without at least one linked scenario. Expected results must come from
the contract, not implementation code.

Both commands explicitly invoke the OpenAI provider and may incur API charges. CI uses
fake providers and makes no network calls. Neither agent can edit application source,
operate Git, create or approve PRs, or merge changes.

## Non-Functional Requirements baseline

The QA Factory has a separate NFR baseline for the tooling itself. It defines testable
requirements for credential redaction, zero live provider calls in CI, fail-closed gates,
artifact integrity, transition auditability, deterministic validation, and Python runtime
compatibility.

See [`docs/qa-factory/nfr-baseline.md`](../docs/qa-factory/nfr-baseline.md) for the rationale
and enforcement policy and [`docs/qa-factory/nfr-baseline.json`](../docs/qa-factory/nfr-baseline.json)
for the machine-readable catalogue. NFR regression tests live in
`qa_factory/tests/test_nfr.py` and run as part of the standard pytest command above. The test
suite blocks live provider HTTP requests by default; provider-specific tests use local mocks.

This baseline applies to QA Factory infrastructure, not to the product-level NFRs of each
proposed transaction-processing change. Product-level NFR extraction and traceability are
implemented separately in the change-specific NFR workflow documented above.


## Implementation Author and Independent Quality Auditor (Phase 3)

After the run reaches `IMPLEMENTATION`, the Implementation Author creates a structured patch proposal:

```bash
qa-factory author-implementation .qa-factory/runs/CHANGE-001 --repo-root .
```

This command explicitly invokes the OpenAI provider and may incur API charges. It reads the approved requirements, risk assessment, test plan, API contract, risk inventory, Java source/test files, and existing Flyway migrations. Do not use it with production secrets, customer data, or confidential code; the Author refuses a subset of common hard-coded secret patterns but that is not a complete secret scanner. It writes `artifacts/implementation-proposal.json` and `artifacts/implementation-report.json`. **It does not modify repository files, create branches, commit, or run tests.** The proposal is restricted to Java production/test files and versioned Flyway SQL migrations under src/main/resources/db/migration, requires requirement/risk traceability, and must include both production and automated test files. Review and apply the proposal manually on an isolated feature branch.

After applying the proposal and running the relevant tests/CI, save the complete applied diff and raw test/CI output to files. Advance the run to `VERIFICATION`, then invoke the independent Auditor:

```bash
qa-factory audit-implementation .qa-factory/runs/CHANGE-001 \
  --diff-file /path/to/applied.diff \
  --evidence-file /path/to/raw-test-evidence.txt \
  --commit-sha <full-40-character-commit-sha>
```

This also invokes the opt-in provider and may incur API charges. The Auditor verifies that the local checkout HEAD equals the supplied commit SHA, checks that each applied Java or allowed Flyway migration file exactly matches the proposal, and receives the authoritative API contract and risk inventory alongside the original request, requirements, risk assessment, test plan, complete diff, and raw evidence. The evidence file must include the audited full commit SHA and the exact test commands whose results it contains. The diff paths must exactly match the proposal. The Auditor writes `artifacts/independent-audit.json` and the standard `verification-report.json`. Critical/high findings, failed NFR results, missing audit evidence, or a non-pass recommendation block the workflow. The human still reviews the PR and explicitly approves or rejects the run.

CI uses fake providers only. These commands are not run by CI and no API key is required for automated tests.

## Retrospective D-8 workflow test

The standard CI test suite includes a retrospective end-to-end run against the real D-8
snapshot-replay change request. It starts from the historical commit where D-8 was already
resolved in the API contract but the implementation had not yet been applied, then drives
Requirements Analyst → Risk Analyst → Test Designer → Implementation Author → Independent
Auditor with a deterministic fixture provider. The test reconstructs the product Java files,
the V3 Flyway migration, and the API regression test from the merged PR #8 source.

This test uses no model or network/API calls. Its provider outputs and Auditor PASS are
scripted fixtures, so it proves orchestration, traceability, path/content integrity, and
workflow gates—not model reasoning. The raw evidence links the reconstruction to the
successful CI run on the original merged implementation. The workflow retains full Git
history for the historical base checkout and uploads the run artifacts as
`qa-factory-d8-retrospective`.

## Deterministic end-to-end demo

Run the complete QA Factory lifecycle without an API key, model calls, or network access:

```bash
qa-factory demo --run-dir .qa-factory/runs/DEMO-001 --repo-root .
```

The command uses a deterministic DemoProvider for all five roles: Requirements Analyst,
Risk Analyst, Test Designer, Implementation Author, and Independent Quality Auditor. It
runs two isolated synthetic repositories:

1. A passing audit that traverses INTAKE → ANALYSIS → RISK_REVIEW → TEST_DESIGN →
   IMPLEMENTATION → VERIFICATION → HUMAN_REVIEW → COMPLETE.
2. A scripted critical finding that causes the verification gate to refuse progression
   and records the run as BLOCKED.

The output directory contains both run manifests and artifacts, the isolated synthetic
Git workspaces, the applied diff, synthetic evidence, and demo-summary.json. Use a new,
empty output directory for each run; the command refuses to overwrite a non-empty one.

Important limits: this is an orchestration and artifact-binding demonstration, not a
real model evaluation or product test run. The critical finding is scripted. Java files
are applied only in the synthetic workspace and are not compiled or executed. The
COMPLETE path uses a clearly marked DEMO-only approval fixture, not a real human approval.
The summary records zero OpenAI API calls and zero network requests.
