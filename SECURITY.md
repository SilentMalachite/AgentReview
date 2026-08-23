# Security Policy

**English** | [日本語](SECURITY.ja.md)

## Supported versions

| Version | Supported |
| --- | --- |
| 0.1.0 | Yes — the current release |
| `main` | Yes — the development branch |
| Anything earlier | No |

There is no long-term support branch. Fixes are made on `main` and included in the next release.

## Reporting a vulnerability

**This project does not currently operate a private vulnerability-reporting channel.** GitHub's
private vulnerability reporting is not enabled for this repository, and no security contact
address is published. This section will be updated when a private channel is available.

Until then, please observe the following.

- **Do not publish credentials, secrets, exploit code, or detailed exploitation steps in a public
  issue.** A public issue in this repository is visible to everyone, and there is currently no way
  to make it private after the fact.
- If you have found something you believe is exploitable, you may open a public issue that states
  only the affected component and the class of problem, without reproduction details, and note
  that you are withholding details until a private channel exists.
- If you cannot describe the problem safely without details, please wait for a private channel
  rather than publishing them.

Do not use the ordinary bug report form for a security issue. The bug forms ask for diagnostic
output and reproduction steps, which is exactly what should not be published for a vulnerability.

## Scope

AgentReview runs a local Claude Code CLI against a temporary read-only snapshot of a repository.
The following are in scope for a security report.

- An escape from the read-only review boundary: the reviewer modifying the original repository, or
  the snapshot materializing content outside its own directory.
- A failure of the secret-path exclusion that places a known secret path into the snapshot, the
  review diff, or the artifact.
- A failure of the environment allowlist that forwards a variable outside the documented set to
  the reviewer process, or that permits an unapproved `ANTHROPIC_BASE_URL` endpoint substitution.
- A path that follows a symlink instead of failing closed.
- An artifact write that escapes the target repository's `.agent-review/` directory.

The following are known limitations rather than vulnerabilities, and are documented in the
[README](README.md).

- AgentReview is not an OS-level sandbox. It restricts the tools it grants Claude Code and the
  content it places in the snapshot; it does not prevent the Claude Code process from reaching
  files elsewhere on the operating system.
- Secret exclusion is a known-path filter, not a content-based secret scanner. A confidential file
  with a custom name is not detected.
- Windows is not supported. AgentReview fails closed there before materializing a snapshot.

## Code of Conduct

Security reports are also covered by the [Code of Conduct](CODE_OF_CONDUCT.md).
