# Changelog

**English** | [日本語](CHANGELOG.ja.md)

This file records the notable changes to AgentReview.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versioning
follows [Semantic Versioning](https://semver.org/).

## [0.4.0] - 2026-08-26

### Added

- `--format {json,md}` on `quick`, `milestone`, `deep`, `verify`, and `finalize`. Markdown was
  already produced as an artifact next to every JSON review; what is new is that the same
  rendering can now be selected for standard output instead of the one-line JSON summary. With
  `--format md`, standard output is the artifact `.md` verbatim followed by an `## Artifact`
  section carrying the JSON and Markdown paths, so a reviewer's findings can be read in the
  terminal without opening a file. The default remains `json`, unchanged byte for byte, because
  the skill pipeline reads `json_path` from it (SKILL.md step 6); `--format` selects the success
  output only, and leaves artifacts and every pre-existing failure — message, `reason=` slug, and
  exit code — untouched
- Exit code `9`, reported when `--format md` cannot be encoded by stdout's encoding. Unlike the
  JSON summary, which is ASCII by construction, the Markdown rendering carries reviewer prose and
  repository paths verbatim, so an ASCII stdout (`LC_ALL=C`, `PYTHONIOENCODING=ascii`) cannot
  write it. Standard output is left empty rather than partially written, and stderr names the
  artifact through the existing `recovery_json` channel. The distinction matters most for
  `verify` and `finalize`: the new generation is durably committed before standard output is
  written, so this is a printing failure over completed work, not a failed run — repeating the
  command would fail as already verified or already complete

## [0.3.0] - 2026-08-26

### Added

- A content-free `reason=` slug on reviewer failures, so a fail-closed refusal says which step
  refused. This separates the two cases that previously both printed only
  `reviewer safety capabilities are unavailable`: a reviewer CLI whose `--help` is missing a
  required flag (`reason=missing-capabilities`), and a snapshot carrying configuration that
  survived isolation (`reason=project-scope-config-hooks` and friends, one slug per leaking
  field, joined by `+`). The vocabulary is fixed and written by AgentReview itself, and the CLI
  re-validates every slug before printing, so the channel cannot carry file contents, paths,
  entry counts, or reviewer output
- The observed `stopReason` on a rejected Grok envelope, surfaced as `stdout_subtype=` when it
  is already a bare lowercase identifier. A response rejected for stopping early is now
  distinguishable from a truncated or non-JSON one, and carries whatever stop reason the CLI
  reported. AgentReview does not know Grok Build's `stopReason` vocabulary — only `"end_turn"`
  has been measured — so the value is passed through, not interpreted: it is a lead for the
  operator, not a diagnosis, and turn exhaustion is one possible cause among several. No new
  `stopReason` value is accepted (SPEC.md Sec 15.3 item 5)
- Tests that exercise `GrokBuildReviewer.review()` against a snapshot locked read-only by the
  real `Snapshot.lock_read_only()`, matching what `workflow.py` actually hands the reviewer.
  Every earlier Grok test passed a writable scratch directory, so a change making either
  subprocess depend on writing into its working directory would have broken every real Grok
  review while the suite stayed green
- Tests that audit the staged `--prompt-file` from inside the reviewer process — mode, ownership,
  link count, content, and the child's own argument vector — rather than inferring the `0600`
  contract from the parent's argv

### Changed

- A backend whose preflight cannot verify token validity now reports
  `reviewer authentication probe failed` rather than `reviewer authentication failed`. Grok
  Build's `grok models` probe exits `0` whether or not the user is authenticated, so a failure
  there is a failure of the probe — a non-zero exit, an empty listing, a network fault — and not
  evidence of a bad credential. Claude Code, which has a machine-readable check, keeps its
  stronger wording
- `ReviewerOutputError` failures now print their content-free diagnostic fields, which exit
  code `5` previously discarded entirely

### Fixed

- `_isolated_home_guarded` no longer honours a request from the isolated HOME's context manager
  to suppress a body exception. `tempfile.TemporaryDirectory` never makes that request, but
  honouring it was the one path on which a failed `review()` could return `None` to the workflow
  instead of raising — a fail-open outcome in a fail-closed module

## [0.2.0] - 2026-08-25

### Added

- Apache License 2.0 (`LICENSE`), with `LICENSE.ja.md` as a non-authoritative Japanese guide to
  the official English text
- The public community documents `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, and
  `SUPPORT.md`, each with a Japanese translation. The code of conduct is adapted from Contributor
  Covenant 3.0, and the security policy states plainly that no private vulnerability-reporting
  channel is configured yet
- GitHub issue forms for bug reports and feature requests in English and Japanese, a
  `config.yml` that disables blank issues and links to the support and security documents, and
  English and Japanese pull request templates
- `tests/test_github_docs.py`, a standard-library-only contract test for the documentation:
  required files exist, the language-switch links pair up, local Markdown links resolve, no
  authoring placeholder survives, `LICENSE` matches the SHA-256 of the official Apache 2.0 text,
  and every issue-form field has a unique explicit id
- `--reviewer {claude,grok}` for `quick` / `milestone` / `deep`. Defaults to `claude`, so an
  invocation that never mentions `--reviewer` keeps using Claude Code exactly as before
- A Grok Build reviewer backend (`GrokBuildReviewer`) with fail-closed capability and
  configuration-isolation preflight: an isolated `HOME` (with `GROK_HOME` pinned to the real
  Grok home so authentication keeps working), required flags proven present in `--help`, and
  Grok's own configuration report proven empty for hooks, plugins, marketplaces, MCP servers,
  LSP servers, project instructions, and permission sources before every review

### Changed

- English is now the authoritative language for the public documentation. `README.md` and
  `CHANGELOG.md` are English, and the previous Japanese files moved to `README.ja.md` and
  `CHANGELOG.ja.md`. Every document links to its counterpart, and each Japanese file states that
  the English version controls
- Finding validation is now provider-neutral (`validate_findings`) and shared by both the Claude
  Code and Grok Build reviewer backends
- Reviewer snapshots additionally exclude `.grok/` and `.cursor/` execution configuration,
  alongside the existing `.claude/`, `.codex/`, and `.agents/` exclusions
- There is no automatic fallback between reviewer backends: an unavailable, unauthenticated, or
  unsafe `--reviewer` selection fails closed with an explicit error instead of silently
  switching providers

## [0.1.0] - 2026-08-24

### Added

- The initial implementation of AgentReview v0.1: the Codex → Claude Code → Codex verification
  review workflow, the `agent-review` CLI (`quick` / `milestone` / `deep` / `verify` /
  `finalize`), and the `snapshot` / `git_context` / `reviewer` / `artifact` / `workflow`
  modules, together with SPEC, README, and SKILL (`e0a0e87`)
- `CoverageReport` for the review scope. It concentrates the exclusion decisions in a single
  source and feeds them to three places: the review brief, the fail-closed check, and the
  artifact JSON (`ca3dd2d`)
- Artifact schema v2, which records coverage permanently in the artifact (`ca3dd2d`)
- Fingerprinting of changes to gitignored files as an independent component, reported to the CLI
  as a non-fatal diagnostic instead of interrupting the review (`ca3dd2d`)
- `CHANGELOG.md` (`261aadc`)
- A regression test for directory markers contributing to the fingerprint digest. It verifies
  that a marker appearing or disappearing raises `ignored_changed`, and that a marker is
  distinguished from an empty file of the same name. Because `fingerprint_worktree` also hashes
  `git status --untracked-files=all`, the presence of a marker is detected on the status side in
  the untracked path. Using the ignored path, which `git status` does not report, isolates the
  marker record alone (`6200e98`)

### Changed

- A run whose review scope is entirely lost to the exclusion rules now stops before the reviewer
  is launched (`ca3dd2d`)
- `discover_claude_code()` moved ahead of fingerprinting and snapshotting, avoiding a wasted
  snapshot and a false detection when the reviewer is absent (`ca3dd2d`)
- Blob reads for rename taint are memoized within a call. The object-storage probe and index
  listing are limited to the working-tree scope, reducing unnecessary Git invocations (`ca3dd2d`)
- `_raw_blob_oid` hoisted to module scope, and the dead code `_raw_rename_endpoints` removed
  (`ca3dd2d`)
- The README now reflects the POSIX-only requirement and the actual environment allowlist
  (`ca3dd2d`)
- `.serena/` removed from version control. It is tool-local metadata for the Serena MCP and is
  not the kind of thing shared through the repository (`63456ae`)
- The README gained "What it does", "What you get", and "What it does not do". The opening
  sentence alone did not convey the problem solved, the flow of the process, or the artifacts
  produced (`0fd7232`)
- The README's "Installing as a skill" was replaced with "Installation", adding the procedures
  for obtaining it (`git clone`), placing it by symlink or copy, verifying it, updating it, and
  removing it (`490bff5`)
- `WorktreeFingerprint`'s `untracked_file_count` / `ignored_file_count` renamed to
  `untracked_record_count` / `ignored_record_count`. These count the records of
  `git ls-files --others` rather than files, and a nested Git repository counts as a single
  directory marker regardless of how many files it contains. The docstring now states that both
  fields have no consumer other than `__repr__`, are for diagnostics only, and are not used for
  safety decisions (`6200e98`)

### Fixed

- snapshot: when an ignored target was a nested Git repository, `git ls-files --others
  --ignored` returned a directory marker with a trailing `/`, and the fingerprint failed with
  `SnapshotError` (unsafe path). Directory markers are now permitted for the ignored fingerprint
  only, hashed as a dedicated kind without descending into them. The untracked side continues to
  reject directory markers and stays fail-closed (`a4e6e07`)
- git_context: untracked paths are now intent-added with a `:(top,literal)` pathspec, fixing a
  review that aborted because of a single file name beginning with `:` (`ca3dd2d`)
- artifact: coverage path validation split out into `_repository_path`, fixing a failure to write
  the artifact after the review completed for POSIX-legal file names such as `a\b.txt`
  (`ca3dd2d`)
- artifact: schema v1 artifacts are migrated on load, fixing partially verified artifacts being
  permanently unable to `verify` or `finalize` (`ca3dd2d`)
- snapshot: a watchdog was added to `cat-file --batch` blob reads, preventing an unbounded wait
  on an unresponsive Git (`ca3dd2d`)
- snapshot: only paths that were actually removed are reported as dropped, so files still present
  in the snapshot and in `review.diff` are no longer misreported as excluded (`ca3dd2d`)
- reviewer: lowercase proxy variables, the TLS CA, and Bedrock / Vertex variables were added to
  the environment allowlist, fixing opaque authentication errors in those configurations
  (`ca3dd2d`)
- README: the files required to install the skill were listed as `SKILL.md`, `scripts/`, and
  `references/`, omitting the implementation itself, `agent_review/`. Because
  `scripts/agent-review` puts `parents[1]` on `sys.path` and imports `agent_review.cli`, an
  installation following the documentation failed to start with `ModuleNotFoundError` (`490bff5`)
- snapshot: a single untracked (not gitignored) nested Git repository caused
  `fingerprint_worktree` to fail with `SnapshotError`, making that repository impossible to
  review at all. `a4e6e07` had fixed only the ignored side, and the same root cause remained in
  the untracked path. Vendored clones, scratch clones, and unregistered submodules are affected.
  The handling of directory markers is now unified across both paths, an internal flag that could
  be forgotten at a call site was removed, and the docstring states the semantics that a marker
  records only the existence of a directory and not its contents (`3d8530d`)

[0.4.0]: https://github.com/SilentMalachite/AgentReview/releases/tag/v0.4.0
[0.3.0]: https://github.com/SilentMalachite/AgentReview/releases/tag/v0.3.0
[0.2.0]: https://github.com/SilentMalachite/AgentReview/releases/tag/v0.2.0
[0.1.0]: https://github.com/SilentMalachite/AgentReview/releases/tag/v0.1.0
