# GitHub Community Documentation Design

Date: 2026-08-23

## Summary

AgentReview will add the standard public-facing documentation expected for an
open-source GitHub repository. English files are authoritative. Japanese
translations are stored alongside them and link back to the English originals.

The documentation must describe only current, verified behavior. It must not
claim that AgentReview has a published release, CI service, private security
reporting channel, response-time guarantee, or functionality beyond v0.1.

## Goals

- Make the project understandable and usable from its GitHub landing page.
- Establish contribution, conduct, security, support, and change-record policies.
- Provide structured issue and pull request templates in English and Japanese.
- Apply the Apache License, Version 2.0.
- Keep the English and Japanese documents discoverable from each other.
- Verify public-document contracts with standard-library-only automated tests.

## Non-goals

- Publishing or tagging version 0.1.0.
- Enabling GitHub features or changing repository settings.
- Creating a private vulnerability-reporting channel.
- Promising support response times or release schedules.
- Changing AgentReview implementation behavior.
- Adding CI, dependencies, badges for unavailable services, funding, governance,
  or speculative community processes.
- Initializing Git, configuring a remote, creating commits, or invoking Claude.

## Language and Authority

- `README.md` and the standard GitHub community-health filenames are the English
  authoritative versions.
- Japanese translations use `.ja.md` for Markdown documents and `_ja.yml` for
  Issue Forms.
- Every English Markdown document links to its Japanese translation, and every
  Japanese translation links back to the English authoritative document.
- English and Japanese files must describe the same behavior, scope, and policy.
- `LICENSE` contains the unmodified official English Apache License 2.0 text.
  `LICENSE.ja.md` is an explanatory Japanese convenience document. It explicitly
  states that it is not legally authoritative and links to `LICENSE`.

## Files and Responsibilities

### Repository documents

| English authoritative file | Japanese file | Responsibility |
| --- | --- | --- |
| `README.md` | `README.ja.md` | Project overview, installation, use, safety, artifacts, exit codes, and v0.1 limits |
| `LICENSE` | `LICENSE.ja.md` | Apache License 2.0 terms and Japanese explanatory guidance |
| `CONTRIBUTING.md` | `CONTRIBUTING.ja.md` | Development setup, contribution workflow, tests, documentation, and safety expectations |
| `CODE_OF_CONDUCT.md` | `CODE_OF_CONDUCT.ja.md` | Contributor Covenant 3.0-based community standards and enforcement |
| `SECURITY.md` | `SECURITY.ja.md` | Supported-version status and current vulnerability-reporting limitations |
| `SUPPORT.md` | `SUPPORT.ja.md` | Self-service resources and correct use of issue forms |
| `CHANGELOG.md` | `CHANGELOG.ja.md` | Unreleased project changes |

### GitHub templates

| File | Responsibility |
| --- | --- |
| `.github/ISSUE_TEMPLATE/01_bug_report.yml` | English bug report form |
| `.github/ISSUE_TEMPLATE/02_bug_report_ja.yml` | Japanese bug report form |
| `.github/ISSUE_TEMPLATE/03_feature_request.yml` | English feature request form |
| `.github/ISSUE_TEMPLATE/04_feature_request_ja.yml` | Japanese feature request form |
| `.github/ISSUE_TEMPLATE/config.yml` | Disable public blank issues and link to support/security guidance |
| `.github/PULL_REQUEST_TEMPLATE.md` | Automatically applied English pull request template |
| `.github/PULL_REQUEST_TEMPLATE/ja.md` | Japanese pull request template |

### Contract test

`tests/test_github_docs.py` verifies the documentation structure and stable
policy invariants without adding a YAML or Markdown dependency.

## Document Content

### README

The existing Japanese README becomes `README.ja.md`. `README.md` becomes a
faithful English version. Both retain the current verified operational content:

- AgentReview's purpose and advisory-review principle;
- Python 3.11 or newer and standard-library-only runtime;
- Git and a locally authenticated Claude Code CLI;
- skill installation and quick, milestone, and deep review modes;
- read-only snapshot and reviewer safety boundaries;
- review artifacts, Codex-side verification, and finalization;
- exit codes and v0.1 limitations; and
- links to contribution, security, support, conduct, changelog, and license files.

No build, CI, release, package-index, or coverage badge is added unless the
corresponding public service actually exists.

### License

`LICENSE` is copied from the Apache Software Foundation's official
`LICENSE-2.0.txt` text without substantive or formatting changes. The project
does not add a `NOTICE` file because no project attribution notices have been
identified that require preservation.

`LICENSE.ja.md` summarizes how to locate and interpret the authoritative
license. It may explain that a translation is for convenience, but it must not
invent, narrow, or expand any license term.

### Contributing

The contribution guide includes:

- Python 3.11-or-newer environment requirements;
- the repository's standard-library-only dependency constraint;
- commands for running relevant tests and the complete test suite;
- small, focused changes and regression tests for defects;
- English/Japanese synchronization for user-visible documentation;
- preservation of read-only review and secret-exclusion invariants; and
- independent verification of external-review findings before fixes.

Opening an issue before a pull request is encouraged when clarification is
needed but is not mandatory.

### Code of Conduct

The conduct policy is adapted from Contributor Covenant 3.0. It replaces all
upstream instructional placeholders. No dedicated private project channel for
conduct reports is currently configured. For conduct hosted on GitHub, the
policy directs reporters to GitHub's abuse-reporting facilities. It explicitly
prohibits posting confidential conduct reports or sensitive personal details in
a public project issue. Conduct outside GitHub cannot be reported privately to
the project until a dedicated channel is configured. The document retains
attribution and license information required by Contributor Covenant.

The Japanese file is a faithful translation of the adapted English policy. If
the translations differ, the English project policy controls.

### Security

The security policy is deliberately explicit about the current limitation:

- version 0.1.0 is not released, so there is no supported released version;
- no private vulnerability-reporting channel is currently configured;
- reporters must not publish credentials, secrets, exploit code, or sensitive
  vulnerability details in a public issue; and
- the policy will be updated when a private reporting channel is available.

The policy must not redirect security reports to ordinary public issues or imply
that GitHub private vulnerability reporting is enabled.

### Support

Support guidance directs users to:

1. read the appropriate README;
2. search existing issues;
3. use the matching English or Japanese bug/feature form for actionable work.

There is no dedicated support channel or response-time guarantee. Security
matters are redirected to `SECURITY.md`, not to a public issue form.

### Changelog

The changelog follows a simple Keep a Changelog-compatible shape with only an
`Unreleased` section and the headings `Added`, `Changed`, `Fixed`, and
`Security`. It does not contain a version 0.1.0 release heading or date.

## Issue Forms

The four Issue Forms use GitHub's supported YAML form schema. File prefixes keep
the chooser ordered English bug, Japanese bug, English feature, Japanese
feature. Forms do not assign labels, assignees, projects, or issue types because
their repository-side existence has not been verified.

Bug forms collect:

- confirmation that existing issues and relevant documentation were checked;
- a concise problem description;
- reproduction steps;
- expected and actual behavior;
- AgentReview review depth when applicable;
- operating system, Python version, AgentReview revision, and Claude CLI version;
- redacted diagnostic output; and
- confirmation that secrets and sensitive security details are excluded.

Feature forms collect:

- the problem or use case;
- the proposed outcome;
- alternatives considered;
- relationship to v0.1 scope and review depth; and
- additional context.

Blank public issues are disabled. `config.yml` links users to the authoritative
support and security documents at
`https://github.com/SilentMalachite/AgentReview`.

## Pull Request Templates

The English and Japanese templates request:

- a concise summary and related issue;
- a list of focused changes;
- executed test commands and results;
- safety and compatibility impact;
- documentation updates; and
- confirmation that unrelated changes and secrets are not included.

The automatically applied English template lives at
`.github/PULL_REQUEST_TEMPLATE.md`. The Japanese alternative lives at
`.github/PULL_REQUEST_TEMPLATE/ja.md` and is selected with GitHub's `template`
query parameter. README and contribution guidance provide the repository URL for
using the Japanese template and do not claim that GitHub automatically presents
a pull-request template chooser.

## Validation

`tests/test_github_docs.py` uses `unittest`, `pathlib`, `hashlib`, and limited
text inspection. It checks:

- every required English/Japanese file exists;
- language-switch links resolve to the paired local file;
- local Markdown links in the new public documents resolve;
- known placeholders such as `TODO`, `TBD`, and upstream contact instructions
  are absent;
- `LICENSE` matches the expected SHA-256 of the official Apache License 2.0 text;
- every Issue Form contains the required top-level keys and unique explicit
  field IDs;
- the changelog contains `Unreleased` and no released-version heading; and
- the security policy does not claim an available private reporting channel.

The test deliberately does not implement a general YAML or Markdown parser.
Implementation review must also compare each Issue Form against GitHub's schema.

Final validation runs the complete suite with the repository's supported Python
interpreter. The exact command is derived from the existing project convention
and recorded in the implementation plan.

## Failure Handling and Consistency Rules

- If the official Apache license text cannot be obtained and verified, stop
  rather than substituting recalled or modified legal text.
- If an English policy cannot be translated without ambiguity, preserve the
  English policy, stop the affected translation work, and report the ambiguity
  rather than publishing text with a changed meaning or review placeholder.
- If a GitHub template depends on an unverified repository feature, label, or
  contact channel, omit that dependency.
- If an internal link cannot resolve in the repository, validation fails.
- Documentation must fail closed on safety claims: unavailable security or
  support facilities are stated as unavailable.

## Implementation Boundaries

Only the files listed in this design, the implementation plan, and the design
document itself may be added or changed. AgentReview Python implementation files,
`SPEC.md`, `SKILL.md`, and unrelated existing documents remain unchanged unless
a concrete contradiction is discovered and separately approved.

At design time, the workspace did not contain root Git metadata. Repository
initialization and publication may be performed as a separate, explicitly
authorized operation, but the documentation implementation itself does not
initialize Git, configure remotes, create branches, or manipulate history.

## Completion Criteria

The work is complete when:

1. Every listed document and template exists in the approved bilingual layout.
2. English and Japanese content agree on behavior and policy.
3. No placeholders or unsupported public claims remain.
4. The official Apache License 2.0 English text is intact.
5. Documentation contract tests and the existing complete test suite pass.
6. Independent subagent review finds no material correctness, scope, safety, or
   maintainability defect.
7. No implementation code or unrelated files are modified.

## Authoritative References

- GitHub community health files:
  <https://docs.github.com/en/communities/setting-up-your-project-for-healthy-contributions/creating-a-default-community-health-file>
- GitHub Issue Forms:
  <https://docs.github.com/en/communities/using-templates-to-encourage-useful-issues-and-pull-requests/syntax-for-issue-forms>
- GitHub pull request templates:
  <https://docs.github.com/en/communities/using-templates-to-encourage-useful-issues-and-pull-requests/creating-a-pull-request-template-for-your-repository>
- Apache License 2.0 text:
  <https://www.apache.org/licenses/LICENSE-2.0.txt>
- Apache license application guidance:
  <https://www.apache.org/legal/apply-license>
- Contributor Covenant 3.0:
  <https://www.contributor-covenant.org/version/3/0/code_of_conduct/>
