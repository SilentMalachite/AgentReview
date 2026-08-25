"""Safe end-to-end orchestration for one independent review run."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import math
from pathlib import Path
import secrets

from .artifact import ARTIFACT_SCHEMA_VERSION, ArtifactPaths, ArtifactStore
from .git_context import (
    ReviewScope,
    build_diff,
    inspect_repository,
    isolated_git_session,
    resolve_scope,
)
from .models import (
    CoverageReport,
    FindingRecord,
    ReviewerBackend,
    ReviewerOutput,
    ReviewMode,
    ReviewRun,
)
from .grok_reviewer import discover_grok_build
from .prompt import build_brief, build_reviewer_prompt
from .reviewer import Reviewer, discover_claude_code
from .snapshot import (
    SnapshotError,
    compare_fingerprints,
    filter_sensitive_review_paths,
    fingerprint_worktree,
    materialize_snapshot,
    resolve_context_paths,
)


DEFAULT_REVIEW_TIMEOUT = 120.0


class WorkingTreeChangedError(RuntimeError):
    """The source repository changed while an external review was running."""

    def __init__(self, changed_components: Sequence[str]) -> None:
        self.changed_components = tuple(changed_components)
        self.changed_count = len(self.changed_components)
        super().__init__(
            "working tree changed during review "
            f"({', '.join(self.changed_components)})"
        )


class EmptyReviewScopeError(RuntimeError):
    """No requested change can be presented to the reviewer safely."""

    def __init__(self, coverage: CoverageReport) -> None:
        self.coverage = coverage
        if not coverage.requested_paths:
            message = "review scope is empty: the range contains no reviewable changes"
        else:
            counts: dict[str, int] = {}
            for item in coverage.dropped:
                counts[item.reason] = counts.get(item.reason, 0) + 1
            summary = ", ".join(
                f"{reason}={count}" for reason, count in sorted(counts.items())
            )
            message = (
                "review scope is empty: all "
                f"{len(coverage.requested_paths)} changed paths were withheld"
                f" ({summary})"
            )
        super().__init__(message)


class SnapshotCleanupError(SnapshotError):
    """A reviewer snapshot could not be removed with safety guarantees."""

    def __init__(self) -> None:
        super().__init__("snapshot cleanup failed safely")


class SnapshotPreparationError(SnapshotError):
    """Snapshot setup failed at an untrusted local I/O boundary."""

    def __init__(self) -> None:
        super().__init__("snapshot preparation failed safely")


class PostReviewFingerprintError(SnapshotError):
    """The post-review source-tree invariant could not be established."""

    def __init__(self) -> None:
        super().__init__("post-review worktree verification failed safely")


class WorkingScopeVerificationError(SnapshotError):
    """The working-tree endpoint scope could not be re-established safely."""

    def __init__(self) -> None:
        super().__init__("working-tree review scope verification failed safely")


@dataclass(frozen=True)
class ReviewRequest:
    """Validated, immutable inputs for one repository review."""

    repo: Path
    mode: ReviewMode
    review_range: str | None = None
    paths: tuple[str, ...] = ()
    specs: tuple[str, ...] = ()
    plans: tuple[str, ...] = ()
    extra_contexts: tuple[str, ...] = ()
    acceptance_criteria: tuple[str, ...] = ()
    tests_run: tuple[str, ...] = ()
    known_concerns: tuple[str, ...] = ()
    timeout: float = DEFAULT_REVIEW_TIMEOUT
    output_dir: Path | None = None
    reviewer_backend: ReviewerBackend = ReviewerBackend.CLAUDE

    def __post_init__(self) -> None:
        timeout = self.timeout
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or float(timeout) <= 0
        ):
            raise ValueError("review timeout must be a positive finite number")
        object.__setattr__(self, "repo", Path(self.repo))
        object.__setattr__(self, "mode", ReviewMode(self.mode))
        object.__setattr__(
            self, "reviewer_backend", ReviewerBackend(self.reviewer_backend)
        )
        object.__setattr__(self, "timeout", float(timeout))
        if self.output_dir is not None:
            object.__setattr__(self, "output_dir", Path(self.output_dir))
        for name in (
            "paths",
            "specs",
            "plans",
            "extra_contexts",
            "acceptance_criteria",
            "tests_run",
            "known_concerns",
        ):
            value = getattr(self, name)
            if isinstance(value, (str, bytes)):
                raise TypeError(f"{name} must be a sequence of strings")
            items = tuple(value)
            if any(not isinstance(item, str) for item in items):
                raise TypeError(f"{name} must contain only strings")
            object.__setattr__(self, name, items)

    @property
    def objective(self) -> str:
        return (
            f"Perform an independent {self.mode.value} review of the selected "
            "repository changes."
        )

    @property
    def change_summary(self) -> str:
        return (
            "Review the Git scope selected by the requested range and path filters, "
            "and report only material defects supported by evidence."
        )


def discover_reviewer(backend: ReviewerBackend) -> Reviewer:
    """Resolve exactly the requested reviewer backend. Never fall back."""

    selected = ReviewerBackend(backend)
    if selected is ReviewerBackend.CLAUDE:
        return discover_claude_code()
    if selected is ReviewerBackend.GROK:
        return discover_grok_build()
    raise AssertionError("unreachable reviewer backend")


def create_review_run(
    request: ReviewRequest,
    scope: ReviewScope,
    reviewer_name: str,
    output: ReviewerOutput,
    *,
    context_paths: Sequence[str],
    coverage: CoverageReport,
) -> ReviewRun:
    """Convert reviewer output into the primary-agent verification artifact."""

    return ReviewRun(
        schema_version=ARTIFACT_SCHEMA_VERSION,
        run_id=f"ar-{secrets.token_hex(16)}",
        mode=request.mode,
        reviewer=reviewer_name,
        review_range=scope.label,
        context=tuple(context_paths),
        coverage=coverage,
        findings=[FindingRecord(finding=finding) for finding in output.findings],
    )


def _chain(error: BaseException, cause: BaseException | None) -> BaseException:
    if cause is not None and cause is not error:
        error.__cause__ = cause
        error.__suppress_context__ = True
    return error


def _enter_snapshot_safely(snapshot_manager):
    snapshot = None
    preparation_failed = False
    try:
        snapshot = snapshot_manager.__enter__()
    except (KeyboardInterrupt, SystemExit):
        raise
    except SnapshotError:
        raise
    except (OSError, TypeError, NotImplementedError):
        preparation_failed = True
    if preparation_failed:
        raise SnapshotPreparationError() from None
    return snapshot


def _verify_working_scope_endpoints(
    request: ReviewRequest, scope: ReviewScope
) -> None:
    if scope.kind != "working_tree":
        return
    fresh_scope: ReviewScope | None = None
    inspection_failed = False
    try:
        fresh_context = inspect_repository(scope.root)
        fresh_scope = resolve_scope(
            fresh_context,
            request.review_range,
            request.paths,
            output_dir=request.output_dir,
        )
    except (KeyboardInterrupt, SystemExit):
        raise
    except Exception:
        inspection_failed = True
    if inspection_failed or fresh_scope is None:
        raise WorkingScopeVerificationError() from None
    if (
        fresh_scope.kind != "working_tree"
        or fresh_scope.rename_source_paths != scope.rename_source_paths
        or fresh_scope.rename_destination_paths != scope.rename_destination_paths
        or fresh_scope.rename_source_blobs != scope.rename_source_blobs
        or fresh_scope.rename_destination_blobs != scope.rename_destination_blobs
    ):
        raise WorkingScopeVerificationError() from None


def _run_review_in_session(
    request: ReviewRequest,
    reviewer: Reviewer | None = None,
    store: ArtifactStore | None = None,
    notify: Callable[[str], None] | None = None,
) -> ArtifactPaths:
    """Run one read-only review and persist output only after invariants hold."""

    context = inspect_repository(request.repo)
    scope = resolve_scope(
        context,
        request.review_range,
        request.paths,
        output_dir=request.output_dir,
    )
    requested_context = resolve_context_paths(
        context,
        scope,
        request.specs,
        request.plans,
        request.extra_contexts,
    )
    included = filter_sensitive_review_paths(scope, requested_context)
    diff = build_diff(scope, included.diff_paths)

    selected_reviewer = (
        reviewer
        if reviewer is not None
        else discover_reviewer(request.reviewer_backend)
    )
    selected_store = (
        store
        if store is not None
        else ArtifactStore(context.root, output_dir=request.output_dir)
    )

    before = fingerprint_worktree(context.root)
    output: ReviewerOutput | None = None
    reviewer_context_paths: tuple[str, ...] = ()
    coverage: CoverageReport | None = None
    operation_error: BaseException | None = None
    cleanup_error: SnapshotCleanupError | None = None
    cleanup_control: BaseException | None = None
    snapshot_manager = materialize_snapshot(
        context.root,
        scope=scope,
        context_paths=included.context_paths,
        excluded_roots=scope.excluded_paths,
    )
    entered = False
    try:
        snapshot = _enter_snapshot_safely(snapshot_manager)
        entered = True
        coverage = snapshot.coverage
        if not coverage.reviewed_paths:
            raise EmptyReviewScopeError(coverage)
        reviewer_context_paths = snapshot.reviewer_context_paths
        brief = build_brief(
            request,
            scope,
            coverage=coverage,
            context_paths=reviewer_context_paths,
        )
        snapshot.write_review_inputs(brief=brief, diff=diff)
        snapshot.lock_read_only()
        _verify_working_scope_endpoints(request, scope)
        output = selected_reviewer.review(
            cwd=snapshot.root,
            prompt=build_reviewer_prompt(request.mode, brief),
            timeout=request.timeout,
        )
    except BaseException as error:
        operation_error = error
    finally:
        if entered:
            try:
                snapshot_manager.__exit__(None, None, None)
            except BaseException as error:
                if isinstance(error, (KeyboardInterrupt, SystemExit)):
                    cleanup_control = error
                else:
                    cleanup_error = SnapshotCleanupError()

    operation_control = isinstance(
        operation_error, (KeyboardInterrupt, SystemExit)
    )
    control_error = cleanup_control or (
        operation_error if operation_control else None
    )
    control_cause = (
        operation_error if cleanup_control is not None else cleanup_error
    )
    if control_error is not None:
        primary_error = control_error
    elif cleanup_error is not None:
        primary_error = _chain(cleanup_error, operation_error)
    else:
        primary_error = operation_error
    post_review_verification_failed = False
    try:
        after = fingerprint_worktree(context.root)
        comparison = compare_fingerprints(before, after)
    except (KeyboardInterrupt, SystemExit) as error:
        if primary_error is not None and primary_error is not error:
            raise error from primary_error
        raise
    except Exception:
        post_review_verification_failed = True
    if post_review_verification_failed:
        if control_error is not None:
            if control_cause is not None:
                raise control_error from control_cause
            raise control_error from None
        verification_error = PostReviewFingerprintError()
        if primary_error is not None:
            raise verification_error from primary_error
        raise verification_error from None

    if control_error is not None:
        if control_cause is not None:
            raise control_error from control_cause
        raise control_error
    if comparison.changed:
        raise WorkingTreeChangedError(comparison.changed_components) from primary_error
    if comparison.ignored_changed and notify is not None:
        notify(
            "gitignored files changed during the review; they are outside the "
            "review scope and did not invalidate the run"
        )
    if primary_error is not None:
        raise primary_error
    if output is None:  # Defensive invariant; review either returns or raises.
        raise RuntimeError("reviewer returned no output")
    if coverage is None:
        raise RuntimeError("reviewer state is incomplete")

    run = create_review_run(
        request,
        scope,
        selected_reviewer.name,
        output,
        context_paths=reviewer_context_paths,
        coverage=coverage,
    )
    return selected_store.create(run)


def run_review(
    request: ReviewRequest,
    reviewer: Reviewer | None = None,
    store: ArtifactStore | None = None,
    notify: Callable[[str], None] | None = None,
) -> ArtifactPaths:
    """Run one review while reusing its isolated Git hook configuration."""

    with isolated_git_session():
        return _run_review_in_session(
            request, reviewer=reviewer, store=store, notify=notify
        )
