# AI-driven QA Factory — Architecture

## 1. Purpose

The QA Factory is an assisted engineering workflow that turns a proposed change into reviewable requirements, risk-linked tests, implementation proposals, and independent verification evidence.

It extends the existing Transaction Processing QA project. It does **not** replace the current test suite, API contract, risk inventory, or human review.

The first implementation is deliberately provider-agnostic. Agent orchestration, artifact contracts, and policy must not depend on one model vendor.

## 2. Existing system boundaries

The current repository remains the system under test:

- Java 25 / Spring Boot 4 application.
- PostgreSQL persistence.
- RestAssured and JUnit 5 black-box API tests.
- `docs/risk-analysis.md` is the risk source of truth.
- `docs/api-contract.md` is the behaviour source of truth.
- `LedgerOracle` independently recomputes balances from completed transaction history.

The factory initially operates as a separate workflow under `docs/qa-factory/` and future tooling under `qa-factory/`. It must not be coupled to production application packages.

## 3. Logical architecture

```text
Change request / feature brief
            |
            v
   Orchestrator (state machine)
            |
            +--> Requirements Analyst
            |        |
            |        v
            |   Requirement & ambiguity report
            |
            +--> Risk / Test Designer
            |        |
            |        v
            |   Risk traceability + test plan
            |
            +--> Test / Implementation Author
            |        |
            |        v
            |   Proposed code and tests
            |
            +--> Independent Quality Auditor
                     |
                     v
             Findings + evidence report
                     |
                     v
              Human approval / PR
```

The diagram represents logical roles, not a requirement to run four separate model instances. The first implementation may execute roles sequentially through one provider adapter.

## 4. Workflow states

1. `INTAKE` — capture the requested change and repository revision.
2. `ANALYSIS` — extract requirements, assumptions, and ambiguities.
3. `RISK_REVIEW` — map requirements to existing risks; identify new risks.
4. `TEST_DESIGN` — propose positive, negative, boundary, state, and concurrency cases as applicable.
5. `IMPLEMENTATION` — prepare code/test changes on an isolated branch.
6. `VERIFICATION` — run CI and independent review against the contract.
7. `HUMAN_REVIEW` — publish evidence and request a human decision.
8. `COMPLETE` or `BLOCKED` — terminal outcome with reasons.

A failed gate cannot be bypassed by a later agent. The orchestrator records the failed state and evidence.

## 5. Agent responsibilities

| Role | Owns | Must not do |
|---|---|---|
| Requirements Analyst | Requirement extraction, acceptance criteria, ambiguity detection | Invent missing business decisions |
| Risk / Test Designer | Risk mapping, coverage gaps, test scenarios | Derive expected results from implementation code |
| Test / Implementation Author | Proposed code and automated tests | Modify protected branches or self-approve |
| Independent Quality Auditor | Review contract alignment, test independence, evidence, regressions | Accept its own implementation as sufficient proof |

The Auditor receives the change request, contract, risk inventory, proposed diff, and test evidence. It should not rely solely on the Author's explanation.

## 6. Non-negotiable quality and safety rules

- `main` is never an agent write target.
- All changes are isolated on a feature branch and proposed through a Pull Request.
- No agent may merge a Pull Request, approve its own changes, or disable required checks.
- No production credentials, real customer data, or secrets are sent to a model.
- The API contract and risk analysis are authoritative inputs; application code is not an oracle for expected behaviour.
- Ambiguities block implementation when they affect observable behaviour or money/security invariants.
- Accepted risks remain accepted unless a human explicitly changes scope. In particular, R-21 is documented as accepted under D-11.
- Open decisions remain open until resolved by a human. In particular, D-8 must not be silently guessed.
- Every generated test must state its requirement/risk traceability and expected observable outcome.
- Existing tests are regression evidence and must not be weakened to make a change pass.
- A green test run is evidence for executed scenarios, not proof that the system is defect-free.

## 7. Initial quality gates

A proposed change is eligible for human review only when:

1. Requirements and acceptance criteria are explicit.
2. Relevant risks are mapped; uncovered P1 risks are explained.
3. Expected outcomes are independent of implementation logic.
4. Existing and new automated tests pass.
5. No unexplained regression or test deletion is present.
6. The Auditor has no unresolved critical/high finding.
7. The PR contains a concise summary, test evidence, known limitations, and human decisions required.

The initial CI workflow runs the Maven test suite. More gates (formatting, static analysis, mutation testing, coverage policy) are intentionally deferred until their configuration is justified and validated.

## 8. Provider adapter

The future model integration should expose a narrow interface:

- `analyze(role, inputArtifacts) -> structuredArtifact`
- `validate(schema, artifact) -> validationResult`

Provider-specific SDKs, credentials, retry logic, and model selection belong behind the adapter. Agent outputs must be schema-validated before the orchestrator accepts them.

The system must support a deterministic dry-run mode using fixture inputs and recorded outputs. This makes orchestration tests possible without network calls or model costs.

## 9. Phased delivery

- **Phase 0 (merged in PR #1):** architecture, role contracts, baseline GitHub Actions CI.
- **Phase 1 (implemented in the current branch):** deterministic Python orchestrator, JSON Schema artifact validation, guarded transitions, CLI, and automated tests; no LLM calls.
- **Phase 2 (in progress):** opt-in OpenAI Responses provider adapter, Requirements Analyst, Risk Analyst, and Test Designer. All three agents produce artifacts only; the implementation author remains a later increment.
- **Phase 3:** isolated branch authoring and independent Auditor.
- **Phase 4:** mutation testing, fault injection, richer reporting, and policy hardening.

## 10. Explicit non-goals for Phase 0

- No autonomous production-code changes.
- No automatic merge or deployment.
- No model API key or paid model dependency.
- No modification to the existing application or test suite.
- No claim that agents have executed or validated code merely by generating a plan.

## 11. Phase 2 — Requirements Analyst boundary

The Requirements Analyst is the first model-backed role. It receives only the
change-request artifact and the two authoritative documents:
docs/api-contract.md and docs/risk-analysis.md. It does not inspect Java
implementation code. It emits structured requirements, acceptance criteria,
source references, risk IDs, and ambiguities.

The OpenAI Responses adapter is opt-in at the CLI. Invoking it may incur API
charges; the deterministic test suite uses a fake provider and makes no network
calls. Structured output is schema-validated, then validated again against the
run artifact schema. The agent has no tools for source-code writes, Git, PRs,
or merges.

D-8 is explicitly escalated whenever relevant to the request. R-21 remains
accepted under D-11. D-13/R-20 remains deferred. No agent may resolve those
decisions by inference.

## 12. Risk Analyst and Test Designer boundaries

The Risk Analyst consumes the requirements artifact and the authoritative risk inventory.
It may select only existing R-IDs, must include requirement-linked risks, and cannot
reclassify R-21 (accepted under D-11) or R-20 (deferred under D-13) when they are relevant.

The Test Designer consumes requirements, risk assessment, and the API contract. It must
cover every requirement and every risk classified as automated. Deterministic validation
rejects unknown requirement/risk references, duplicate scenario IDs, and missing coverage.
Expected results must be observable and contract-derived, never inferred from implementation.

Both agents use the same explicit opt-in provider adapter. Their tests use fake providers
and never call external APIs. They cannot write application code or perform GitHub actions.

## 13. Non-functional requirements baseline

The first NFR baseline is defined for the QA Factory itself, not for the transaction-processing
application under test. The authoritative, machine-readable catalogue is
[`nfr-baseline.json`](./nfr-baseline.json); the rationale, scope, acceptance criteria, and
enforcement limits are documented in [`nfr-baseline.md`](./nfr-baseline.md).

The baseline currently covers:

- credential redaction and provider isolation;
- no live model-provider calls from tests or CI;
- fail-closed state transitions;
- complete/atomic JSON artifact publication;
- auditable state transitions and explicit block reasons;
- deterministic artifact validation and gate decisions;
- alignment between the declared Python minimum and CI runtime.

Each automated NFR maps to an executable pytest test. The shared pytest fixture blocks the
provider HTTP transport by default; tests that need to exercise provider error handling replace
it with a local mocked response. The existing Python CI job runs the entire test directory, so
these checks execute with the normal QA Factory regression suite and require no API key.

Scope limitations are explicit: this baseline does not yet assess change-specific product NFRs,
does not provide tamper-proof audit storage, and does not define performance budgets without a
representative benchmark workload. The next workflow extension should add change-specific NFR
extraction and traceability to the Requirements Analyst, Risk Analyst, Test Designer, and
verification artifacts.

The repository's `main` branch is not currently protected. Therefore CI failures are visible
on pull requests but are not technically configured as a required merge status check yet.
