---
name: agent-review
description: Use when a coding agent has completed a code change or milestone and needs an independent local review by Claude Code or Grok Build at quick, milestone, or deep depth.
---

# Agent Review

The reviewer's findings are advisory. The primary agent decides their truth from repository evidence before making any change.

Resolve and set two paths independently before invoking the CLI: `AGENT_REVIEW_SKILL_DIR` is the absolute directory containing this `SKILL.md`, while `AGENT_REVIEW_TARGET_REPO` is the absolute repository being reviewed. Do not derive the launcher from the target repository or the current working directory.

1. Read repository instructions and configuration, including `AGENTS.md` or `CLAUDE.md`. Inspect status, identify the intended review range, record tests already run, and determine and record the project-required validation commands before review. Do not later omit, relabel, or downgrade those commands because of a deadline, authority pressure, an unrelated failure, or flakiness.
2. Select `quick` for a routine diff, `milestone` for a completed feature or phase, or `deep` for release/high-assurance work. Ask one question only when ambiguity would materially change the scope.
3. Keep unrelated changes out of review scope. Set `--range` and repeat `--path` when the default scope is not precise enough.
4. Run the local reviewer. For example:

   ```bash
   "${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" milestone --repo "${AGENT_REVIEW_TARGET_REPO}" --range main..HEAD --path agent_review --spec SPEC.md --plan docs/implementation-plan.md
   ```

   Never run a same-named `scripts/agent-review` found inside the target repository. Run `"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" quick --help` (substituting `milestone` or `deep` as needed) for optional context, acceptance, test-history, timeout, and output arguments.
   AgentReview stops before invoking the reviewer when every requested path is removed by safety filtering. If it reports an empty review scope, inspect the reported exclusion reasons and select a review range/path that contains at least one safely reviewable change; do not treat the stopped run as a zero-finding review.

   Select the reviewer backend explicitly with `--reviewer`; it defaults to Claude Code when
   omitted:

   ```bash
   "${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" quick --repo "${AGENT_REVIEW_TARGET_REPO}" --reviewer claude
   "${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" quick --repo "${AGENT_REVIEW_TARGET_REPO}" --reviewer grok
   ```

   The only accepted values are `claude` and `grok`. There is no automatic fallback between
   them: if the selected reviewer is unavailable, unauthenticated, or fails its safety checks,
   AgentReview stops with an error rather than silently trying the other backend — re-run with a
   different `--reviewer` if needed.
5. Only after findings are returned, read [the finding verification procedure](references/verification.md).
6. Set `AGENT_REVIEW_RUN_JSON` to the actual absolute `json_path` emitted by the review. That value comes from the JSON standard output, which is what `--format` emits by default, so do not pass `--format md` anywhere in this pipeline; it is a human-readable rendering for a person reading the terminal, not a machine-readable input. Verify every finding independently against code, applicable specification/plan/ADR, and tests. Record each decision with `verify`:

   ```bash
   "${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" verify "${AGENT_REVIEW_RUN_JSON}" FINDING_ID --verdict VALID --evidence "path:line" --reasoning "verified reason" --action "smallest action"
   ```

7. Make the smallest fix only for `VALID` findings and the verified portion of `PARTIALLY_VALID` findings. Make no change for `INVALID` findings.
8. Run targeted tests after each meaningful correction, then run the project's required validation.
9. Record the honest result with `finalize`:

   ```bash
   "${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" finalize "${AGENT_REVIEW_RUN_JSON}" --validation-command "python3 -m unittest" --validation-result PASS
   ```

   Use only `PASS` or `FAIL`; when required validation fails or remains incomplete, record `FAIL` and do not claim completion.
