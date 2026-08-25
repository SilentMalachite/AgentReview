# AGENTS.md — AgentReview

## Project

AgentReview is a cross-model code review skill for coding agents.

The initial release (v0.1) targets this workflow:

1. A primary agent is the implementation agent. AgentReview is agent-agnostic; Codex is the documented integration.
2. The primary agent completes an implementation or milestone.
3. AgentReview invokes Claude Code as an independent, read-only reviewer.
4. Claude Code returns structured review findings.
5. The primary agent independently verifies every finding.
6. The primary agent fixes only findings it determines are valid or partially valid.
7. The primary agent runs the relevant build and test suite after fixes.

## Core Principle

External reviewer output is advisory, never authoritative.

The primary agent MUST NOT blindly apply the reviewer's suggestions. Every finding must be independently verified against the actual code, tests, specification, architecture documentation, and relevant project decisions.

Each finding must be classified as:

- `VALID`
- `PARTIALLY_VALID`
- `INVALID`

A classification must include a short rationale.

## Release Scope

### v0.1 — Claude Code reviewer

v0.1 implements only:

- Primary Agent -> Claude Code review.
- Local Claude Code CLI invocation.
- Read-only review behavior.
- Structured review output.
- Primary-agent-side verification of review findings.
- Three review depths: quick, milestone, deep.

Do NOT add other reviewer backends, consensus systems, web services, GUIs, or unrelated orchestration to v0.1.

### v0.2 — Grok Build reviewer (implemented)

v0.2 is implemented. `agent-review quick|milestone|deep` accepts `--reviewer {claude,grok}`,
defaulting to `claude`. There is no automatic fallback between backends: an unavailable,
unauthenticated, or unsafe reviewer selection fails closed, and the primary agent or the user must explicitly
choose a different `--reviewer` and re-run.

Grok Build (`GrokBuildReviewer`) reuses the same read-only snapshot, the same provider-neutral
`ReviewerOutput` / `Finding` contract and validation, and the same primary-agent-side independent
verification requirement as Claude Code. It runs under `--sandbox read-only` and
`--permission-mode plan`, with an isolated `HOME` (and `GROK_HOME` pinned to the real Grok home
for authentication), and fails closed before invocation if the installed CLI cannot prove its
required capabilities and configuration isolation. See `SPEC.md` §15 for the full contract and
its documented residual limitations (no machine-readable Grok auth check; Grok-bundled
skills/agents cannot be gated; Grok's Cursor/Claude/Codex compatibility layers cannot be
disabled outright, only starved of input via HOME isolation and snapshot exclusions;
`--tools`/`--disallowed-tools` are not passed because their accepted value vocabulary is
undocumented).

Do NOT implement Gemini CLI support. Gemini CLI is not part of the planned AgentReview roadmap unless explicitly requested in a future specification.

### Out of scope for v0.2 (do not add)

Per the shared v0.2 implementation instructions, the following remain explicitly out of scope:
automatic provider fallback; multi-reviewer consensus, voting, or score aggregation; reviewer
race/parallel competition; auto-fix; auto-merge; a PR bot; a web UI, GUI, or IDE extension;
telemetry/analytics; a cloud AgentReview service; a Gemini CLI reviewer; automatic merging of
Grok and Claude results; provider quality ranking; a cost-optimization router; primary-agent
detection; and a session-synchronization service. These may be reconsidered later, but only by
an explicit future specification.

Design extension points cleanly so Claude Code and Grok Build share the provider-neutral review contract while retaining provider-specific safety checks and invocation logic.

## Review Modes

### quick

Use for routine changes.

Review primarily:

- current git diff;
- obvious correctness problems;
- regressions;
- missing or incorrect tests;
- high-confidence security issues.

Avoid broad repository exploration.

### milestone

Use after a meaningful feature or implementation phase.

Review:

- relevant specification;
- implementation plan when available;
- git diff;
- directly related implementation;
- relevant tests;
- architecture constraints.

Focus on correctness, specification compliance, architecture violations, edge cases, and test gaps.

### deep

Use for release candidates or explicitly requested high-assurance reviews.

Review may inspect broader repository context including:

- specification;
- implementation plan;
- architecture documentation;
- ADRs or equivalent decisions;
- implementation;
- tests;
- security-sensitive paths.

Deep review must still remain focused on material defects rather than style preferences.

## Safety

Claude Code must act as a reviewer, not an implementation agent.

AgentReview MUST:

- prefer read-only Claude Code execution;
- prohibit reviewer-initiated source modifications;
- avoid dangerous permission-bypass modes by default;
- never silently enable unrestricted execution;
- avoid intentionally exposing secrets, credentials, `.env` contents, private keys, tokens, or unrelated sensitive files;
- inspect repository state before review;
- preserve existing user changes;
- never reset, discard, overwrite, or revert unrelated work.

If safe read-only execution cannot be established, stop with a clear error rather than weakening the safety model silently.

"Clear" is bounded by secret hygiene: a reviewer exception's own message is never printed,
because it may quote a configuration key, a flag name, or probe output. Instead, name which step
refused through the content-free `reason=` slug, so that a CLI too old to prove the safety
contract stays distinguishable from a snapshot carrying configuration that survived isolation.
Content-free means content-free — a slug is drawn from a fixed vocabulary AgentReview writes
itself and re-validates before printing, and never carries file contents, paths, entry counts,
or reviewer output. See `SPEC.md` §9.

## Git Rules

Before invoking the reviewer:

- inspect `git status`;
- determine the intended review range;
- do not assume every uncommitted file belongs to the current task;
- do not modify unrelated files;
- do not create commits unless explicitly requested;
- do not reset or clean the working tree.

AgentReview should support reviewing an appropriate diff/range without requiring the repository to be clean.

## Reviewer Prompt Requirements

The Claude Code review request must explicitly state:

- act only as an independent reviewer;
- do not edit files;
- inspect evidence before making a finding;
- prioritize correctness, security, specification compliance, architecture, regressions, edge cases, and test gaps;
- ignore cosmetic style and personal preference unless they create a concrete defect;
- provide file/path and location evidence when possible;
- provide severity;
- explain why the issue matters;
- avoid proposing large unrelated redesigns.

## Finding Severity

Use:

- `CRITICAL` — likely severe data loss, security compromise, destructive behavior, or fundamental correctness failure.
- `HIGH` — substantial functional defect, specification violation, serious regression, or important security problem.
- `MEDIUM` — real defect with limited scope or an important missing edge case/test.
- `LOW` — minor but concrete correctness/maintainability issue. Do not use LOW for subjective style preferences.

## Verification

After the reviewer returns findings, the primary agent must verify them individually.

For each finding:

1. Locate the referenced code.
2. Inspect relevant specification/plan/ADR when applicable.
3. Inspect or run relevant tests when useful.
4. Decide `VALID`, `PARTIALLY_VALID`, or `INVALID`.
5. Record the reasoning.
6. For valid findings, determine the smallest correct fix.
7. For partially valid findings, fix only the verified portion.
8. For invalid findings, do not modify code merely to satisfy the reviewer.

## Fixing

When fixes are requested or are part of the calling workflow:

- make minimal, targeted changes;
- add regression tests for verified defects when practical;
- preserve architectural constraints;
- run relevant tests after each meaningful correction;
- run the project's required final validation before declaring completion.

Do not allow review feedback to expand scope without explicit justification.

## Documentation and Output

Review artifacts should be machine-readable enough for a coding agent and readable by humans.

A review result should include:

- review mode;
- reviewed range/context;
- reviewer;
- findings;
- severity;
- evidence;
- reviewer rationale;
- primary-agent verdict;
- primary-agent verification rationale;
- action taken;
- validation result.

Prefer deterministic Markdown or structured text for v0.1. Avoid unnecessary dependencies.

## Engineering Principles

- Keep the implementation small.
- Prefer standard library functionality where practical.
- Fail explicitly.
- Make subprocess behavior observable.
- Keep reviewer invocation separated from finding verification.
- Keep provider-specific reviewer logic behind narrow boundaries. v0.1 contains `ClaudeCodeReviewer`; v0.2 should add a separate `GrokBuildReviewer` without weakening the shared review/verification contract.
- Test parsing, error handling, command construction, and verification workflow.
- Do not overengineer v0.1.

## Definition of Done

A feature is complete only when:

1. It satisfies `SPEC.md`.
2. Relevant automated tests pass.
3. Safety invariants remain intact.
4. Documentation reflects user-visible behavior.
5. No unrelated changes are introduced.


## Reviewer Roadmap

The intended reviewer order is:

1. **Claude Code** — v0.1, first stable reviewer.
2. **Grok Build** — v0.2, second independent reviewer.
3. Additional providers — only by a future explicit specification.

AgentReview must not become a generic multi-agent framework. A new reviewer is justified only when it can preserve the same safety, structured-output, evidence, verification, and working-tree protection guarantees.

For Grok Build, prefer its documented headless CLI mode rather than driving the interactive TUI. Treat CLI capabilities as version-sensitive: verify required flags/capabilities at runtime and fail closed when the installed version cannot prove the required safety or structured-output behavior.
