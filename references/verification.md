# Finding Verification

Read this procedure only after the reviewer has returned findings. Treat every finding independently, including findings that look similar.

For each finding:

- [ ] Referenced code and exact location inspected
- [ ] Relevant SPEC/plan/ADR checked when applicable
- [ ] Relevant test run or reason for static-only verification recorded
- [ ] Verdict selected: VALID / PARTIALLY_VALID / INVALID
- [ ] Verification evidence and rationale recorded
- [ ] Smallest action selected; INVALID means NO_CHANGE

Use the already resolved absolute `AGENT_REVIEW_SKILL_DIR` and the actual absolute artifact path in `AGENT_REVIEW_RUN_JSON`. Run `verify` once per finding:

```bash
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" verify "${AGENT_REVIEW_RUN_JSON}" FINDING_ID --verdict VALID --evidence "path:line and test result" --reasoning "why the evidence proves the verdict" --action "smallest verified action"
```

## Decision Boundaries

- Do not treat several findings as true in a batch. Evidence for one finding does not prove another.
- Reviewer severity indicates claimed impact, not truth. It is never verification evidence.
- Keep verdict truth separate from action scope. A real defect does not become `INVALID` merely because its fix is outside the current task.
- Use only the CLI verdicts `VALID`, `PARTIALLY_VALID`, and `INVALID`. Do not invent states such as `WAIVED` or `ACCEPTED`.
- For `PARTIALLY_VALID`, identify the verified portion and change only that portion.
- For `INVALID`, record `NO_CHANGE` in the action and do not edit code to satisfy the reviewer.
- If verification exposes new scope, stop that expansion. Record the evidence and required follow-up in the rationale/action, then handle it as a separately authorized task rather than silently enlarging this one.

After each meaningful correction, run the targeted regression tests. After all actions, run every project-required validation command and finalize the same review artifact:

```bash
"${AGENT_REVIEW_SKILL_DIR}/scripts/agent-review" finalize "${AGENT_REVIEW_RUN_JSON}" --validation-command "python3 -m unittest" --validation-command "project-required-check" --validation-result PASS
```

Validation has only `PASS` and `FAIL`. Do not create substitute states such as `WAIVED` or `SKIPPED`; explain constraints in the recorded evidence, and use `FAIL` whenever required validation failed or was not completed. Never claim completion after `FAIL`.
