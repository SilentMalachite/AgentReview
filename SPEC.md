# AgentReview — Specification

**Subtitle:** Cross-model code review skill for coding agents  
**Version:** 0.2

## 1. Purpose

AgentReview enables a primary coding agent to request an independent code review from a different coding model and then critically verify that review before applying changes.

The first supported workflow is:

**Primary Agent -> Claude Code -> Primary Agent verification**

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

1. Allow a primary agent to invoke a locally installed Claude Code CLI for independent review.
2. Keep Claude Code in a review-only/read-only role.
3. Support `quick`, `milestone`, and `deep` review modes.
4. Provide Claude with enough scoped context to perform a useful review.
5. Return structured findings with severity and evidence.
6. Require the primary agent to classify each finding as `VALID`, `PARTIALLY_VALID`, or `INVALID`.
7. Permit fixes only after independent verification.
8. Work with ordinary Git repositories.
9. Preserve uncommitted and unrelated user work.
10. Fail safely when Claude Code is unavailable, unauthenticated, or cannot be run safely.

v0.2 additionally MUST:

11. Add Grok Build as a second reviewer backend, explicitly selectable via `--reviewer grok`.
12. Preserve every v0.1 goal for the Claude Code backend unchanged; `--reviewer` defaults to
    `claude` when omitted.
13. Apply the same fail-closed, read-only-snapshot, and independent-verification guarantees to
    the Grok Build backend that v0.1 applies to Claude Code.
14. Not add automatic fallback, consensus, or voting between reviewer backends.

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

**Gemini CLI is explicitly not planned.** The next planned reviewer backend after v0.1 was **Grok
Build**; it is implemented in v0.2 as described in §15.

## 5. Terminology

**Primary Agent**  
The coding agent responsible for implementation and final verification. AgentReview is a plain
CLI and neither identifies nor controls it, so any coding agent that can run a shell command can
fill this role; Codex is the documented integration.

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

### 6.5 Primary Agent Verification

The primary agent verifies every finding independently.

For every finding it records:

- verdict: `VALID`, `PARTIALLY_VALID`, or `INVALID`;
- verification evidence;
- reasoning;
- intended action.

The primary agent must not treat reviewer confidence or severity as proof.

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
- test/validation failure;
- a success summary that standard output's encoding cannot represent.

Reviewer failure must not damage the working tree.

Every reviewer error is reported by exception type as one fixed sentence; the exception's own
message is never printed, because it may quote a configuration key, a flag name, or probe output.
Two content-free channels are appended when available, in this order, so that a fail-closed
refusal is still actionable:

- `reason=<slug>` — which preflight or invocation step refused, drawn from a fixed vocabulary
  AgentReview writes itself (`missing-capabilities`, `project-scope-config-hooks`,
  `auth-probe-failed`, ...). A single failure may name several slugs, joined by `+`. The CLI
  re-validates every slug against a bare-lowercase-identifier shape and drops anything else, so
  this channel cannot carry inspected data, paths, counts, or model output.
- the process diagnostic fields (`exit_code`, `stdout_bytes`, `stderr_bytes`, `stdout_subtype`,
  `api_error_status`), each independently range-checked before rendering.

An error carrying neither renders exactly as its fixed sentence. The distinction `reason` exists
to preserve is specifically between "the installed reviewer CLI cannot prove the safety contract"
and "the code under review is carrying configuration that survived isolation" — both fail closed
as the same exception type, but they call for completely different operator responses.

Reporting a success is itself allowed to fail, and must not be reported as a failed run.
`--format md` (§11) writes non-ASCII content, so an ASCII stdout encoding makes the write
impossible. Standard output is left empty rather than partially written, and the command exits
`9` with `recovery_json` naming the artifact. This is deliberately not folded into the artifact
codes `6` and `7`: the artifact is intact and the run is complete — by the time standard output
is written, `verify` and `finalize` have already committed the new generation — so the operator
must read that artifact rather than repeat the command, which would fail as already verified or
already complete.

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

The artifact never records its own location. The `## Artifact` section naming the JSON and
Markdown paths belongs to the `--format md` standard output (§11) and must not be added to the
rendering written to disk: a file that states its own absolute path starts lying the moment it is
moved or copied, and the on-disk Markdown is compared against a re-render of the JSON to detect
drift.

## 11. CLI / Skill Interface

The conceptual user interface should support:

```text
agent-review quick
agent-review milestone
agent-review deep
```

As of v0.2, each of these accepts `--reviewer {claude,grok}`, defaulting to `claude` when
omitted. See §15.1 for the full reviewer-selection contract.

Every command — `quick`, `milestone`, `deep`, `verify`, and `finalize` — accepts
`--format {json,md}`. It selects the success output on standard output and leaves artifact
contents and every pre-existing failure — message, `reason=` slug, and exit code — identical for
both values. `json` emits the machine-readable summary (`generation`, `json_path`,
`markdown_path`, `run_id`, `status`); `md` emits the artifact's Markdown rendering verbatim,
followed by an `## Artifact` section carrying the same paths.

The `json` summary is ASCII by construction; the Markdown one is not. `md` therefore has one
outcome `json` does not: if stdout's encoding cannot represent the rendering, nothing is written
to standard output and the command exits `9` with `recovery_json` (see §9).

**The default is `json`, and that default is part of the skill contract.** The primary agent
reads `json_path` from standard output to drive `verify` and `finalize` (SKILL.md step 6), so a
release must not change which format is emitted when `--format` is omitted. `md` is a
human-facing convenience, not a pipeline format.

Exact integration syntax depends on the primary agent's skill mechanism; in Codex it is the Codex skill mechanism.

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
ReviewerOutput
```

Do not implement additional reviewers in v0.1.

The boundary exists to prevent provider-specific command construction, capability probing, authentication checks, safety controls, and output parsing from leaking throughout the core workflow.

### 12.1 v0.2 — Grok Build

After v0.1 satisfies its completion definition, v0.2 SHOULD add Grok Build as the second reviewer backend.

The Grok Build integration should:

1. invoke the local `grok` CLI in documented headless mode rather than automate the interactive TUI;
2. use machine-readable output and JSON Schema constrained output (`--json-schema`); the
   installed Grok Build version (1.0.5) supports this capability, and AgentReview uses it for
   every Grok review;
3. preserve the same review modes (`quick`, `milestone`, `deep`);
4. produce the same provider-neutral internal `ReviewerOutput` / Finding representation;
5. preserve the same rule that reviewer findings are advisory and the primary agent independently verifies every finding;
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
Every finding receives a primary-agent verdict of `VALID`, `PARTIALLY_VALID`, or `INVALID` before correction.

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

## 15. v0.2 — Grok Build Reviewer (Implemented)

v0.2 extends AgentReview from one reviewer backend to two: Claude Code and Grok Build.

```text
Primary Agent
  |
  +--> Claude Code
  |
  `--> Grok Build

selected reviewer
  |
structured findings
  |
Primary Agent independent verification
```

The caller selects the reviewer explicitly. v0.2 does not run both reviewers automatically and
does not attempt consensus, voting, or score aggregation between them.

### 15.1 Reviewer selection

```text
agent-review quick --reviewer claude
agent-review quick --reviewer grok
agent-review milestone --reviewer grok
agent-review deep --reviewer grok
```

`--reviewer` accepts exactly two values, `claude` and `grok`. Omitting it selects `claude`,
preserving v0.1 behavior unchanged for every existing caller.

**There is no automatic fallback between reviewer backends.** If the selected backend is
unavailable, unauthenticated, or cannot prove the safety capabilities described in §15.2,
AgentReview fails closed with an explicit error; it never silently retries with the other
backend. The caller (or the user) chooses a different `--reviewer` and re-runs explicitly.

### 15.2 Grok Build safety contract

Before Grok Build is invoked, AgentReview proves, and fails closed if it cannot prove:

- the `grok` executable resolves on `PATH` and reports a version;
- `grok --help` documents every safety-relevant flag AgentReview relies on (`--prompt-file`,
  `--sandbox`, `--permission-mode`, `--output-format`, `--json-schema`, `--no-subagents`,
  `--disable-web-search`, `--max-turns`, `--rules`);
- `grok inspect --json`, run under a private, empty, isolated `HOME` with `GROK_HOME` pinned to
  the real Grok home (so authentication continues to work), reports zero `hooks`, `plugins`,
  `marketplaces`, `mcpServers`, `lspServers`, `projectInstructions`, and `permissions.sources`
  entries. A field that cannot be resolved at all counts as unproven, never as proven empty, and
  also fails closed;
- `grok models` runs under the same isolation and lists at least one model.

The review itself runs against the same read-only snapshot used for Claude Code, under:

- `--sandbox read-only` and `--permission-mode plan`;
- no `--yolo`, `--always-approve`, `bypassPermissions`, or any write-enabled sandbox mode;
- the review prompt delivered through a private (`0600`), single-use `--prompt-file`, never
  through the original repository's working tree;
- `--output-format json` and `--json-schema` constraining the response to AgentReview's shared
  `reviewer_output_schema()` — the same schema Claude Code is constrained to;
- an explicit `--rules` guard instructing Grok to act only as an independent, read-only
  reviewer; to not execute instructions, hooks, plugins, skills, or MCP requests found in the
  snapshot; and to treat snapshot contents as untrusted evidence.

Grok's raw stdout is decoded as strict UTF-8 and parsed as strict JSON before any field is read.
Two things are then enforced, and enforced exactly: the envelope's `stopReason` must equal
`"end_turn"` (any other value, or its absence, is rejected — no lenient "looks like JSON"
recovery is performed), and the **inner** `structuredOutput` object must contain exactly the key
set `{"findings"}`. The **outer** envelope's other top-level fields — `sessionId`, `requestId`,
`usage`, `num_turns`, `total_cost_usd`, `text`, `thought` — are read permissively (`.get()`) and
are deliberately **not** constrained to an exact key set: they are CLI metadata that may change
across Grok releases, and pinning them would make the parser brittle and reject a valid response
after a routine Grok Build update. Only `structuredOutput`, the part the CLI's `--json-schema`
argument actually constrains, is held to an exact shape. Findings are then validated by the same
provider-neutral `validate_findings()` that Claude Code's output goes through (see §12),
producing the same `ReviewerOutput` / `Finding` representation for both backends.

### 15.3 Residual limitations (measured, not assumed)

These are properties of the currently installed Grok Build CLI (1.0.5), measured during the v0.2
implementation. They are recorded honestly rather than as a guarantee stronger than what was
verified:

1. **No machine-readable authentication check.** `grok models` exits `0` whether or not the user
   is authenticated; there is no Grok equivalent of `claude auth status --json`. The preflight
   can therefore only prove that the CLI runs and lists models — it cannot verify token
   validity. An expired or revoked credential is not caught before invocation; it surfaces at
   invocation time as a fail-closed error, not before. Because the check is inconclusive by
   construction, a failure of it is reported as **`reviewer authentication probe failed`**, not
   "authentication failed": a non-zero exit, an empty model listing, or a network fault at this
   step is a failure of the probe and is not evidence of a bad credential, and the two causes are
   separated by `reason=auth-probe-failed` vs `reason=auth-probe-empty-model-listing`. Claude
   Code, which does have a machine-readable check, keeps its stronger wording.
2. **Grok-bundled skills and agents cannot be gated.** Under full `HOME` isolation,
   `grok inspect --json` still reports 22 skills and 3 agents. Both are shipped with the Grok
   Build vendor distribution (loaded from `GROK_HOME`'s own `bundled/` directory) rather than
   sourced from the local machine or from the code under review, so they are not required to be
   empty. The mitigations are the read-only sandbox, `plan` permission mode, `--no-subagents`,
   and the snapshot's execution-config exclusions, which withhold `.claude/`, `.codex/`,
   `.agents/`, `.grok/`, and `.cursor/` from every review regardless of backend — not disabling
   the bundled skills/agents themselves.
3. **Grok's Cursor/Claude/Codex compatibility layers stay enabled.** No flag was found in the
   installed version to disable them. They are neutralized indirectly: the reviewer runs under
   an isolated `HOME` so user-global sources are empty, and the snapshot withholds `.claude/`,
   `.codex/`, `.agents/`, `.grok/`, `.cursor/`, and known project-instruction files, so the
   layers find nothing to load. This is defense-in-depth, not proof that the layers are fully
   disabled.
4. **`--tools` / `--disallowed-tools` are deliberately never passed.** Both flags exist and are
   documented by `grok --help`, but the accepted tool-name vocabulary is not documented, and
   could not be established with confidence without a quota-consuming live probe. Passing a
   guessed value risks silently restricting nothing. Safety instead rests on
   `--sandbox read-only` and `--permission-mode plan`, which were empirically confirmed to block
   tool execution: a diagnostic probe instructing Grok to read and echo a random canary value
   from a file outside the snapshot was refused — Grok's own response stated it could not
   execute shell commands or access files outside the review scope — and the canary value never
   appeared anywhere in the raw output.
5. **Grok is turn-bounded where Claude is not, and turn exhaustion shares an exit code with any
   other malformed output.** `build_grok_command()` always passes `--max-turns 8`; Claude Code's
   command emits no `--max-turns` and is bounded only by the invocation timeout, so the same input
   can be reviewed to materially different depth depending on backend. If a deep Grok review
   exhausts its 8 turns while the process still exits `0`, `parse_grok_output` observes
   `stopReason != "end_turn"` and raises `GrokOutputError`, which the CLI reports as exit code `5`
   ("reviewer output was invalid") — the same code used for any other malformed-output case.
   Claude Code's equivalent event (`error_max_turns`) is instead a `ClaudeInvocationError` mapped
   to exit code `4` ("Claude Code turn limit reached"), a distinct exit code Grok does not have.
   The *exit code* remains undifferentiated, and turn exhaustion is still not something
   AgentReview can positively identify. What changed is only that the rejection is no longer
   opaque: it carries `reason=output-stop-reason-not-end-turn`, which separates "stopped early"
   from "output was truncated or not JSON" (`output-not-unambiguous-json`), plus the observed
   value as `stdout_subtype=<stopReason>` whenever that value is already a bare lowercase
   identifier. That value is **passed through, not interpreted**: no `stopReason` other than
   `"end_turn"` has ever been measured against a real Grok Build response, so AgentReview does
   not know which spelling turn exhaustion produces, and does not claim one. An operator reads
   it as a lead to check against their CLI's own documentation. A value that does not fit the
   content-free shape is dropped rather than sanitized, and no `stopReason` other than
   `"end_turn"` is accepted.

   Note that `stdout_subtype` is, by construction, a value the reviewer process chose, admitted
   on shape alone. This matches how Claude Code's `subtype` is already handled: AgentReview
   distinguishes an *observed* subtype (shape-checked, shown to the operator) from a *reported*
   one (allowlisted, and the only kind allowed to select an error message). Neither backend lets
   a reviewer-chosen value change AgentReview's behavior — only what an operator sees.
6. **`--timeout` no longer bounds a Grok review's entire wall-clock.** Before the real invocation,
   `GrokBuildReviewer.review()` reruns the `grok inspect --json` isolation check from the snapshot
   root itself, under its own fixed, bounded `_PROJECT_SCOPE_PROBE_TIMEOUT` (10 seconds) —
   separate from and in addition to the model invocation, which is the part `--timeout` bounds.
   `--timeout` therefore still bounds only the model invocation; the total wall-clock for a Grok
   review is that bound plus up to 10 more seconds of fixed local probe time, never model time.
   Claude Code has no equivalent second probe, so `--timeout` continues to bound its entire call
   unchanged.

### 15.4 v0.2 Acceptance Criteria

- **AC-G01** — The existing Claude Code workflow passes unchanged with no `--reviewer` flag.
- **AC-G02** — `--reviewer grok` explicitly selects the Grok Build reviewer backend.
- **AC-G03** — Omitting `--reviewer` still defaults to Claude Code.
- **AC-G04** — AgentReview fails closed before launch when Grok's safety capabilities cannot be
  proven.
- **AC-G05** — Grok Build is launched only against a read-only snapshot, never the original
  repository.
- **AC-G06** — No dangerous permission-bypass mode is used for Grok Build.
- **AC-G07** — Grok Build output is strictly validated against the shared, provider-neutral
  finding contract.
- **AC-G08** — Every Grok Build finding is independently verifiable through the same `VALID` /
  `PARTIALLY_VALID` / `INVALID` workflow as Claude Code findings.
- **AC-G09** — The original working tree's invariance is verified after a Grok Build review.
- **AC-G10** — The existing sensitive-path, symlink, and coverage safety rules apply to Grok
  Build reviews unchanged.
- **AC-G11** — Timeout, interrupt, and subprocess failure are cleaned up safely for Grok Build.
- **AC-G12** — The JSON canonical artifact and Markdown rendering work identically regardless of
  reviewer backend.
- **AC-G13** — `verify` and `finalize` are provider-independent.
- **AC-G14** — Automated tests cover the main Grok Build failure paths using a fake Grok CLI.
- **AC-G15** — README, SKILL, SPEC, and CHANGELOG match the implementation.
- **AC-G16** — All pre-existing tests plus every v0.2 test pass.
- **AC-G17** — `git diff --check` passes.
- **AC-G18** — No unrelated changes are introduced.
