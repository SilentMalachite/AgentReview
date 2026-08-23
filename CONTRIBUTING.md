# Contributing

**English** | [日本語](CONTRIBUTING.ja.md)

Thank you for considering a contribution. This document describes what the project expects from a
change so that it can be reviewed and merged without surprises.

By participating you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).

## Environment

- A POSIX environment (macOS or Linux). The snapshot implementation requires `O_NOFOLLOW`,
  `O_DIRECTORY`, and `os.supports_dir_fd`; Windows is not supported.
- Python 3.11 or newer.
- Git.
- A locally installed, authenticated Claude Code CLI is needed only to exercise a real review.
  The automated tests do not require one.

No virtual environment or installation step is required to run the tests.

```bash
git clone https://github.com/SilentMalachite/AgentReview.git
cd AgentReview
python3 --version   # must be 3.11 or newer
```

## The standard-library-only constraint

**AgentReview depends on no external Python package.** `pyproject.toml` declares
`dependencies = []`, and that is a design constraint rather than an accident: the skill is
installed by copying a directory into place, with no `pip install` step, so a third-party import
would break installation for every user.

Do not add a runtime dependency, and do not add a test dependency either — the test suite is
`unittest` from the standard library. If you believe a dependency is genuinely unavoidable, open
an issue describing the problem before writing the code.

## Running the tests

Run the complete suite before sending a change:

```bash
python3 -m unittest discover -s tests -q
```

While iterating, run the relevant module or test:

```bash
python3 -m unittest tests.test_snapshot -q
python3 -m unittest tests.test_snapshot.SnapshotTests.test_specific_case -q
```

A change is not ready while any test fails. If a test is failing for a reason unrelated to your
change, say so explicitly in the pull request rather than silently ignoring it.

## Making a change

- **Keep changes small and focused.** One problem per pull request. Unrelated cleanups belong in
  their own commit or their own pull request.
- **Add a regression test for every defect you fix.** The test must fail before the fix and pass
  after it. State in the pull request which test covers the defect.
- **Do not weaken the safety invariants.** In particular:
  - the review is read-only — the original repository is never modified, and the reviewer runs
    against a temporary snapshot;
  - known secret paths stay excluded from the snapshot, the review diff, and the artifact;
  - symlinks are neither followed nor materialized;
  - the reviewer's environment stays restricted to the documented allowlist; and
  - when a required capability cannot be confirmed, the code fails closed rather than relaxing a
    permission.
  A change that relaxes any of these needs an explicit rationale in the pull request, and the
  README's "Safety model" section must be updated in the same change.
- **Keep the documentation in step.** User-visible behavior changes must update `README.md` and
  `README.ja.md`, and add an entry to `CHANGELOG.md` and `CHANGELOG.ja.md`. English is the
  authoritative version; the Japanese file is a translation of it. Both must describe the same
  behavior — do not update one and leave the other behind.

## Verifying review findings independently

This project is reviewed by AgentReview itself, so findings from an automated or external review
appear in issues and pull requests regularly.

**A finding is advice, not evidence.** Before changing code in response to one, verify it against
the actual repository: the code, the tests, `SPEC.md`, and the architecture documentation.
Neither a severity label nor a confident description is a reason to make a change. If the finding
turns out to be wrong, say so and close it — that is a valid outcome. If it is partially right,
fix only the part you confirmed.

## Opening an issue first

Opening an issue before a pull request is encouraged when you want to clarify scope or approach,
but it is not mandatory. A small, obviously correct fix can go straight to a pull request.

## Commit messages

Follow the existing convention in the history:

```
<type>: <short description in the imperative>

<optional body explaining why>
```

`type` is one of `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `perf`, or `ci`.

## Pull requests

The English pull request template is applied automatically. To use the Japanese template, add the
`template` query parameter when opening the pull request:

```
https://github.com/SilentMalachite/AgentReview/compare/main...YOUR_BRANCH?expand=1&template=ja.md
```

In the pull request, state the tests you ran and their results, the safety and compatibility
impact, and the documentation you updated. Confirm that you have included no unrelated changes
and no secrets.

## License

By contributing, you agree that your contribution is licensed under the
[Apache License 2.0](LICENSE), the same license as the project.
