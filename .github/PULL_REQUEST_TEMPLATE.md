<!--
English template. For the Japanese template, open the pull request with:
https://github.com/SilentMalachite/AgentReview/compare/main...YOUR_BRANCH?expand=1&template=ja.md
-->

## Summary

<!-- What does this change do, and why? One or two sentences. -->

Related issue: <!-- #123, or "none" -->

## Changes

<!-- One bullet per focused change. -->

-

## Tests

<!-- The exact commands you ran and their results. -->

```
python3 -m unittest discover -s tests -q
```

Result:

- [ ] The complete test suite passes.
- [ ] A regression test covers each defect fixed here (name it above), or this change fixes no defect.

## Safety and compatibility

- [ ] The review stays read-only: the original repository is not modified.
- [ ] Secret-path exclusion, symlink refusal, the environment allowlist, and fail-closed behavior are unchanged, or the change is justified below and the README's "Safety model" is updated.
- [ ] The artifact schema and CLI interface are unchanged, or the compatibility impact is described below.

Notes:

## Documentation

- [ ] `README.md` and `README.ja.md` are updated together, or no user-visible behavior changed.
- [ ] `CHANGELOG.md` and `CHANGELOG.ja.md` have an entry, or this change does not warrant one.

## Final checks

- [ ] This pull request contains no unrelated changes.
- [ ] This pull request contains no secrets, credentials, or sensitive security details.
