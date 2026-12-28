# QA Factory — Non-Functional Requirements Baseline

## 1. Scope

This baseline defines non-functional requirements for the **QA Factory tooling itself**: its deterministic control plane, local artifact persistence, audit trail, provider boundary, and CI execution.

It does not define the non-functional requirements of the transaction-processing application being tested. Those remain change-specific and must be derived from the product/API context when the workflow is extended to assess a particular change.

The machine-readable source of truth is [`nfr-baseline.json`](./nfr-baseline.json). This document explains the intent and enforcement.

## 2. Baseline requirements

| ID | Quality attribute | Priority | Acceptance focus | Enforcement |
|---|---|---:|---|---|
| NFR-SEC-01 | Security | P1 | Provider credentials are redacted from errors and are not persisted in artifacts. | Automated pytest |
| NFR-COST-01 | Cost control | P1 | CI and automated tests cannot make live model-provider requests. | Default-deny transport fixture + pytest |
| NFR-COST-02 | Cost control / auditability | P1 | Live requests are token-counted, budget-checked, output-capped, and recorded in a per-run ledger. | Mocked provider tests |
| NFR-REL-01 | Reliability | P1 | Rejected gates leave the run manifest and history unchanged. | Automated pytest |
| NFR-REL-02 | Data integrity | P1 | Successful artifact writes publish complete JSON and leave no temporary file. | Automated pytest |
| NFR-AUD-01 | Auditability | P1 | Advances and explicit blocks are recorded with their context and evidence/reason. | Automated pytest |
| NFR-DET-01 | Determinism | P1 | Re-validating unchanged artifacts produces the same result without mutating run state. | Automated pytest |
| NFR-PORT-01 | Portability | P2 | Package metadata and CI agree on Python 3.12+. | Automated pytest |

## 3. Quality-gate policy

The NFR checks are part of `qa_factory/tests` and therefore run in the existing **Python QA Factory tests** CI job on pull requests and pushes to configured branches.

A failure in an NFR test makes that CI job fail. The baseline JSON maps each automated NFR to its implementing test; a governance test checks that IDs are unique and that every referenced test exists.

The test suite blocks the provider's HTTP transport by default. Individual provider tests may replace that transport with a local mock, but no test is permitted to reach the live API. CI does not need an OpenAI API key and must not incur model-usage charges.

**Repository enforcement limitation:** the `main` branch currently has branch protection disabled. CI runs for pull requests, but GitHub does not yet technically require the CI result before a merge. Enabling the Python and Java checks as required status checks is a separate repository-settings change.

## 4. Security and cost boundaries

- Credentials may be supplied explicitly or through `OPENAI_API_KEY`; they must never be copied into run artifacts, history, committed fixtures, or surfaced error text.
- The provider sends the credential in the HTTPS Authorization header, not in the structured request body.
- Tests use fake providers or mocked HTTP responses. The default pytest fixture blocks the provider transport.
- Live provider use remains an explicit CLI action and may incur charges. This baseline does not authorize or trigger live calls.


- Before generation, the provider uses the Responses input-token-count endpoint and prices
  the full configured output-token allowance at caller-supplied rates.
- A per-run budget blocks generation when the maximum estimate exceeds remaining funds.
  Generation reserves the maximum estimate before the request is sent.
- Successful responses replace the reservation with a calculation based on returned input
  and output token usage. Unknown transport outcomes keep the reservation in place.
- The ledger excludes prompts, model output, and credentials. It is an estimate based on
  configured model/service-tier prices, not an invoice or an account-level spending cap.

## 5. Determinism and reliability boundaries

The determinism guarantee covers the **control plane**: schema validation, run-context checks, gate selection, and state-transition rules. Run IDs and timestamps are intentionally variable metadata. Model-generated analysis is probabilistic and is not claimed to be reproducible byte-for-byte.

The orchestrator must fail closed: rejected validations do not advance state or modify history. Successful JSON writes use a temporary sibling file followed by replacement; the tests verify the resulting file is complete and parseable.

## 6. Audit evidence

Each successful transition records its source state, destination state, timestamp, event type, and relevant artifact path. Explicit blocks record the reason. The run manifest is the local audit record; it is not tamper-proof storage or an authenticated identity system.

## 7. Deferred work

This first baseline intentionally avoids arbitrary performance thresholds without a representative workload and repeatable benchmark environment. Performance budgets, recovery testing under process termination, log/metrics retention, and tamper-evident audit storage should be introduced only with measurable workloads and an explicit threat model.

A future workflow increment should add **change-specific NFRs** to the Requirements Analyst output, risk mapping, test design, and verification artifact. Until those artifact contracts and gates exist, this baseline must not be mistaken for proof that every proposed product change has had its NFRs assessed.
