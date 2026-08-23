# Support

**English** | [日本語](SUPPORT.ja.md)

AgentReview is maintained on a best-effort basis. There is no dedicated support channel and no
response-time guarantee.

## Before opening an issue

1. **Read the documentation.**
   - [README](README.md) — installation, running a review, the safety model, artifacts, exit
     codes, and v0.1 limitations.
   - [SPEC.md](SPEC.md) — the v0.1 specification, if you need the intended behavior in detail.
   - [CHANGELOG](CHANGELOG.md) — whether the behavior you are seeing has already changed.
2. **Check the exit code.** The README's "Exit codes and recovery" table maps each exit code and
   `reason` value to the thing to check. Most installation and scope problems resolve there.
3. **Search existing issues**, including closed ones:
   <https://github.com/SilentMalachite/AgentReview/issues?q=is%3Aissue>

## Opening an issue

Use the form that matches what you need, in the language you prefer.

| Need | Form |
| --- | --- |
| Something is broken | Bug report (English) / バグ報告 (日本語) |
| Something should exist | Feature request (English) / 機能リクエスト (日本語) |

Start here: <https://github.com/SilentMalachite/AgentReview/issues/new/choose>

Blank issues are disabled, so please use one of the forms. A bug report is most useful when it
includes your operating system, Python version, the AgentReview revision, the Claude Code CLI
version, the exact command you ran, and the redacted output.

**Redact before you post.** Issues in this repository are public. Remove absolute paths that
identify you, repository contents, tokens, and any other confidential information from the output
you paste.

## Security issues

Do not report a security vulnerability through an issue form. Read [SECURITY.md](SECURITY.md)
first — it explains the current reporting limitations and what must not be published.

## Conduct

Interactions in this repository are covered by the [Code of Conduct](CODE_OF_CONDUCT.md).

## Contributing a fix

If you intend to send a change rather than report one, see [CONTRIBUTING.md](CONTRIBUTING.md).
