import argparse
from collections.abc import Sequence
import json
import math
import os
from pathlib import Path
import re
import sys

from .artifact import (
    AlreadyVerifiedError,
    ArtifactCompleteError,
    ArtifactConflictError,
    ArtifactDurabilityError,
    ArtifactError,
    ArtifactExistsError,
    ArtifactFormatError,
    ArtifactPaths,
    ArtifactRenderError,
    ArtifactSafetyError,
    ArtifactState,
    ArtifactStore,
    InvalidActionError,
    InvalidValidationError,
    InvalidVerdictError,
    PendingVerificationError,
    UnknownFindingError,
    ValidationFailedError,
    VerificationIncompleteError,
    render_cli_markdown,
)
from .git_context import (
    GitCommandError,
    GitContextError,
    InvalidReviewPath,
    InvalidReviewRange,
    NotGitRepository,
    ReviewRangeUnavailable,
    UnresolvedMergeConflictError,
)
from .models import ReviewMode, ReviewerBackend, Verdict
from .reviewer import (
    ClaudeAuthenticationError,
    ClaudeCapabilityError,
    ClaudeCustomEndpointError,
    ClaudeExecutableNotFound,
    ClaudeInvocationError,
    ProcessDiagnostic,
    ReviewerAuthenticationError,
    ReviewerCapabilityError,
    ReviewerError,
    ReviewerExecutableNotFound,
    ReviewerInterruptedError,
    ReviewerInvocationError,
    ReviewerOutputError,
    UnsupportedReviewerPlatform,
)
from .snapshot import (
    InvalidContextPathError,
    SensitiveContextError,
    SnapshotError,
    UnsupportedScopedFileError,
)
from .workflow import (
    DEFAULT_REVIEW_TIMEOUT,
    EmptyReviewScopeError,
    PostReviewFingerprintError,
    ReviewRequest,
    SnapshotCleanupError,
    SnapshotPreparationError,
    WorkingScopeVerificationError,
    WorkingTreeChangedError,
    run_review,
)


def _positive_timeout(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "timeout must be a positive finite number"
        ) from error
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError(
            "timeout must be a positive finite number"
        )
    return parsed


class _MarkdownStdoutEncodingError(Exception):
    """Markdown standard output exceeded what stdout's encoding can represent.

    Raised only by the Markdown branch of ``_print_success``. It carries the
    artifact's JSON path because the run itself already succeeded: by the time
    stdout is written, ``verify`` and ``finalize`` have durably committed the
    new generation, so the caller needs the artifact, not a retry.
    """

    def __init__(self, json_path: Path) -> None:
        super().__init__("Markdown standard output could not be encoded")
        self.json_path = json_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-review")
    subparsers = parser.add_subparsers(dest="command", required=True)

    review_parent = argparse.ArgumentParser(add_help=False)
    review_parent.add_argument("--repo", required=True)
    review_parent.add_argument("--range", dest="review_range")
    review_parent.add_argument("--path", dest="paths", action="append", default=[])
    review_parent.add_argument("--spec", dest="specs", action="append", default=[])
    review_parent.add_argument("--plan", dest="plans", action="append", default=[])
    review_parent.add_argument(
        "--context", dest="contexts", action="append", default=[]
    )
    review_parent.add_argument("--acceptance", action="append", default=[])
    review_parent.add_argument("--tests-run", action="append", default=[])
    review_parent.add_argument(
        "--concern", dest="concerns", action="append", default=[]
    )
    review_parent.add_argument(
        "--reviewer",
        choices=[backend.value for backend in ReviewerBackend],
        default=ReviewerBackend.CLAUDE.value,
    )
    review_parent.add_argument("--timeout", type=_positive_timeout)
    review_parent.add_argument("--output-dir")

    format_parent = argparse.ArgumentParser(add_help=False)
    format_parent.add_argument(
        "--format",
        dest="output_format",
        choices=("json", "md"),
        default="json",
    )

    for mode in ("quick", "milestone", "deep"):
        subparsers.add_parser(mode, parents=[review_parent, format_parent])

    verify_parser = subparsers.add_parser("verify", parents=[format_parent])
    verify_parser.add_argument("run_json")
    verify_parser.add_argument("finding_id")
    verify_parser.add_argument(
        "--verdict", required=True, choices=[verdict.value for verdict in Verdict]
    )
    verify_parser.add_argument("--evidence", required=True)
    verify_parser.add_argument("--reasoning", required=True)
    verify_parser.add_argument("--action", required=True)

    finalize_parser = subparsers.add_parser("finalize", parents=[format_parent])
    finalize_parser.add_argument("run_json")
    finalize_parser.add_argument(
        "--validation-command",
        dest="validation_commands",
        action="append",
        required=True,
    )
    finalize_parser.add_argument(
        "--validation-result", required=True, choices=("PASS", "FAIL")
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command in {mode.value for mode in ReviewMode}:
            request = ReviewRequest(
                repo=Path(args.repo),
                mode=ReviewMode(args.command),
                review_range=args.review_range,
                paths=tuple(args.paths),
                specs=tuple(args.specs),
                plans=tuple(args.plans),
                extra_contexts=tuple(args.contexts),
                acceptance_criteria=tuple(args.acceptance),
                tests_run=tuple(args.tests_run),
                known_concerns=tuple(args.concerns),
                timeout=(
                    args.timeout
                    if args.timeout is not None
                    else DEFAULT_REVIEW_TIMEOUT
                ),
                output_dir=(
                    Path(args.output_dir) if args.output_dir is not None else None
                ),
                reviewer_backend=ReviewerBackend(args.reviewer),
            )
            paths = run_review(request, notify=_print_notice)
            store = _store_for_run_json(paths.json_path)
            state = store.load(paths)
            _print_success(paths, state, args.output_format)
            return 0

        run_json = Path(os.path.abspath(args.run_json))
        paths = ArtifactPaths(run_json, run_json.with_suffix(".md"))
        store = _store_for_run_json(run_json)
        if args.command == "verify":
            state = store.record(
                run_json,
                args.finding_id,
                verdict=Verdict(args.verdict),
                evidence=args.evidence,
                reasoning=args.reasoning,
                action=args.action,
            )
        elif args.command == "finalize":
            state = store.finalize(
                run_json,
                commands=args.validation_commands,
                result=args.validation_result,
            )
        else:  # argparse requires a known subcommand.
            raise AssertionError("unreachable command")
        _print_success(paths, state, args.output_format)
        return 0
    except ReviewerOutputError as error:
        _print_error("reviewer output was invalid" + _render_diagnostic(error))
        return 5
    except ReviewerInterruptedError as error:
        _print_error(
            "reviewer invocation was interrupted" + _render_diagnostic(error)
        )
        return 4
    except ClaudeExecutableNotFound as error:
        _print_error(
            "Claude Code executable was not found" + _render_diagnostic(error)
        )
        return 4
    except ClaudeAuthenticationError as error:
        _print_error(
            "Claude Code authentication failed" + _render_diagnostic(error)
        )
        return 4
    except ClaudeCustomEndpointError:
        _print_error(
            "refusing to run with ANTHROPIC_BASE_URL set; unset it, or set "
            "AGENT_REVIEW_ALLOW_CUSTOM_ENDPOINT=1 to acknowledge"
        )
        return 4
    except ClaudeCapabilityError as error:
        _print_error(
            "Claude Code safety capabilities are unavailable"
            + _render_diagnostic(error)
        )
        return 4
    except UnsupportedReviewerPlatform as error:
        _print_error(
            "reviewer platform is unsupported" + _render_diagnostic(error)
        )
        return 4
    except ClaudeInvocationError as error:
        _print_error(
            _claude_invocation_message(error) + _render_diagnostic(error)
        )
        return 4
    except ReviewerExecutableNotFound as error:
        _print_error(
            "reviewer executable was not found" + _render_diagnostic(error)
        )
        return 4
    except ReviewerAuthenticationError as error:
        # Deliberately "probe failed", not "authentication failed". Claude
        # Code has a machine-readable check and is reported precisely by the
        # ClaudeAuthenticationError branch above; this generic branch is
        # reached by backends whose preflight can only prove the CLI runs
        # and lists models (SPEC.md Sec 15.3 item 1). A non-zero exit, empty
        # listing, or network failure there is not evidence of a bad
        # credential, and naming it "authentication failed" sends an
        # operator to re-login over what may be an unrelated fault.
        _print_error(
            "reviewer authentication probe failed" + _render_diagnostic(error)
        )
        return 4
    except ReviewerCapabilityError as error:
        _print_error(
            "reviewer safety capabilities are unavailable"
            + _render_diagnostic(error)
        )
        return 4
    except ReviewerInvocationError as error:
        _print_error("reviewer invocation failed" + _render_diagnostic(error))
        return 4
    except ReviewerError as error:
        _print_error("reviewer invocation failed" + _render_diagnostic(error))
        return 4
    except EmptyReviewScopeError as error:
        _print_error(str(error))
        return 3
    except UnresolvedMergeConflictError as error:
        _print_error(str(error))
        return 3
    except NotGitRepository:
        _print_error("repository is not a Git worktree")
        return 3
    except ReviewRangeUnavailable:
        _print_error("review range is unavailable")
        return 3
    except InvalidReviewRange:
        _print_error("review range is invalid")
        return 3
    except InvalidReviewPath:
        _print_error("review path is invalid")
        return 3
    except GitCommandError:
        _print_error("Git inspection failed")
        return 3
    except GitContextError:
        _print_error("Git preflight failed")
        return 3
    except ValidationFailedError:
        _print_error("validation failed")
        return 8
    except ArtifactDurabilityError as error:
        message = "artifact durability could not be confirmed"
        if error.json_path is None:
            _print_error(message)
        else:
            _print_recovery_error(message, error.json_path)
        return 6
    except ArtifactRenderError as error:
        _print_recovery_error(
            "artifact Markdown synchronization failed", error.json_path
        )
        return 7
    except (
        SnapshotError,
        WorkingTreeChangedError,
        ArtifactSafetyError,
    ) as error:
        _print_error("safety invariant failed" + _render_reason(error))
        return 6
    except ArtifactError as error:
        _print_error("artifact gate failed" + _render_reason(error))
        return 7
    except _MarkdownStdoutEncodingError as error:
        _print_recovery_error(
            "Markdown standard output could not be encoded", error.json_path
        )
        return 9


def _store_for_run_json(run_json: Path) -> ArtifactStore:
    absolute = Path(os.path.abspath(run_json))
    return ArtifactStore(absolute.parent, output_dir=absolute.parent)


def _print_success(
    paths: ArtifactPaths,
    state: ArtifactState,
    output_format: str = "json",
) -> None:
    if output_format == "md":
        # The JSON branch below is ASCII by construction (ensure_ascii=True);
        # the Markdown branch is not, because the artifact rendering carries
        # reviewer prose and repository paths verbatim. Under an ASCII stdout
        # encoding the write raises, and an uncaught raise here would report a
        # run that in fact completed as a traceback.
        try:
            sys.stdout.write(render_cli_markdown(paths, state))
        except UnicodeEncodeError as error:
            raise _MarkdownStdoutEncodingError(paths.json_path) from error
        return

    print(
        json.dumps(
            {
                "generation": state.generation,
                "json_path": str(paths.json_path),
                "markdown_path": str(paths.markdown_path),
                "run_id": state.run.run_id,
                "status": state.status,
            },
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
    )


def _print_error(message: str) -> None:
    print(f"agent-review: {message}", file=sys.stderr)


def _print_notice(message: str) -> None:
    print(f"agent-review: notice: {message}", file=sys.stderr)


_PUBLIC_REASON_BY_ERROR_TYPE: dict[type[BaseException], str] = {
    SnapshotError: "SnapshotError",
    SensitiveContextError: "SensitiveContextError",
    InvalidContextPathError: "InvalidContextPathError",
    UnsupportedScopedFileError: "UnsupportedScopedFileError",
    SnapshotCleanupError: "SnapshotCleanupError",
    SnapshotPreparationError: "SnapshotPreparationError",
    PostReviewFingerprintError: "PostReviewFingerprintError",
    WorkingScopeVerificationError: "WorkingScopeVerificationError",
    WorkingTreeChangedError: "WorkingTreeChangedError",
    ArtifactSafetyError: "ArtifactSafetyError",
    ArtifactError: "ArtifactError",
    ArtifactExistsError: "ArtifactExistsError",
    ArtifactFormatError: "ArtifactFormatError",
    ArtifactConflictError: "ArtifactConflictError",
    ArtifactCompleteError: "ArtifactCompleteError",
    UnknownFindingError: "UnknownFindingError",
    AlreadyVerifiedError: "AlreadyVerifiedError",
    VerificationIncompleteError: "VerificationIncompleteError",
    InvalidVerdictError: "InvalidVerdictError",
    InvalidActionError: "InvalidActionError",
    PendingVerificationError: "PendingVerificationError",
    InvalidValidationError: "InvalidValidationError",
}


def _render_reason(error: BaseException) -> str:
    reason = _PUBLIC_REASON_BY_ERROR_TYPE.get(type(error))
    if reason is None:
        if isinstance(error, UnsupportedScopedFileError):
            reason = "UnsupportedScopedFileError"
        elif isinstance(error, WorkingTreeChangedError):
            reason = "WorkingTreeChangedError"
        elif isinstance(error, ArtifactSafetyError):
            reason = "ArtifactSafetyError"
        elif isinstance(error, SnapshotError):
            reason = "SnapshotError"
        elif isinstance(error, ArtifactError):
            reason = "ArtifactError"
        else:
            return ""

    rendered = f"; reason={reason}"
    if type(error) is WorkingTreeChangedError:
        changed_components = getattr(error, "changed_components", None)
        component_order = ("status", "staged", "unstaged", "untracked")
        if (
            type(changed_components) is tuple
            and bool(changed_components)
            and all(
                type(component) is str and component in component_order
                for component in changed_components
            )
            and len(set(changed_components)) == len(changed_components)
            and changed_components
            == tuple(
                component
                for component in component_order
                if component in changed_components
            )
        ):
            rendered += f", changed={','.join(changed_components)}"
    return rendered


_DIAGNOSTIC_SUBTYPE = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")
# One reason slug. A single failure may name several (a snapshot leaking both
# hooks and MCP servers), joined by commas; each element is validated
# independently and any element that does not fit is dropped rather than
# printed, so a malformed value can never carry content onto stderr.
_DIAGNOSTIC_REASON = re.compile(r"\A[a-z][a-z0-9-]{0,63}\Z")
_MAX_RENDERED_REASONS = 16


def _render_failure_reason(error: BaseException) -> str:
    """Render a reviewer failure's content-free `reason`, if it has one.

    Distinct from `_render_reason` below, which renders the exception TYPE
    NAME for snapshot/artifact gate failures. Both print under a `reason=`
    key but they are never reachable from the same `except` branch, and the
    message each is appended to says which gate refused.

    The CLI deliberately never prints a reviewer exception's message: it can
    quote configuration keys, flag names, or probe output. That left every
    failure of one exception type indistinguishable - a Grok CLI too old to
    document `--sandbox` and a snapshot carrying live hooks past isolation
    both printed only "reviewer safety capabilities are unavailable", which
    an operator cannot act on. `reason` is the narrow, fixed-vocabulary
    channel that restores the distinction; this renderer re-validates every
    element against `_DIAGNOSTIC_REASON` rather than trusting the raiser, so
    the guarantee holds structurally and not by convention.
    """
    reason = getattr(error, "reason", None)
    if type(reason) is not str or not reason:
        return ""
    accepted = [
        element
        for element in reason.split(",")[:_MAX_RENDERED_REASONS]
        if _DIAGNOSTIC_REASON.fullmatch(element) is not None
    ]
    if not accepted:
        return ""
    return "reason=" + "+".join(accepted)


def _render_diagnostic(error: BaseException) -> str:
    """Render the content-free failure context: `reason`, then process fields.

    `reason` names WHICH step refused; the `ProcessDiagnostic` fields
    describe HOW the process behaved. Either may be absent, and the joined
    result stays empty when both are, preserving the exact legacy output for
    errors that carry neither.
    """
    fields: list[str] = []
    rendered_reason = _render_failure_reason(error)
    if rendered_reason:
        fields.append(rendered_reason)

    diagnostic = getattr(error, "diagnostic", None)
    if type(diagnostic) is not ProcessDiagnostic:
        return ("; " + ", ".join(fields)) if fields else ""

    exit_code = diagnostic.exit_code
    if (
        type(exit_code) is int
        and -sys.maxsize - 1 <= exit_code <= sys.maxsize
    ):
        fields.append(f"exit_code={exit_code}")
    stdout_bytes = diagnostic.stdout_bytes
    if type(stdout_bytes) is int and 0 <= stdout_bytes <= sys.maxsize:
        fields.append(f"stdout_bytes={stdout_bytes}")
    stderr_bytes = diagnostic.stderr_bytes
    if type(stderr_bytes) is int and 0 <= stderr_bytes <= sys.maxsize:
        fields.append(f"stderr_bytes={stderr_bytes}")
    subtype = diagnostic.observed_subtype
    if (
        type(subtype) is str
        and _DIAGNOSTIC_SUBTYPE.fullmatch(subtype) is not None
    ):
        fields.append(f"stdout_subtype={subtype}")
    status = diagnostic.api_error_status
    if type(status) is int and 100 <= status <= 599:
        fields.append(f"api_error_status={status}")
    if not fields:
        return ""
    return "; " + ", ".join(fields)


def _claude_invocation_message(error: ClaudeInvocationError) -> str:
    messages = {
        "error_during_execution": "Claude Code failed during execution",
        "error_max_budget_usd": "Claude Code budget limit reached",
        "error_max_structured_output_retries": (
            "Claude Code structured-output retries exhausted"
        ),
        "error_max_turns": "Claude Code turn limit reached",
    }
    reported_subtype = error.reported_subtype
    message = (
        messages[reported_subtype]
        if type(reported_subtype) is str and reported_subtype in messages
        else None
    )
    status = error.api_error_status
    if type(status) is int and 100 <= status <= 599:
        if message is None:
            message = "Claude Code request failed"
        return f"{message} (HTTP {status})"
    if message is None:
        return "reviewer invocation failed"
    return message


def _print_recovery_error(message: str, json_path: Path) -> None:
    escaped_path = json.dumps(str(json_path), ensure_ascii=True)
    print(
        f"agent-review: {message}; recovery_json={escaped_path}",
        file=sys.stderr,
    )
