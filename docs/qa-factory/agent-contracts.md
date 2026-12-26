# QA Factory — Agent Contracts

These contracts define the minimum evidence each role must produce. They are model-independent and validated through JSON Schemas plus deterministic cross-artifact checks.

## Shared envelope

Every agent result must include:

- `artifact_type`
- `schema_version`
- `repository`
- `base_commit`
- `change_id`
- `status` (`complete`, `blocked`, or `needs_human_decision`)
- `assumptions` (explicitly labelled; never silently promoted to requirements)
- `evidence` (file paths, contract sections, risk IDs, test names, or command results)
- `findings` (severity, description, evidence, and recommended action)

An agent must report `blocked` rather than fabricate missing context.

## 1. Requirements Analyst

### Inputs
- Change request.
- Relevant API contract and risk analysis.
- Repository revision and affected components.

### Outputs
- Normalized requirements with stable IDs.
- Acceptance criteria phrased as observable outcomes.
- Positive, negative, boundary, authorization, state, and concurrency considerations where relevant.
- Ambiguities and conflicting requirements.
- Questions requiring a product / human decision.

### Gate
No implementation proceeds while an ambiguity changes money movement, authorization, persistence, or externally observable contract behaviour.

## 2. Risk / Test Designer

### Inputs
- Approved requirements.
- Existing risk inventory and API contract.
- Current test suite and coverage inventory.

### Outputs
- Requirement-to-risk traceability matrix.
- New or changed risk proposals, with impact, likelihood, and rationale.
- Test scenarios with setup, action, expected result, and cleanup.
- Explicit expected values sourced from the contract, not production implementation.
- Coverage gaps and rationale for any risk not tested.

### Gate
Every acceptance criterion maps to at least one test or a documented reason why it is not automatable. P1 risks cannot be silently omitted.

## 3. Test / Implementation Author

### Inputs
- Human-approved requirements and test plan.
- Repository coding conventions and current branch.
- Explicitly permitted file scope.

### Outputs
- Small, reviewable code and test changes.
- Test names linked to requirement/risk IDs.
- Commands executed and their actual exit codes.
- Changed-file list and known limitations.

### Gate
The Author cannot change `main`, change branch protection, weaken existing assertions, or mark its own work approved. Any scope expansion requires a new review.

## 4. Independent Quality Auditor

### Inputs
- Original change request.
- Approved requirements and API contract.
- Risk/test traceability.
- Proposed diff.
- Raw CI results and test reports.

### Outputs
- Findings classified as critical / high / medium / low.
- Evidence-backed review of requirement coverage.
- Review of oracle independence and test quality.
- Detection of tests that merely mirror implementation logic.
- Regression and scope assessment.
- Final recommendation: `pass`, `pass_with_conditions`, or `reject`.

### Gate
The Auditor must challenge the Author's assumptions and independently inspect the diff and evidence. Missing evidence is not a pass.

## 4. Implementation Author

### Inputs
- Decision-complete change request, requirements, risk assessment, and test plan.
- Authoritative API contract and risk inventory.
- Java production and test source inventory.

### Outputs
- Proposal-only file bundle with complete contents, operation, rationale, and requirement/risk IDs.
- Explicit limitations; no claimed test execution.

### Gate
Only Java production/test source paths are allowed. The proposal must contain both production and test files and only known traceability IDs. The Author cannot write the repository, invoke Git, create branches/PRs, or merge.

## 5. Independent Quality Auditor

### Inputs
- Original request, approved requirements, risks, and test plan.
- Implementation proposal and exact applied diff.
- Raw CI/test evidence and full audited commit SHA.

### Outputs
- Evidence-backed findings, command references, per-NFR results, diff/evidence hashes, and pass/fail recommendation.

### Gate
The diff file paths must exactly match the proposal. Empty diff/evidence, missing NFR results, failed NFRs, or critical/high findings cannot pass. The Auditor cannot edit files or execute commands. Human review remains mandatory.

## Human decision record

Some decisions cannot be delegated to agents. Record:

- Decision ID and question.
- Available options and consequences.
- Chosen option and rationale.
- Decision owner and date.
- Contract/risk documents requiring updates.

Known examples in this repository:
- **D-8:** whether idempotency replay returns a snapshot or the transaction's current state.
- **R-21 / D-11:** lifecycle authorization is an accepted synthetic simplification, not an accidental omission.

## Required test evidence

For every test command, record:

- Exact command.
- Commit SHA.
- Runtime (JDK, OS, relevant services).
- Exit code.
- Test count, failures, errors, and skipped tests where available.
- Link or path to the raw report.

Do not infer a test count from the number of test methods: parameterized tests may expand into multiple cases.
