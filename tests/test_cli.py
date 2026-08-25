import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from agent_review.artifact import (
    AlreadyVerifiedError,
    ArtifactConflictError,
    ArtifactCompleteError,
    ArtifactDurabilityError,
    ArtifactError,
    ArtifactExistsError,
    ArtifactFormatError,
    ArtifactPaths,
    ArtifactRenderError,
    ArtifactSafetyError,
    ArtifactState,
    InvalidActionError,
    InvalidValidationError,
    InvalidVerdictError,
    PendingVerificationError,
    UnknownFindingError,
    ValidationFailedError,
    VerificationIncompleteError,
)
from agent_review.cli import build_parser, main
from agent_review.git_context import (
    GitCommandError,
    InvalidReviewPath,
    InvalidReviewRange,
    NotGitRepository,
    ReviewRangeUnavailable,
    UnresolvedMergeConflictError,
)
from agent_review.models import (
    CoverageReport,
    DroppedPath,
    ReviewMode,
    ReviewRun,
    Verdict,
)
from agent_review.reviewer import (
    ClaudeAuthenticationError,
    ClaudeCapabilityError,
    ClaudeCustomEndpointError,
    ClaudeExecutableNotFound,
    ClaudeInvocationError,
    ClaudeOutputError,
    ProcessDiagnostic,
    ReviewerError,
    ReviewerInterruptedError,
    UnsupportedReviewerPlatform,
)
from agent_review.snapshot import (
    InvalidContextPathError,
    SensitiveContextError,
    SnapshotError,
    UnsupportedScopedFileError,
)
from agent_review.workflow import (
    EmptyReviewScopeError,
    PostReviewFingerprintError,
    SnapshotCleanupError,
    SnapshotPreparationError,
    WorkingScopeVerificationError,
    WorkingTreeChangedError,
)


REPO_ROOT = Path(__file__).resolve().parents[1]


class BuildParserTests(unittest.TestCase):
    def test_review_modes_accept_repo(self) -> None:
        parser = build_parser()

        for mode in ("quick", "milestone", "deep"):
            with self.subTest(mode=mode):
                args = parser.parse_args([mode, "--repo", "."])
                self.assertEqual(args.command, mode)
                self.assertEqual(args.repo, ".")

    def test_review_command_exposes_context_options(self) -> None:
        args = build_parser().parse_args(
            [
                "milestone",
                "--repo",
                ".",
                "--range",
                "main..HEAD",
                "--path",
                "agent_review",
                "--path",
                "tests",
                "--spec",
                "SPEC.md",
                "--plan",
                "PLAN.md",
                "--context",
                "ADR.md",
                "--acceptance",
                "All tests pass",
                "--tests-run",
                "python3 -m unittest",
                "--concern",
                "CLI compatibility",
                "--timeout",
                "120",
                "--output-dir",
                "artifacts",
            ]
        )

        self.assertEqual(args.review_range, "main..HEAD")
        self.assertEqual(args.paths, ["agent_review", "tests"])
        self.assertEqual(args.specs, ["SPEC.md"])
        self.assertEqual(args.plans, ["PLAN.md"])
        self.assertEqual(args.contexts, ["ADR.md"])
        self.assertEqual(args.acceptance, ["All tests pass"])
        self.assertEqual(args.tests_run, ["python3 -m unittest"])
        self.assertEqual(args.concerns, ["CLI compatibility"])
        self.assertEqual(args.timeout, 120)
        self.assertEqual(args.output_dir, "artifacts")

    def test_verify_is_a_separate_command(self) -> None:
        args = build_parser().parse_args(
            [
                "verify",
                "run.json",
                "AR-001",
                "--verdict",
                "VALID",
                "--evidence",
                "tests/test_cli.py:1",
                "--reasoning",
                "The behavior is confirmed.",
                "--action",
                "Apply the minimal fix.",
            ]
        )

        self.assertEqual(args.command, "verify")
        self.assertEqual(args.run_json, "run.json")
        self.assertEqual(args.finding_id, "AR-001")
        self.assertEqual(args.verdict, "VALID")

    def test_finalize_exposes_validation_contract(self) -> None:
        args = build_parser().parse_args(
            [
                "finalize",
                "run.json",
                "--validation-command",
                "python3 -m unittest",
                "--validation-command",
                "python3 -m compileall agent_review",
                "--validation-result",
                "PASS",
            ]
        )

        self.assertEqual(args.command, "finalize")
        self.assertEqual(args.run_json, "run.json")
        self.assertEqual(
            args.validation_commands,
            ["python3 -m unittest", "python3 -m compileall agent_review"],
        )
        self.assertEqual(args.validation_result, "PASS")

    def test_finalize_requires_at_least_one_validation_command(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                build_parser().parse_args(
                    ["finalize", "run.json", "--validation-result", "PASS"]
                )

        self.assertEqual(raised.exception.code, 2)

    def test_review_timeout_must_be_positive_and_finite(self) -> None:
        for timeout in ("0", "-1", "nan", "inf"):
            with self.subTest(timeout=timeout), contextlib.redirect_stderr(
                io.StringIO()
            ):
                with self.assertRaises(SystemExit) as raised:
                    build_parser().parse_args(
                        ["quick", "--repo", ".", "--timeout", timeout]
                    )

            self.assertEqual(raised.exception.code, 2)


class MainTests(unittest.TestCase):
    def test_help_succeeds(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                main(["--help"])

        self.assertEqual(raised.exception.code, 0)

    @staticmethod
    def _state(mode: ReviewMode = ReviewMode.QUICK) -> ArtifactState:
        return ArtifactState(
            ReviewRun(
                schema_version=2,
                run_id="ar-safe-run",
                mode=mode,
                reviewer="Claude Code",
                review_range="working-tree:HEAD",
                context=(),
                coverage=CoverageReport(
                    requested_paths=("src/app.py",),
                    reviewed_paths=("src/app.py",),
                    dropped=(),
                ),
                findings=[],
            ),
            generation=1,
            status="OPEN",
        )

    def test_review_prints_workflow_notices_to_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ArtifactPaths(root / "review.json", root / "review.md")
            fake_store = mock.Mock()
            fake_store.load.return_value = self._state(ReviewMode.QUICK)
            stdout = io.StringIO()
            stderr = io.StringIO()

            def fake_run_review(request, notify=None):
                self.assertIsNotNone(notify)
                notify("gitignored files changed during the review")
                return paths

            with mock.patch(
                "agent_review.cli.run_review", side_effect=fake_run_review
            ), mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = main(["quick", "--repo", str(root)])

        self.assertEqual(code, 0)
        self.assertIn("gitignored files changed during the review", stderr.getvalue())
        self.assertNotIn("gitignored", stdout.getvalue())

    def test_review_builds_request_and_prints_only_structured_success(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ArtifactPaths(root / "review.json", root / "review.md")
            fake_store = mock.Mock()
            fake_store.load.return_value = self._state(ReviewMode.MILESTONE)
            stdout = io.StringIO()
            with mock.patch(
                "agent_review.cli.run_review", return_value=paths
            ) as run, mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ) as store_type, contextlib.redirect_stdout(stdout):
                code = main(
                    [
                        "milestone",
                        "--repo",
                        str(root),
                        "--range",
                        "main..HEAD",
                        "--path",
                        "src",
                        "--spec",
                        "SPEC.md",
                        "--acceptance",
                        "Tests pass",
                        "--timeout",
                        "30",
                        "--output-dir",
                        "artifacts",
                    ]
                )

        self.assertEqual(code, 0)
        request = run.call_args.args[0]
        self.assertEqual(request.mode, ReviewMode.MILESTONE)
        self.assertEqual(request.paths, ("src",))
        self.assertEqual(request.specs, ("SPEC.md",))
        self.assertEqual(request.timeout, 30.0)
        self.assertEqual(request.output_dir, Path("artifacts"))
        store_type.assert_called_once_with(root, output_dir=root)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(
            payload,
            {
                "generation": 1,
                "json_path": str(paths.json_path),
                "markdown_path": str(paths.markdown_path),
                "run_id": "ar-safe-run",
                "status": "OPEN",
            },
        )

    def test_git_failures_have_type_specific_content_free_diagnostics(self) -> None:
        cases = (
            (
                NotGitRepository("PRIVATE body"),
                "repository is not a Git worktree",
            ),
            (
                ReviewRangeUnavailable("PRIVATE body"),
                "review range is unavailable",
            ),
            (InvalidReviewRange("PRIVATE body"), "review range is invalid"),
            (InvalidReviewPath("PRIVATE body"), "review path is invalid"),
            (
                UnresolvedMergeConflictError(2),
                "repository has unresolved merge conflicts (2 paths); "
                "resolve them before review",
            ),
            (GitCommandError("PRIVATE body"), "Git inspection failed"),
        )

        for error, message in cases:
            with self.subTest(error=type(error).__name__):
                error.__cause__ = RuntimeError("PRIVATE cause /secret/path")
                error.__context__ = RuntimeError("PRIVATE context /secret/path")
                stdout = io.StringIO()
                stderr = io.StringIO()
                with mock.patch(
                    "agent_review.cli.run_review", side_effect=error
                ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                    stderr
                ):
                    code = main(["quick", "--repo", "."])

                self.assertEqual(code, 3)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), f"agent-review: {message}\n")
                self.assertNotIn("PRIVATE", stderr.getvalue())
                self.assertNotIn("/secret", stderr.getvalue())

    def test_finding_01_empty_scope_returns_range_exit_with_safe_counts(self) -> None:
        error = EmptyReviewScopeError(
            CoverageReport(
                requested_paths=(".env", "production.env"),
                reviewed_paths=(),
                dropped=(
                    DroppedPath(".env", "sensitive"),
                    DroppedPath("production.env", "sensitive"),
                ),
            )
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 3)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(),
            "agent-review: review scope is empty: all 2 changed paths were withheld "
            "(sensitive=2)\n",
        )

    def test_reviewer_failures_have_type_specific_content_free_diagnostics(self) -> None:
        cases = (
            (
                ClaudeExecutableNotFound("PRIVATE body"),
                4,
                "Claude Code executable was not found",
            ),
            (
                ClaudeAuthenticationError("PRIVATE body"),
                4,
                "Claude Code authentication failed",
            ),
            (
                ClaudeCapabilityError("PRIVATE body"),
                4,
                "Claude Code safety capabilities are unavailable",
            ),
            (
                ClaudeCustomEndpointError("PRIVATE body"),
                4,
                "refusing to run with ANTHROPIC_BASE_URL set; unset it, or set "
                "AGENT_REVIEW_ALLOW_CUSTOM_ENDPOINT=1 to acknowledge",
            ),
            (
                UnsupportedReviewerPlatform("PRIVATE body"),
                4,
                "reviewer platform is unsupported",
            ),
            (
                ReviewerInterruptedError("PRIVATE body"),
                4,
                "reviewer invocation was interrupted",
            ),
            (
                ClaudeInvocationError("PRIVATE body"),
                4,
                "reviewer invocation failed",
            ),
            (
                ClaudeOutputError("PRIVATE body"),
                5,
                "reviewer output was invalid",
            ),
        )

        for error, expected, message in cases:
            with self.subTest(error=type(error).__name__):
                error.__cause__ = RuntimeError("PRIVATE cause /secret/path")
                error.__context__ = RuntimeError("PRIVATE context /secret/path")
                stdout = io.StringIO()
                stderr = io.StringIO()
                with mock.patch(
                    "agent_review.cli.run_review", side_effect=error
                ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                    stderr
                ):
                    code = main(["quick", "--repo", "."])

                self.assertEqual(code, expected)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), f"agent-review: {message}\n")
                self.assertNotIn("PRIVATE", stderr.getvalue())
                self.assertNotIn("/secret", stderr.getvalue())

    def test_invocation_failure_appends_valid_process_diagnostic(self) -> None:
        error = ClaudeInvocationError(
            "PRIVATE body TOKEN-123",
            diagnostic=ProcessDiagnostic(
                exit_code=1, stdout_bytes=0, stderr_bytes=142
            ),
        )
        stdout = io.StringIO()
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(),
            "agent-review: reviewer invocation failed; "
            "exit_code=1, stdout_bytes=0, stderr_bytes=142\n",
        )
        self.assertNotIn("PRIVATE", stderr.getvalue())
        self.assertNotIn("TOKEN-123", stderr.getvalue())

    def test_authentication_failure_appends_process_diagnostic(self) -> None:
        error = ClaudeAuthenticationError(
            "PRIVATE body",
            diagnostic=ProcessDiagnostic(
                exit_code=4, stdout_bytes=32, stderr_bytes=7
            ),
        )
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(
            stderr.getvalue(),
            "agent-review: Claude Code authentication failed; "
            "exit_code=4, stdout_bytes=32, stderr_bytes=7\n",
        )

    def test_reviewer_error_without_diagnostic_keeps_exact_legacy_output(self) -> None:
        error = ReviewerError("PRIVATE body")
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(
            stderr.getvalue(), "agent-review: reviewer invocation failed\n"
        )
        self.assertNotIn(";", stderr.getvalue())

    def test_diagnostic_renderer_revalidates_untrusted_field_values(self) -> None:
        error = ReviewerError(
            "PRIVATE body",
            diagnostic=ProcessDiagnostic(
                exit_code=True,  # type: ignore[arg-type]
                stdout_bytes=-1,
                stderr_bytes="PRIVATE",  # type: ignore[arg-type]
                observed_subtype="error\nPRIVATE",
                api_error_status=99,
            ),
        )
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(
            stderr.getvalue(), "agent-review: reviewer invocation failed\n"
        )
        self.assertNotIn("PRIVATE", stderr.getvalue())

    def test_diagnostic_renderer_rejects_unrenderable_large_integers(self) -> None:
        huge = 10**5000
        error = ReviewerError(
            "PRIVATE /secret TOKEN",
            diagnostic=ProcessDiagnostic(
                exit_code=huge,
                stdout_bytes=huge,
                stderr_bytes=huge,
            ),
        )
        stdout = io.StringIO()
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(), "agent-review: reviewer invocation failed\n"
        )
        self.assertNotIn("PRIVATE", stderr.getvalue())
        self.assertNotIn("/secret", stderr.getvalue())
        self.assertNotIn("TOKEN", stderr.getvalue())

    def test_diagnostic_renderer_accepts_integer_boundaries(self) -> None:
        cases = (
            ProcessDiagnostic(
                exit_code=-sys.maxsize - 1,
                stdout_bytes=0,
                stderr_bytes=sys.maxsize,
            ),
            ProcessDiagnostic(
                exit_code=sys.maxsize,
                stdout_bytes=sys.maxsize,
                stderr_bytes=0,
            ),
        )
        for diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                error = ReviewerError("PRIVATE", diagnostic=diagnostic)
                stdout = io.StringIO()
                stderr = io.StringIO()

                with mock.patch(
                    "agent_review.cli.run_review", side_effect=error
                ), contextlib.redirect_stdout(
                    stdout
                ), contextlib.redirect_stderr(stderr):
                    code = main(["quick", "--repo", "."])

                self.assertEqual(code, 4)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(
                    stderr.getvalue(),
                    "agent-review: reviewer invocation failed; "
                    f"exit_code={diagnostic.exit_code}, "
                    f"stdout_bytes={diagnostic.stdout_bytes}, "
                    f"stderr_bytes={diagnostic.stderr_bytes}\n",
                )
                self.assertNotIn("PRIVATE", stderr.getvalue())

    def test_reviewer_diagnostic_does_not_read_exception_string(self) -> None:
        class StringMustNotBeRead(ReviewerError):
            def __str__(self) -> str:
                raise AssertionError("exception string must not be read")

        error = StringMustNotBeRead(
            "PRIVATE body",
            diagnostic=ProcessDiagnostic(exit_code=9, stderr_bytes=4),
        )
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(
            stderr.getvalue(),
            "agent-review: reviewer invocation failed; exit_code=9, stderr_bytes=4\n",
        )

    def test_reported_runtime_failure_uses_only_safe_structured_diagnostic(self) -> None:
        error = ClaudeInvocationError(
            "PRIVATE result /secret/path TOKEN-123",
            reported_subtype="error_during_execution",
            api_error_status=401,
            diagnostic=ProcessDiagnostic(
                exit_code=1,
                stdout_bytes=211,
                stderr_bytes=14,
                observed_subtype="error_during_execution",
                api_error_status=401,
            ),
        )
        error.__cause__ = RuntimeError("PRIVATE cause")
        error.__context__ = RuntimeError("PRIVATE context")
        stdout = io.StringIO()
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(),
            "agent-review: Claude Code failed during execution (HTTP 401); "
            "exit_code=1, stdout_bytes=211, stderr_bytes=14, "
            "stdout_subtype=error_during_execution, api_error_status=401\n",
        )
        self.assertNotIn("PRIVATE", stderr.getvalue())
        self.assertNotIn("/secret", stderr.getvalue())
        self.assertNotIn("TOKEN-123", stderr.getvalue())

    def test_reported_api_status_is_visible_without_known_subtype(self) -> None:
        error = ClaudeInvocationError(
            "PRIVATE result /secret/path TOKEN-123",
            api_error_status=429,
            diagnostic=ProcessDiagnostic(
                exit_code=1,
                stdout_bytes=188,
                stderr_bytes=0,
                observed_subtype="error_rate_limited",
                api_error_status=429,
            ),
        )
        stdout = io.StringIO()
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(),
            "agent-review: Claude Code request failed (HTTP 429); "
            "exit_code=1, stdout_bytes=188, stderr_bytes=0, "
            "stdout_subtype=error_rate_limited, api_error_status=429\n",
        )
        self.assertNotIn("PRIVATE", stderr.getvalue())
        self.assertNotIn("/secret", stderr.getvalue())
        self.assertNotIn("TOKEN-123", stderr.getvalue())

    def test_non_string_reported_subtype_falls_back_without_secret_leak(self) -> None:
        error = ClaudeInvocationError(
            "PRIVATE /secret TOKEN",
            reported_subtype=["PRIVATE"],  # type: ignore[arg-type]
        )
        stdout = io.StringIO()
        stderr = io.StringIO()

        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(
            stderr.getvalue(), "agent-review: reviewer invocation failed\n"
        )
        self.assertNotIn("PRIVATE", stderr.getvalue())
        self.assertNotIn("/secret", stderr.getvalue())
        self.assertNotIn("TOKEN", stderr.getvalue())

    def test_safety_failures_append_fixed_public_reasons_without_secret_leak(
        self,
    ) -> None:
        cases = (
            (SnapshotError(), "SnapshotError"),
            (SensitiveContextError(), "SensitiveContextError"),
            (InvalidContextPathError(), "InvalidContextPathError"),
            (UnsupportedScopedFileError(), "UnsupportedScopedFileError"),
            (SnapshotCleanupError(), "SnapshotCleanupError"),
            (SnapshotPreparationError(), "SnapshotPreparationError"),
            (PostReviewFingerprintError(), "PostReviewFingerprintError"),
            (WorkingScopeVerificationError(), "WorkingScopeVerificationError"),
            (
                WorkingTreeChangedError(("unstaged", "untracked")),
                "WorkingTreeChangedError, changed=unstaged,untracked",
            ),
            (ArtifactSafetyError(), "ArtifactSafetyError"),
        )

        for error, reason in cases:
            with self.subTest(error=type(error).__name__):
                error.args = ("PRIVATE /secret/path TOKEN-123",)
                error.message = "PRIVATE message /secret/path TOKEN-123"
                error.__cause__ = RuntimeError("PRIVATE cause /secret/path")
                error.__context__ = RuntimeError("TOKEN-123 context")
                stdout = io.StringIO()
                stderr = io.StringIO()
                with mock.patch(
                    "agent_review.cli.run_review", side_effect=error
                ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                    stderr
                ):
                    code = main(["quick", "--repo", "."])

                self.assertEqual(code, 6)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(
                    stderr.getvalue(),
                    f"agent-review: safety invariant failed; reason={reason}\n",
                )
                self.assertNotIn("PRIVATE", stderr.getvalue())
                self.assertNotIn("/secret/path", stderr.getvalue())
                self.assertNotIn("TOKEN-123", stderr.getvalue())

    def test_artifact_failures_append_fixed_public_reasons_without_secret_leak(
        self,
    ) -> None:
        cases = (
            (ArtifactError(), "ArtifactError"),
            (ArtifactExistsError(), "ArtifactExistsError"),
            (ArtifactFormatError(), "ArtifactFormatError"),
            (ArtifactConflictError(), "ArtifactConflictError"),
            (ArtifactCompleteError(), "ArtifactCompleteError"),
            (UnknownFindingError(), "UnknownFindingError"),
            (AlreadyVerifiedError(), "AlreadyVerifiedError"),
            (VerificationIncompleteError(), "VerificationIncompleteError"),
            (InvalidVerdictError(), "InvalidVerdictError"),
            (InvalidActionError(), "InvalidActionError"),
            (PendingVerificationError(), "PendingVerificationError"),
            (InvalidValidationError(), "InvalidValidationError"),
        )

        for error, reason in cases:
            with self.subTest(error=type(error).__name__):
                error.args = ("PRIVATE /secret/path TOKEN-123",)
                error.message = "PRIVATE message /secret/path TOKEN-123"
                error.__cause__ = RuntimeError("PRIVATE cause /secret/path")
                error.__context__ = RuntimeError("TOKEN-123 context")
                stdout = io.StringIO()
                stderr = io.StringIO()
                with mock.patch(
                    "agent_review.cli.run_review", side_effect=error
                ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                    stderr
                ):
                    code = main(["quick", "--repo", "."])

                self.assertEqual(code, 7)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(
                    stderr.getvalue(),
                    f"agent-review: artifact gate failed; reason={reason}\n",
                )
                self.assertNotIn("PRIVATE", stderr.getvalue())
                self.assertNotIn("/secret/path", stderr.getvalue())
                self.assertNotIn("TOKEN-123", stderr.getvalue())

    def test_dynamic_unsafe_subclass_names_fall_back_to_public_base_reasons(
        self,
    ) -> None:
        def must_not_read_string(_error: BaseException) -> str:
            raise AssertionError("str(error) must not be read")

        def must_not_read_repr(_error: BaseException) -> str:
            raise AssertionError("repr(error) must not be read")

        unsafe_name = "PRIVATE\nTOKEN-123"
        unsafe_methods = {
            "__str__": must_not_read_string,
            "__repr__": must_not_read_repr,
        }
        cases = (
            (
                type(unsafe_name, (SnapshotError,), unsafe_methods)(),
                6,
                "SnapshotError",
            ),
            (
                type(
                    unsafe_name,
                    (UnsupportedScopedFileError,),
                    unsafe_methods,
                )(),
                6,
                "UnsupportedScopedFileError",
            ),
            (
                type(
                    unsafe_name,
                    (WorkingTreeChangedError,),
                    unsafe_methods,
                )(("status",)),
                6,
                "WorkingTreeChangedError",
            ),
            (
                type(
                    unsafe_name,
                    (ArtifactSafetyError,),
                    unsafe_methods,
                )(),
                6,
                "ArtifactSafetyError",
            ),
            (
                type(unsafe_name, (ArtifactError,), unsafe_methods)(),
                7,
                "ArtifactError",
            ),
        )

        for error, expected_exit, reason in cases:
            with self.subTest(base=error.__class__.__bases__[0].__name__):
                error.args = ("PRIVATE /secret/path TOKEN-123",)
                error.message = "PRIVATE message /secret/path TOKEN-123"
                error.__cause__ = RuntimeError("PRIVATE cause /secret/path")
                error.__context__ = RuntimeError("TOKEN-123 context")
                stderr = io.StringIO()
                with mock.patch(
                    "agent_review.cli.run_review", side_effect=error
                ), contextlib.redirect_stdout(
                    io.StringIO()
                ), contextlib.redirect_stderr(stderr):
                    code = main(["quick", "--repo", "."])

                prefix = (
                    "safety invariant failed"
                    if expected_exit == 6
                    else "artifact gate failed"
                )
                self.assertEqual(code, expected_exit)
                self.assertEqual(
                    stderr.getvalue(),
                    f"agent-review: {prefix}; reason={reason}\n",
                )
                self.assertNotIn("PRIVATE", stderr.getvalue())
                self.assertNotIn("/secret/path", stderr.getvalue())
                self.assertNotIn("TOKEN-123", stderr.getvalue())

    def test_working_tree_changed_components_are_rendered_only_for_safe_tuple(
        self,
    ) -> None:
        cases = (
            (("status",), ", changed=status"),
            (("staged", "unstaged"), ", changed=staged,unstaged"),
            (("unstaged", "untracked"), ", changed=unstaged,untracked"),
            ((), ""),
            (("unstaged", "staged"), ""),
            (("untracked", "unstaged"), ""),
            (("unstaged", "unstaged"), ""),
            (("private",), ""),
            (["unstaged"], ""),
            (None, ""),
        )

        for changed_components, suffix in cases:
            with self.subTest(
                value_type=type(changed_components).__name__, suffix=suffix
            ):
                error = WorkingTreeChangedError(("status",))
                error.changed_components = changed_components  # type: ignore[assignment]
                error.args = ("PRIVATE /secret/path TOKEN-123",)
                stderr = io.StringIO()
                with mock.patch(
                    "agent_review.cli.run_review", side_effect=error
                ), contextlib.redirect_stdout(
                    io.StringIO()
                ), contextlib.redirect_stderr(stderr):
                    code = main(["quick", "--repo", "."])

                self.assertEqual(code, 6)
                self.assertEqual(
                    stderr.getvalue(),
                    "agent-review: safety invariant failed; "
                    f"reason=WorkingTreeChangedError{suffix}\n",
                )

    def test_validation_failure_keeps_exact_legacy_output(self) -> None:
        error = ValidationFailedError("PRIVATE /secret/path TOKEN-123")
        stderr = io.StringIO()
        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 8)
        self.assertEqual(stderr.getvalue(), "agent-review: validation failed\n")

    def test_artifact_durability_and_render_errors_expose_only_safe_recovery_path(self) -> None:
        recovery_path = Path("recovery\n\t\x01artifact.json")
        durability_without_path = ArtifactDurabilityError("PRIVATE body")
        durability_with_path = ArtifactDurabilityError(
            "PRIVATE body", json_path=recovery_path
        )
        render = ArtifactRenderError(recovery_path)
        escaped_path = json.dumps(str(recovery_path), ensure_ascii=True)
        cases = (
            (
                durability_without_path,
                6,
                "agent-review: artifact durability could not be confirmed\n",
            ),
            (
                durability_with_path,
                6,
                "agent-review: artifact durability could not be confirmed; "
                f"recovery_json={escaped_path}\n",
            ),
            (
                render,
                7,
                "agent-review: artifact Markdown synchronization failed; "
                f"recovery_json={escaped_path}\n",
            ),
        )

        for error, expected_exit, expected_stderr in cases:
            with self.subTest(error=type(error).__name__, exit=expected_exit):
                error.__cause__ = RuntimeError("PRIVATE cause /secret/path")
                error.__context__ = RuntimeError("PRIVATE context /secret/path")
                stdout = io.StringIO()
                stderr = io.StringIO()
                with mock.patch(
                    "agent_review.cli.run_review", side_effect=error
                ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                    stderr
                ):
                    code = main(["quick", "--repo", "."])

                self.assertEqual(code, expected_exit)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), expected_stderr)
                self.assertEqual(len(stderr.getvalue().splitlines()), 1)
                self.assertNotIn("PRIVATE", stderr.getvalue())
                self.assertNotIn("/secret", stderr.getvalue())

    def test_unexpected_error_is_not_hidden(self) -> None:
        with mock.patch(
            "agent_review.cli.run_review", side_effect=RuntimeError("unexpected")
        ):
            with self.assertRaisesRegex(RuntimeError, "unexpected"):
                main(["quick", "--repo", "."])

    def test_verify_uses_artifact_directory_and_never_invokes_review(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_json = Path(directory) / "review.json"
            fake_store = mock.Mock()
            fake_store.record.return_value = ArtifactState(
                self._state().run, generation=2, status="OPEN"
            )
            stdout = io.StringIO()
            with mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ) as store_type, mock.patch(
                "agent_review.cli.run_review"
            ) as review, contextlib.redirect_stdout(stdout):
                code = main(
                    [
                        "verify",
                        str(run_json),
                        "AR-001",
                        "--verdict",
                        "INVALID",
                        "--evidence",
                        "Inspected source",
                        "--reasoning",
                        "Claim is not present",
                        "--action",
                        "NO_CHANGE",
                    ]
                )

        self.assertEqual(code, 0)
        review.assert_not_called()
        absolute = run_json.absolute()
        store_type.assert_called_once_with(absolute.parent, output_dir=absolute.parent)
        self.assertEqual(fake_store.record.call_args.args[:2], (absolute, "AR-001"))
        self.assertIs(fake_store.record.call_args.kwargs["verdict"], Verdict.INVALID)
        self.assertEqual(json.loads(stdout.getvalue())["generation"], 2)

    def test_finalize_fail_returns_8_after_store_records_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_json = Path(directory) / "review.json"
            fake_store = mock.Mock()
            fake_store.finalize.side_effect = ValidationFailedError("private")
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(
                    [
                        "finalize",
                        str(run_json),
                        "--validation-command",
                        "python3 -m unittest",
                        "--validation-result",
                        "FAIL",
                    ]
                )

        self.assertEqual(code, 8)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("validation failed", stderr.getvalue())
        fake_store.finalize.assert_called_once_with(
            run_json.absolute(),
            commands=["python3 -m unittest"],
            result="FAIL",
        )


class EntrypointTests(unittest.TestCase):
    def test_python_module_help_succeeds(self) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "agent_review", "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_script_help_succeeds_outside_repo(self) -> None:
        result = subprocess.run(
            [sys.executable, REPO_ROOT / "scripts" / "agent-review", "--help"],
            cwd="/tmp",
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)


class NeutralReviewerErrorTests(unittest.TestCase):
    def test_neutral_output_error_exits_five(self) -> None:
        from agent_review.reviewer import ReviewerOutputError

        with mock.patch(
            "agent_review.cli.run_review",
            side_effect=ReviewerOutputError("PRIVATE body"),
        ):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["quick", "--repo", "."])
        self.assertEqual(code, 5)
        self.assertNotIn("PRIVATE", stderr.getvalue())

    def test_neutral_executable_not_found_exits_four(self) -> None:
        from agent_review.reviewer import ReviewerExecutableNotFound

        with mock.patch(
            "agent_review.cli.run_review",
            side_effect=ReviewerExecutableNotFound("PRIVATE body"),
        ):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["quick", "--repo", "."])
        self.assertEqual(code, 4)
        self.assertNotIn("PRIVATE", stderr.getvalue())

    def test_neutral_capability_error_exits_four(self) -> None:
        from agent_review.reviewer import ReviewerCapabilityError

        with mock.patch(
            "agent_review.cli.run_review",
            side_effect=ReviewerCapabilityError("PRIVATE body"),
        ):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["quick", "--repo", "."])
        self.assertEqual(code, 4)
        self.assertNotIn("PRIVATE", stderr.getvalue())

    def test_neutral_authentication_error_exits_four(self) -> None:
        # This is the clause a Grok run is most likely to reach: Grok
        # authentication cannot be verified at preflight (there is no
        # machine-readable equivalent of `claude auth status --json`), so an
        # expired or revoked credential is only discovered at invocation
        # time, as a ReviewerAuthenticationError. It is also the least
        # tested clause of cli.main's except chain.
        from agent_review.reviewer import ReviewerAuthenticationError

        with mock.patch(
            "agent_review.cli.run_review",
            side_effect=ReviewerAuthenticationError("PRIVATE body"),
        ):
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main(["quick", "--repo", "."])
        self.assertEqual(code, 4)
        self.assertNotIn("PRIVATE", stderr.getvalue())

    def test_claude_errors_remain_subclasses(self) -> None:
        from agent_review.reviewer import (
            ClaudeAuthenticationError,
            ClaudeCapabilityError,
            ClaudeExecutableNotFound,
            ClaudeInvocationError,
            ClaudeOutputError,
            ReviewerAuthenticationError,
            ReviewerCapabilityError,
            ReviewerExecutableNotFound,
            ReviewerInvocationError,
            ReviewerOutputError,
        )

        self.assertTrue(issubclass(ClaudeOutputError, ReviewerOutputError))
        self.assertTrue(
            issubclass(ClaudeExecutableNotFound, ReviewerExecutableNotFound)
        )
        self.assertTrue(issubclass(ClaudeCapabilityError, ReviewerCapabilityError))
        self.assertTrue(
            issubclass(ClaudeAuthenticationError, ReviewerAuthenticationError)
        )
        self.assertTrue(issubclass(ClaudeInvocationError, ReviewerInvocationError))


class ReviewerSelectionTests(unittest.TestCase):
    def _captured_request(self, argv: list[str]):
        captured: dict[str, object] = {}

        def fake_run_review(request, notify=None):
            captured["request"] = request
            raise SystemExit(0)

        with mock.patch("agent_review.cli.run_review", fake_run_review):
            with self.assertRaises(SystemExit):
                main(argv)
        return captured["request"]

    def test_default_reviewer_is_claude(self) -> None:
        from agent_review.models import ReviewerBackend

        request = self._captured_request(["quick", "--repo", "."])
        self.assertIs(request.reviewer_backend, ReviewerBackend.CLAUDE)

    def test_explicit_claude_reviewer(self) -> None:
        from agent_review.models import ReviewerBackend

        request = self._captured_request(
            ["quick", "--repo", ".", "--reviewer", "claude"]
        )
        self.assertIs(request.reviewer_backend, ReviewerBackend.CLAUDE)

    def test_explicit_grok_reviewer(self) -> None:
        from agent_review.models import ReviewerBackend

        request = self._captured_request(
            ["quick", "--repo", ".", "--reviewer", "grok"]
        )
        self.assertIs(request.reviewer_backend, ReviewerBackend.GROK)

    def test_grok_reviewer_available_for_all_modes(self) -> None:
        from agent_review.models import ReviewerBackend

        for mode in ("quick", "milestone", "deep"):
            request = self._captured_request(
                [mode, "--repo", ".", "--reviewer", "grok"]
            )
            self.assertIs(request.reviewer_backend, ReviewerBackend.GROK)

    def test_unknown_reviewer_is_rejected(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                main(["quick", "--repo", ".", "--reviewer", "gemini"])
        self.assertEqual(raised.exception.code, 2)

    def test_auto_reviewer_is_rejected(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                main(["quick", "--repo", ".", "--reviewer", "auto"])
        self.assertEqual(raised.exception.code, 2)

    def test_verify_has_no_reviewer_flag(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                main(["verify", "run.json", "AR-001", "--reviewer", "grok"])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
