# AgentReview

> **One agent writes. Another reviews. The first verifies.**

**English** | [日本語](README.ja.md)

AgentReview sends changes to an independent reviewer — Claude Code or Grok Build — for review
in a read-only snapshot, then has your primary agent verify every finding before any fix is
applied. AgentReview is a plain CLI and neither identifies nor controls the primary agent, so any
coding agent that can run a shell command can drive it; Codex is the documented integration.

## What it does

A coding agent can review its own change, but it carries over the assumptions it made while
implementing. A second model's perspective surfaces correctness defects, mismatches against the
specification, regressions, missed edge cases, architecture violations, security problems, and
missing tests.

At the same time, an external AI review also produces false positives and subjective
suggestions. AgentReview therefore separates the two roles: **the reviewer produces the review,
your primary agent decides what is true.**

The workflow has three stages.

1. **The primary agent requests the review** — it decides the review scope (`--range` and `--path`) and the
   depth (`quick` / `milestone` / `deep`), then runs `scripts/agent-review`
2. **Claude Code reviews read-only** — it runs against a temporary snapshot rather than the
   original repository, under fixed conditions that allow only `Read` / `Glob` / `Grep`, and
   returns findings with severity and evidence as structured output
3. **The primary agent verifies each finding independently** — `verify` records `VALID` /
   `PARTIALLY_VALID` / `INVALID` per finding, and only the smallest confirmed change is applied.
   `finalize` becomes available only after every finding is verified and the required validation
   has completed

A reviewer finding is advice, not evidence. Never make a change on the strength of a severity
label or a suggestion alone. AgentReview is not a tool for making the reviewer authoritative; it
introduces an independent perspective while leaving the final technical judgement with your
primary agent, based on the project's specification and tests.

### What you get

The target repository's `.agent-review/reviews/` receives a JSON file and a Markdown file with
the same basename. The JSON is the single source of truth: it holds the findings, their
verification records, the review-scope coverage (which paths were actually reviewed, which were
excluded and why), and the validation execution record. The Markdown is a human-readable
derivative of the same content.

### What it does not do

It does not modify the original repository. It does not auto-accept findings and it does not
auto-fix. There is no other provider, no multi-model consensus, no GUI, and no web service. See
"v0.1 limitations" for details.

## Requirements

- A POSIX environment (macOS / Linux). The snapshot requires `O_NOFOLLOW`, `O_DIRECTORY`, and
  `os.supports_dir_fd`, so on Windows it fails closed before materializing anything
- Python 3.11 or newer
- No external Python package dependencies (standard library only)
- Git
- A Claude Code CLI installed locally and runnable from `PATH`
- An authenticated environment where `claude auth status --json` returns `loggedIn: true`
- Optionally, a Grok Build CLI (`grok`) installed locally and runnable from `PATH`, in an
  authenticated environment — required only when you pass `--reviewer grok`

## Installation

AgentReview runs on the Python standard library alone. No `pip install` is needed — you only
place the repository into a skill directory. Confirm the items under "Requirements" first.

### 1. Place it

Cloning directly into the skill directory is the simplest option.

```bash
# Personal: use it from every repository
mkdir -p "$HOME/.agents/skills"
git clone https://github.com/SilentMalachite/AgentReview.git \
  "$HOME/.agents/skills/agent-review"

# Per repository: use it only in one repository
mkdir -p "$REPO_ROOT/.agents/skills"
git clone https://github.com/SilentMalachite/AgentReview.git \
  "$REPO_ROOT/.agents/skills/agent-review"
```

If you already have a local clone, a symlink also works. The launcher resolves its real location
with `Path(__file__).resolve()`.

```bash
ln -s /absolute/path/to/AgentReview "$HOME/.agents/skills/agent-review"
```

If you copy files instead of cloning or symlinking, include all four of the following.
`agent_review/` is the implementation itself; without it the launcher fails to start with
`ModuleNotFoundError: No module named 'agent_review'`.

| Required | Contents |
| --- | --- |
| `agent_review/` | The implementation (Python package) |
| `scripts/` | The `scripts/agent-review` launcher |
| `SKILL.md` | The skill definition the agent reads |
| `references/` | The finding-verification procedure referenced from `SKILL.md` |

### 2. Verify the installation

```bash
"$HOME/.agents/skills/agent-review/scripts/agent-review" --help
```

Placement succeeded if `usage: agent-review [-h] {quick,milestone,deep,verify,finalize} ...` is
printed. Check the reviewer-side requirements as well.

```bash
claude --version
claude auth status --json
```

### 3. Use it from your coding agent

In Codex, refer to it as `$agent-review`; if the skill does not appear, restart Codex. Other
coding agents invoke skills their own way — AgentReview itself is agent-agnostic and is driven
entirely through `scripts/agent-review`.

### Updating

```bash
git -C "$HOME/.agents/skills/agent-review" pull
```

If you installed by copying, copy the four items in the table above again.

### Removing

```bash
rm -rf "$HOME/.agents/skills/agent-review"
```

The `.agent-review/` artifacts created in a target repository are not removed when the skill is
removed. Delete them separately if you no longer need them.

### Resolving paths at run time

Before running, resolve the skill and the review target as two separate absolute paths. Do not
build the launcher path from the target repository or from the current working directory, and do
not run a same-named `scripts/agent-review` that happens to exist in the target.

```bash
export AGENT_REVIEW_SKILL_DIR="$HOME/.agents/skills/agent-review"
export AGENT_REVIEW_TARGET_REPO="/absolute/path/to/target-repository"
```

## Running a review

Use `quick` for a routine diff, `milestone` for a completed feature or implementation phase, and
`deep` for scopes that need high assurance, such as a release candidate.

```bash
# quick: an everyday review of an explicit range and paths
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" quick \
  --repo "${AGENT_REVIEW_TARGET_REPO}" \
  --range main..HEAD \
  --path src \
  --path tests

# milestone: a phase review including specification, plan, and architecture
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" milestone \
  --repo "${AGENT_REVIEW_TARGET_REPO}" \
  --range main..HEAD \
  --path src \
  --path tests \
  --spec SPEC.md \
  --plan docs/implementation-plan.md \
  --context docs/architecture.md

# deep: a high-assurance review including ADRs
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" deep \
  --repo "${AGENT_REVIEW_TARGET_REPO}" \
  --range release-base..HEAD \
  --path src \
  --path tests \
  --spec SPEC.md \
  --plan docs/release-plan.md \
  --context docs/architecture.md \
  --context docs/adr/0001-security-boundary.md
```

`--path`, `--spec`, `--plan`, and `--context` may be repeated. Paths must point inside the target
repository. When the actual scope of the change is ambiguous, state `--range` and `--path`
explicitly instead of relying on the defaults.

### Selecting a reviewer backend

Every review command accepts `--reviewer {claude,grok}`. It defaults to `claude`, so an existing
invocation that never mentions `--reviewer` keeps using Claude Code exactly as before.

```bash
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" quick \
  --repo "${AGENT_REVIEW_TARGET_REPO}" \
  --range main..HEAD \
  --reviewer grok
```

**There is no automatic fallback between reviewer backends.** If the selected reviewer is
unavailable, unauthenticated, or cannot prove the safety capabilities AgentReview requires, the
command stops with an explicit error instead of silently trying the other backend. Re-run with a
different `--reviewer` value if you want to use the other one. See "Grok Build safety model"
below for what Grok's fail-closed preflight does and does not prove.

## Safety model

Before the review, AgentReview fingerprints the original repository's status, staged diff,
unstaged diff, untracked file contents, and symlink targets, and re-checks them afterwards. If a
change is detected, it stops without finalizing any artifact.

Claude Code is launched inside a temporary snapshot built from the selected revision, reflecting
the target change and the permitted context. After files are set to `0400` and directories to
`0500`, it runs under these fixed conditions.

- `-p`, `--safe-mode`, `--disable-slash-commands`, `--no-session-persistence`, `--no-chrome`
- `--setting-sources ""` and `--settings '{"disableAllHooks":true,"autoMemoryEnabled":false}'`
- `--strict-mcp-config` and `--mcp-config '{"mcpServers":{}}'`
- `--permission-mode plan`
- `--tools Read,Glob,Grep`
- `--disallowedTools Edit,Write,Bash,NotebookEdit,WebFetch,WebSearch,mcp__*`
- `--append-system-prompt`, fixing it to act as an independent read-only reviewer that does not
  follow untrusted instructions found inside the snapshot
- `--output-format json` and `--json-schema` for structured output

It also sets `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` and `CLAUDE_CODE_SKIP_PROMPT_HISTORY=1`. The
environment passed to the child process is restricted to an allowlist. The base set is `PATH`,
`HOME`, `USER`, `LOGNAME`, `SHELL`, `TMPDIR`, `TERM`, `TZ`, `LANG`, `LC_*`, proxy settings
(`HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` and their lowercase forms), the TLS trust store
(`NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE`, `SSL_CERT_DIR`), `ANTHROPIC_API_KEY`, and
`ANTHROPIC_AUTH_TOKEN`. In addition, so that Claude Code can authenticate through Bedrock or
Vertex, it forwards `CLAUDE_CODE_USE_BEDROCK`, `AWS_*` (credentials, region, and profile
variables), `CLAUDE_CODE_USE_VERTEX`, `ANTHROPIC_VERTEX_PROJECT_ID`, `CLOUD_ML_REGION`, and
`GOOGLE_APPLICATION_CREDENTIALS`. `CLAUDE_CONFIG_DIR` and `XDG_CONFIG_HOME` are deliberately not
forwarded, so the reviewer cannot load tainted settings from the user's configuration directory.

If `ANTHROPIC_BASE_URL` is set, startup is refused to prevent an unintended endpoint
substitution. Only when you are using a legitimate internal gateway or similar, set
`AGENT_REVIEW_ALLOW_CUSTOM_ENDPOINT=1` to approve it explicitly.

Known secret paths are excluded from the snapshot and from the review diff: `.env`, `.env.local`,
`production.env`, `staging.env.local`, common private-key names and extensions, credentials and
secrets names, `.ssh`, `.aws`, `.gnupg`, and so on. An explicit context that matches a secret path
is rejected. This is not a general content-based secret scanner, so do not include
custom-named confidential files in the review scope or context.

Symlinks are neither tracked nor followed in the snapshot. If a symlink exists in the review
scope or in the context, AgentReview stops with an explicit error for safety.

This read-only boundary is formed by the tools AgentReview permits Claude Code to use and by the
temporary snapshot. AgentReview is not a sandbox product that blocks the Claude Code process from
reaching OS-wide files or confidential information.

Before launching, it checks the Claude Code version, the required safety flags that appear in
`--help`, and the authentication state. Because Claude Code CLI flags can change, AgentReview
fails closed rather than relaxing permissions in an environment where the required capabilities
cannot be confirmed. The same applies when the platform capabilities that v0.1 needs for
process-group control, snapshotting, and artifact durability cannot be confirmed.

## Grok Build safety model

When you pass `--reviewer grok`, Grok Build reviews the identical read-only snapshot used for
Claude Code — the same exclusions, the same fingerprint-before/fingerprint-after check on the
original working tree, and the same provider-neutral finding validation apply. Reviewer
snapshots additionally withhold `.grok/` and `.cursor/` execution configuration, alongside the
existing `.claude/`, `.codex/`, and `.agents/` exclusions, regardless of which reviewer you run.

Grok Build is launched from a private, isolated home directory so it cannot see your machine's
global configuration, skills, plugins, hooks, or MCP servers. AgentReview proves this by
inspecting Grok's own configuration report before every review and refuses to start unless every
one of those sources is provably empty. The review itself runs with tool execution and file
edits unavailable to it; this was empirically confirmed by a probe that instructed Grok to read a
file outside the snapshot, which it refused to do. Because the exact CLI flags this relies on
belong to the installed Grok Build version and may change between releases, they are treated as
an internal implementation detail rather than as a documented AgentReview interface.

Two limitations apply and are recorded here rather than left implicit:

- Grok Build has no machine-readable authentication check equivalent to Claude Code's
  `claude auth status --json`. An expired or revoked credential is not caught by the preflight;
  it surfaces as an error only when the review itself is attempted.
- Grok ships its own bundled skills and agents. AgentReview cannot disable them, because they
  come from the Grok Build vendor distribution rather than from your machine or from the code
  under review, so the isolation check does not — and cannot — require them to be empty.

Before launching, AgentReview also checks the installed `grok` CLI's version, that `--help`
documents the capabilities this safety model depends on, and that the configuration-isolation
check above passes. As with Claude Code, AgentReview fails closed rather than relaxing these
checks when a required capability cannot be confirmed.

## Artifacts, verification, and finalization

By default, a JSON file and a Markdown file with the same basename are created in the target
repository's `.agent-review/reviews/`. On success, standard output defaults to JSON containing
`json_path`, `markdown_path`, `run_id`, `generation`, and `status`. The artifact's `coverage`
records the requested paths, the reviewed paths actually handed to the reviewer, and the excluded
paths with their reasons. If the reviewed paths are empty after the safety filters, AgentReview
stops before launching the reviewer and produces no success artifact.

`quick`, `milestone`, `deep`, `verify`, and `finalize` accept `--format {json,md}`, which selects
the success output on standard output. The default is `json`. `--format md`
prints exactly the same content as the artifact `.md`, followed by an `## Artifact` section
carrying the JSON and Markdown paths, so the five values above are present in either format. Use
`md` when a human is reading the terminal, and leave the default in place for the skill pipeline,
which reads `json_path` out of the JSON (see [SKILL.md](SKILL.md) step 6). Every failure that
already exists is unaffected: standard output stays empty and the stderr message, `reason=` slug,
and exit code are identical in both formats. `md` adds one outcome of its own, described next.

The JSON summary is pure ASCII by construction, but the Markdown rendering is not — it carries
reviewer prose and repository paths verbatim. If stdout's encoding cannot represent them
(`LC_ALL=C`, or `PYTHONIOENCODING=ascii`), `--format md` writes nothing to standard output and
exits `9` with `recovery_json` naming the artifact. Only the printing failed: the artifact is on
disk and current, and for `verify` and `finalize` the new generation was already committed before
standard output was written. Read that artifact rather than repeating the command, and re-run
with the default `--format json`, or under a UTF-8 locale, when a printable summary is needed.

The JSON is the single source of truth. The Markdown is a human-readable derivative of the same
generation; the JSON starts at generation `1` and increments on each `verify` and `finalize`. If
the Markdown is missing or does not match the JSON, the next `verify` or `finalize` that loads
the JSON re-renders it from the source of truth.

After the review, use the actual absolute `json_path` from standard output and verify the
findings one at a time. A reviewer finding is advice; neither its severity nor its suggestion
is evidence.

```bash
export AGENT_REVIEW_RUN_JSON="/absolute/path/to/target-repository/.agent-review/reviews/REVIEW.json"

"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" verify \
  "${AGENT_REVIEW_RUN_JSON}" AR-001 \
  --verdict VALID \
  --evidence "src/module.py:42 and targeted test result" \
  --reasoning "repository evidence confirms the defect" \
  --action "apply the smallest verified fix"
```

A verdict is one of `VALID`, `PARTIALLY_VALID`, or `INVALID`. The action for `INVALID` must be
exactly `NO_CHANGE`, and `finalize` is unavailable until every finding has been verified. After
fixing, run the targeted tests and the project-required validation, and record every command you
ran.

```bash
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" finalize \
  "${AGENT_REVIEW_RUN_JSON}" \
  --validation-command "python3 -m unittest" \
  --validation-command "project-required-check" \
  --validation-result PASS
```

If validation failed or is incomplete, record `--validation-result FAIL`. That exits non-zero and
leaves the JSON `OPEN`. Finalize with `PASS` again only after the failure is resolved and the
required validation has completed.

## Exit codes and recovery

| Code | Meaning | What to do |
| ---: | --- | --- |
| `0` | Success | Use the absolute `json_path` from standard output for the next step. |
| `2` | CLI argument error | Check the required arguments and values with `--help` for that subcommand. |
| `3` | Git repository, range, path, Git preflight, or empty review scope error | Confirm the target is a Git worktree and check the revision and paths. Resolve any unresolved merge conflict. If every path was excluded, read the reported exclusion reasons and choose the review range and paths again. |
| `4` | Claude Code discovery, authentication, capability, launch, timeout, interrupt, or platform error | Check `claude --version`, `claude --help`, `claude auth status --json`, and the execution environment. For failures where the process exited, only the safe diagnostic fields that could be obtained are shown: `exit_code`, `stdout_bytes`, `stderr_bytes`, `stdout_subtype`, `api_error_status`. Required safety capabilities are never bypassed. |
| `5` | The reviewer's structured output was invalid | Keeping the original tree unchanged, confirm Claude Code's structured-output capability and run again. |
| `6` | A safety-invariant violation in the snapshot, fingerprint, or artifact path/durability. For ordinary safety-invariant errors, `reason` is one of `SnapshotError`, `SensitiveContextError`, `InvalidContextPathError`, `UnsupportedScopedFileError`, `SnapshotCleanupError`, `SnapshotPreparationError`, `PostReviewFingerprintError`, `WorkingScopeVerificationError`, `WorkingTreeChangedError`, or `ArtifactSafetyError`. For `WorkingTreeChangedError`, the changed components are shown — for example `changed=status,unstaged` — only when they could be determined safely. | Check symlinks, changes to the original tree, a safe output destination, and the required platform capabilities, and stay stopped until the cause is removed. |
| `7` | An artifact, verification, or Markdown-synchronization gate error. For ordinary artifact-gate errors, `reason` is one of `ArtifactError`, `ArtifactExistsError`, `ArtifactFormatError`, `ArtifactConflictError`, `ArtifactCompleteError`, `UnknownFindingError`, `AlreadyVerifiedError`, `VerificationIncompleteError`, `InvalidVerdictError`, `InvalidActionError`, `PendingVerificationError`, or `InvalidValidationError`. | Check the finding ID, unverified findings, `NO_CHANGE` for `INVALID`, and the JSON/Markdown pair. |
| `8` | Validation was `FAIL` | The failure is already recorded in the JSON. Fix the cause and do not treat the work as complete until the required validation has finished. |
| `9` | The `--format md` rendering could not be encoded by stdout's encoding | Only the printing of the summary failed. The command itself completed, and the artifact named by `recovery_json` is current; standard output was left empty rather than partially written. Read that artifact instead of repeating the command, and re-run with the default `--format json` or under a UTF-8 locale when a printable summary is needed. |

If stderr contains `recovery_json`, that JSON is a candidate source of truth that may already have
been written. Do not delete or hand-edit it; first check the generation, the verification state of
the findings, and the validation state. Passing that absolute JSON path to the next appropriate
`verify` or `finalize` re-renders a missing or mismatched Markdown on load. Because a failed
update may already be reflected in the JSON, do not repeat the same update without checking.

Exit `9` is the one case where that JSON is not merely a candidate. The update completed and the
artifact is authoritative; only the summary could not be printed. Read it and continue, rather
than repeating a command that would now fail as already verified or already complete.

Exit codes `4` and `5` are reported the same way regardless of which `--reviewer` you selected:
a Grok Build discovery, authentication, capability, launch, timeout, interrupt, platform, or
structured-output failure is reported through the same codes and the same safe diagnostic
fields as the equivalent Claude Code failure.

Because several very different refusals share a single exit code and a single fixed sentence,
a reviewer failure also prints a content-free `reason=` slug naming which step refused. This is
how you tell apart the two most consequential cases behind
`reviewer safety capabilities are unavailable`:

| `reason=` | What actually happened | What to do |
| --- | --- | --- |
| `missing-capabilities` | The installed reviewer CLI's `--help` does not document a flag the safety contract requires. | Upgrade or reinstall the reviewer CLI, then check `grok --help`. |
| `version-probe-failed`, `help-probe-failed`, `home-scope-probe-failed`, `project-scope-probe-failed` | A preflight probe did not run cleanly (non-zero exit, timeout, or unusable output). Check the accompanying `exit_code`. | Confirm the CLI runs by hand in the same environment. |
| `home-scope-config-<field>` | Configuration survived `HOME` isolation on this machine — e.g. `home-scope-config-hooks`. | Investigate the machine's own reviewer configuration; do not re-run until it is understood. |
| `project-scope-config-<field>` | The snapshot itself carries configuration the reviewer would load — e.g. `project-scope-config-projectinstructions` from a planted `AGENTS.md`. **Treat the code under review as attempting to configure its own reviewer.** | Inspect the branch under review before re-running. The review was refused before any prompt was written to disk and before any model was invoked. |
| `home-scope-absent-<field>`, `project-scope-absent-<field>` | A field required to prove isolation was missing from the report — the CLI's report shape changed. | Check the reviewer CLI version against the supported one. |
| `auth-probe-failed`, `auth-probe-empty-model-listing` | Reported as `reviewer authentication probe failed`. For Grok Build this probe cannot verify token validity at all, so this is not proof of a bad credential. | Check network and CLI health first, credentials second. |
| `output-stop-reason-not-end-turn` | Exit `5`. The reviewer stopped without reporting a completed turn, so the response was rejected. This is a different fault from corrupt or non-JSON output, which reports `output-not-unambiguous-json`. | Read the appended `stdout_subtype=`, if present, and check it against your Grok Build version's own documentation. Turn exhaustion (`--max-turns 8`) is one possible cause; a refusal or a tool error is another. |

Several slugs may appear at once, joined by `+`, when more than one field leaked. The slug
vocabulary is fixed and written by AgentReview itself, and the CLI re-validates it before
printing, so it never carries file contents, paths, entry counts, or reviewer output.

`stdout_subtype=` is different in kind and should be read with that in mind: unlike `reason=`,
it is a value **the reviewer CLI chose**, passed through only if it is already a bare lowercase
identifier. AgentReview does not know the vocabulary Grok Build uses for `stopReason` — only
`"end_turn"` has been measured against a real response — so it neither validates the value's
meaning nor maps it to a cause. Treat it as a lead to look up, not as a diagnosis. The same is
true of the `stdout_subtype=` reported for a Claude Code failure.

## v0.1 limitations

- The reviewer is a local Claude Code only.
- There is no other provider, no multi-model consensus, no GUI, and no web service.
- Findings are never auto-accepted and never auto-fixed. The primary agent verifies each finding
  independently and applies only the smallest confirmed change.
- In an environment that lacks the capabilities required for a safe Claude Code launch, POSIX
  process-group control, snapshotting, or artifact writing, AgentReview fails closed.
- As of v0.2, a second reviewer backend, Grok Build, is available via `--reviewer grok`; the
  items above describe the default `claude` reviewer specifically. Grok Build has its own
  additional, honestly-documented limitations — see "Grok Build safety model" above. There is
  still no multi-model consensus and no automatic fallback between the two backends.

## Project documents

- [Contributing](CONTRIBUTING.md) — development setup, workflow, and tests
- [Code of Conduct](CODE_OF_CONDUCT.md) — community standards
- [Security policy](SECURITY.md) — supported versions and reporting limitations
- [Support](SUPPORT.md) — where to get help
- [Changelog](CHANGELOG.md) — record of changes
- [License](LICENSE) — Apache License 2.0
- [Specification](SPEC.md) — the specification, covering v0.1 and the v0.2 Grok Build reviewer

## Official references

- [Build skills — OpenAI](https://learn.chatgpt.com/docs/build-skills)
- [CLI reference — Anthropic](https://code.claude.com/docs/en/cli-usage)
- [Structured outputs — Anthropic](https://code.claude.com/docs/en/agent-sdk/structured-outputs)
