# AgentReview — Specification

**Subtitle:** Cross-model code review skill for coding agents  
**Version:** 0.1 Draft

## 1. Purpose

AgentReview enables a primary coding agent to request an independent code review from a different coding model and then critically verify that review before applying changes.

The first supported workflow is:

**Codex -> Claude Code -> Codex verification**

The purpose is not to make Claude Code authoritative. The purpose is to introduce an independent model perspective while keeping final technical judgment with the primary agent and the project's specifications/tests.

## 2. Problem

Coding agents can review their own work, but self-review can preserve assumptions made during implementation.

Using a second model can reveal:

- correctness defects;
- specification mismatches;
- regressions;
- missing edge cases;
- architecture violations;
- security problems;
- insufficient tests.

However, external AI review also produces false positives and subjective suggestions.

AgentReview therefore requires a second stage: the primary agent verifies every external finding before changing code.

## 3. Goals

v0.1 MUST:

1. Allow Codex to invoke a locally installed Claude Code CLI for independent review.
2. Keep Claude Code in a review-only/read-only role.
3. Support `quick`, `milestone`, and `deep` review modes.
4. Provide Claude with enough scoped context to perform a useful review.
5. Return structured findings with severity and evidence.
6. Require Codex to classify each finding as `VALID`, `PARTIALLY_VALID`, or `INVALID`.
7. Permit fixes only after independent verification.
8. Work with ordinary Git repositories.
9. Preserve uncommitted and unrelated user work.
10. Fail safely when Claude Code is unavailable, unauthenticated, or cannot be run safely.

## 4. Non-Goals

v0.1 does NOT aim to provide:

- reviewer providers other than Claude Code;
- multi-model voting or consensus;
- autonomous PR merging;
- cloud review infrastructure;
- a GUI;
- an IDE extension;
- automatic publication of review results;
- unrestricted reviewer shell access;
- automatic acceptance of reviewer recommendations;
- general-purpose multi-agent orchestration.

These may be considered later but must not complicate v0.1 unnecessarily.

**Gemini CLI is explicitly not planned.** The next planned reviewer backend after v0.1 is **Grok Build**.

## 5. Terminology

**Primary Agent**  
The coding agent responsible for implementation and final verification. In v0.1 this is Codex.

**Reviewer**  
An independent external coding model. In v0.1 this is Claude Code.

**Finding**  
A concrete potential defect reported by the Reviewer.

**Verification**  
The Primary Agent's independent investigation of a Finding.

**Review Range**  
The code/change scope presented to or inspected by the Reviewer.

## 6. Workflow

### 6.1 Preflight

AgentReview must:

1. confirm execution occurs inside an appropriate Git repository;
2. inspect repository status;
3. stop with a dedicated error when unresolved merge conflicts exist;
4. determine the intended review scope/range;
5. detect whether the Claude Code CLI is available;
6. detect/report invocation or authentication failure clearly;
7. establish a safe review-only invocation strategy.

It must not modify the working tree during preflight.

### 6.2 Context Preparation

AgentReview prepares a concise review brief containing, when applicable:

- review objective;
- review mode;
- change summary;
- intended Git diff/range;
- relevant specification path(s);
- relevant implementation plan path(s);
- acceptance criteria;
- architecture/ADR references;
- tests already run;
- known concerns from the primary agent.

The brief should guide Claude toward relevant evidence without forcing unnecessary full-repository exploration.

AgentReview records the requested paths, the paths actually presented to the reviewer, and every dropped requested path with its exclusion reason. If no requested path remains reviewable, it must stop before invoking Claude Code instead of treating the empty review as success.

### 6.3 Reviewer Invocation

Claude Code is invoked as an independent reviewer.

The reviewer must be instructed to:

- not edit source files;
- inspect actual code rather than rely only on the brief;
- report only concrete, actionable issues;
- prioritize material defects;
- avoid cosmetic/style-only comments;
- include severity;
- include file/location evidence where possible;
- explain impact and reasoning.

### 6.4 Reviewer Output

Each finding should contain at least:

- ID;
- severity;
- title;
- file/path;
- location when known;
- category;
- evidence;
- explanation;
- suggested direction, when useful.

Suggested categories:

- `correctness`
- `security`
- `spec-compliance`
- `architecture`
- `regression`
- `edge-case`
- `testing`
- `maintainability`

Maintainability findings must identify a concrete engineering risk; subjective cleanup suggestions should be omitted.

### 6.5 Codex Verification

Codex verifies every finding independently.

For every finding it records:

- verdict: `VALID`, `PARTIALLY_VALID`, or `INVALID`;
- verification evidence;
- reasoning;
- intended action.

Codex must not treat reviewer confidence or severity as proof.

### 6.6 Correction

For verified issues:

- apply the smallest correct fix;
- add/update tests when appropriate;
- avoid unrelated refactoring;
- preserve project architecture and specification.

For invalid findings:

- make no change solely to satisfy the reviewer.

### 6.7 Validation

After corrections:

- run relevant targeted tests;
- run required project validation defined by project instructions;
- report failures honestly;
- do not claim completion if required validation fails.

## 7. Review Modes

### 7.1 Quick

Purpose: routine review with low context/token cost.

Primary inputs:

- current/selected Git diff;
- directly affected code;
- directly affected tests.

Primary concerns:

- obvious bugs;
- regressions;
- high-confidence security problems;
- missing regression tests.

Quick review should avoid broad architectural analysis unless the diff clearly requires it.

### 7.2 Milestone

Purpose: review a completed feature or implementation phase.

Inputs may include:

- specification;
- implementation plan;
- acceptance criteria;
- relevant diff;
- related implementation;
- relevant tests;
- architecture constraints.

Primary concerns:

- specification compliance;
- correctness;
- architecture;
- edge cases;
- regression risk;
- test completeness.

### 7.3 Deep

Purpose: release/high-assurance review.

Inputs may include broader relevant repository context:

- specification;
- plans;
- ADRs;
- architecture documentation;
- implementation;
- tests;
- security-sensitive code paths.

Primary concerns include all milestone concerns plus deeper cross-component and security analysis.

Deep mode must not become an excuse for unrelated redesign.

## 8. Safety Requirements

### AR-SAFE-001 — No reviewer edits

Claude Code must not intentionally modify project files during review.

### AR-SAFE-002 — No silent permission bypass

AgentReview must not silently use dangerous/unrestricted permission modes.

### AR-SAFE-003 — Preserve user work

AgentReview must not reset, clean, overwrite, revert, or discard unrelated working-tree changes.

### AR-SAFE-004 — Secrets

AgentReview must not intentionally collect or place secrets into review briefs. `.env`, credentials, tokens, private keys, and similar data should be excluded unless the user explicitly and knowingly requests otherwise.

### AR-SAFE-005 — Fail closed

If a safe reviewer invocation cannot be established, AgentReview should stop and explain the problem rather than silently reducing safety.

## 9. Error Handling

AgentReview must produce useful errors for at least:

- not inside a Git repository;
- Claude Code executable not found;
- Claude authentication/invocation failure;
- reviewer timeout/interruption;
- malformed/unparseable reviewer output;
- unavailable review range;
- an empty review scope after safety filtering;
- unresolved merge conflicts;
- test/validation failure.

Reviewer failure must not damage the working tree.

## 10. Review Artifact

The JSON artifact is the canonical machine-readable record. A deterministic Markdown rendering is created for humans.

Recommended structure:

```text
# AgentReview Result

Mode:
Reviewer:
Review range:

## Coverage
Requested paths:
Reviewed paths:
Dropped paths and reasons:

## Finding AR-001
Severity:
Category:
Location:
Reviewer assessment:

### Primary-agent verification
Verdict:
Evidence:
Reasoning:
Action:

## Validation
Commands:
Results:
```

Coverage must be persisted in both JSON and Markdown so a zero-finding result cannot hide omitted review scope.

## 11. CLI / Skill Interface

The conceptual user interface should support:

```text
agent-review quick
agent-review milestone
agent-review deep
```

Exact integration syntax may depend on the Codex skill mechanism.

Optional arguments may later support explicit Git ranges or specification paths, but sensible repository-based defaults should be preferred.

## 12. Extensibility and Reviewer Roadmap

v0.1 should isolate reviewer-specific behavior behind a small boundary.

Conceptually:

```text
ReviewRequest
    |
Reviewer
    |-- ClaudeCodeReviewer   # v0.1
    `-- GrokBuildReviewer    # v0.2
    |
ReviewResult
```

Do not implement additional reviewers in v0.1.

The boundary exists to prevent provider-specific command construction, capability probing, authentication checks, safety controls, and output parsing from leaking throughout the core workflow.

### 12.1 v0.2 — Grok Build

After v0.1 satisfies its completion definition, v0.2 SHOULD add Grok Build as the second reviewer backend.

The Grok Build integration should:

1. invoke the local `grok` CLI in documented headless mode rather than automate the interactive TUI;
2. use machine-readable output and JSON Schema constrained output when the installed Grok Build version supports the required capability;
3. preserve the same review modes (`quick`, `milestone`, `deep`);
4. produce the same provider-neutral internal `ReviewResult` / Finding representation;
5. preserve the same rule that reviewer findings are advisory and Codex independently verifies every finding;
6. perform provider-specific capability and authentication checks before review;
7. fail closed if required safety or structured-output capabilities cannot be established;
8. preserve the original repository and unrelated user work exactly as required for Claude Code;
9. allow the caller to select Claude Code or Grok Build explicitly;
10. avoid adding consensus/voting behavior in v0.2.

### 12.2 Explicitly excluded roadmap item

Gemini CLI is not a planned reviewer backend. Do not add Gemini-specific code, documentation, configuration, tests, or abstractions unless a future specification explicitly changes this decision.

## 13. Acceptance Criteria

### AC-01 — Claude detection
Given a supported environment, AgentReview can detect and invoke Claude Code, and reports a clear error when it is unavailable.

### AC-02 — Read-only review
A normal review completes without Claude Code intentionally modifying repository files.

### AC-03 — Quick review
Quick mode reviews a scoped change without unnecessary broad repository exploration.

### AC-04 — Milestone review
Milestone mode can use specification, plan, implementation, and tests to evaluate a completed feature/phase.

### AC-05 — Deep review
Deep mode can inspect broader relevant architecture/security context while remaining focused on material issues.

### AC-06 — Structured findings
Reviewer findings contain severity, evidence/location where possible, and an explanation of impact.

### AC-07 — Independent verification
Every finding receives a Codex verdict of `VALID`, `PARTIALLY_VALID`, or `INVALID` before correction.

### AC-08 — No blind fixes
An `INVALID` finding does not cause a code change solely to satisfy Claude.

### AC-09 — Regression validation
Verified fixes are followed by relevant tests/validation.

### AC-10 — Working-tree preservation
Existing unrelated user changes survive the complete AgentReview workflow unchanged.

### AC-11 — Safe failure
Reviewer errors or timeouts do not damage or reset the repository.

### AC-12 — Secret hygiene
AgentReview does not intentionally include common secret-bearing files/content in generated review briefs by default.

## 14. v0.1 Completion Definition

v0.1 is complete when:

- AC-01 through AC-12 are demonstrably satisfied;
- automated tests cover core command construction, parsing, error paths, and safety behavior;
- a real Codex -> Claude Code -> Codex verification workflow has been tested on a representative Git repository;
- installation and usage are documented;
- limitations are documented;
- no additional reviewer backend is required for the v0.1 release.

Grok Build support is explicitly a **v0.2 feature** and must not block v0.1 release.

## 15. v0.2 Direction — Grok Build Reviewer

v0.2 extends AgentReview from one reviewer backend to two:

```text
Codex
  |
  +--> Claude Code
  |
  `--> Grok Build

selected reviewer
  |
structured findings
  |
Codex independent verification
```

The user or calling workflow selects the reviewer. v0.2 does not automatically run both reviewers and does not attempt consensus.

### Proposed v0.2 interface

Conceptually:

```text
agent-review quick --reviewer claude
agent-review milestone --reviewer grok
agent-review deep --reviewer claude
```

Exact syntax may change during v0.2 planning, but existing v0.1 Claude behavior must remain backward compatible.

### Proposed v0.2 acceptance themes

A future v0.2 implementation plan should add acceptance criteria covering:

- Grok Build executable/capability detection;
- safe headless invocation;
- structured output validation;
- authentication failure handling;
- timeout/interruption handling;
- snapshot/working-tree preservation;
- parity of `quick`, `milestone`, and `deep` semantics;
- provider-neutral artifact rendering;
- backward compatibility for Claude Code;
- absence of Gemini CLI integration.
