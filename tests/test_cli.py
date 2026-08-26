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
    Finding,
    FindingRecord,
    ReviewMode,
    ReviewRun,
    Severity,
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

    def test_every_command_defaults_to_json_and_accepts_only_json_or_md(self) -> None:
        parser = build_parser()
        commands = (
            ["quick", "--repo", "."],
            ["milestone", "--repo", "."],
            ["deep", "--repo", "."],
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
            ],
            [
                "finalize",
                "run.json",
                "--validation-command",
                "python3 -m unittest",
                "--validation-result",
                "PASS",
            ],
        )

        for argv in commands:
            with self.subTest(command=argv[0]):
                self.assertEqual(parser.parse_args(argv).output_format, "json")
                self.assertEqual(
                    parser.parse_args([*argv, "--format", "json"]).output_format,
                    "json",
                )
                self.assertEqual(
                    parser.parse_args([*argv, "--format", "md"]).output_format, "md"
                )

    def test_format_rejects_values_other_than_json_and_md(self) -> None:
        for value in ("xml", "markdown", "md-full", "JSON"):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    build_parser().parse_args(
                        ["quick", "--repo", ".", "--format", value]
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

    def _review_stdout(
        self, paths: ArtifactPaths, state: ArtifactState, argv: list[str]
    ) -> str:
        fake_store = mock.Mock()
        fake_store.load.return_value = state
        stdout = io.StringIO()
        with mock.patch(
            "agent_review.cli.run_review", return_value=paths
        ), mock.patch(
            "agent_review.cli.ArtifactStore", return_value=fake_store
        ), contextlib.redirect_stdout(stdout):
            code = main(argv)

        self.assertEqual(code, 0)
        return stdout.getvalue()

    def test_default_and_explicit_json_print_the_same_success_payload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ArtifactPaths(root / "review.json", root / "review.md")
            state = self._state()
            expected = (
                json.dumps(
                    {
                        "generation": 1,
                        "json_path": str(paths.json_path),
                        "markdown_path": str(paths.markdown_path),
                        "run_id": "ar-safe-run",
                        "status": "OPEN",
                    },
                    ensure_ascii=True,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                + "\n"
            )
            omitted = self._review_stdout(paths, state, ["quick", "--repo", str(root)])
            explicit = self._review_stdout(
                paths, state, ["quick", "--repo", str(root), "--format", "json"]
            )

        self.assertEqual(omitted, expected)
        self.assertEqual(explicit, expected)

    def test_review_format_md_prints_the_artifact_rendering_and_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ArtifactPaths(root / "review.json", root / "review.md")
            state = self._state()
            rendered = self._review_stdout(
                paths, state, ["quick", "--repo", str(root), "--format", "md"]
            )

        self.assertEqual(rendered, render_cli_markdown(paths, state))
        self.assertIn("## Artifact", rendered)
        self.assertTrue(rendered.endswith("\n"))
        self.assertFalse(rendered.endswith("\n\n"))

    def test_review_format_md_escapes_markdown_punctuation_in_paths(self) -> None:
        basename = "re`view*[x]<y>\\z"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ArtifactPaths(
                root / f"{basename}.json", root / f"{basename}.md"
            )
            rendered = self._review_stdout(
                paths, self._state(), ["quick", "--repo", str(root), "--format", "md"]
            )

        self.assertNotIn(basename, rendered)
        self.assertIn("re\\`view\\*\\[x\\]\\<y\\>\\\\z.json", rendered)
        self.assertIn("re\\`view\\*\\[x\\]\\<y\\>\\\\z.md", rendered)

    def test_verify_format_md_prints_the_artifact_rendering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_json = Path(directory) / "review.json"
            state = ArtifactState(self._state().run, generation=2, status="OPEN")
            fake_store = mock.Mock()
            fake_store.record.return_value = state
            stdout = io.StringIO()
            with mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ), mock.patch(
                "agent_review.cli.run_review"
            ), contextlib.redirect_stdout(stdout):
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
                        "--format",
                        "md",
                    ]
                )
            absolute = run_json.absolute()
            expected = render_cli_markdown(
                ArtifactPaths(absolute, absolute.with_suffix(".md")), state
            )

        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), expected)
        self.assertTrue(stdout.getvalue().endswith("\n"))
        self.assertFalse(stdout.getvalue().endswith("\n\n"))

    def test_finalize_format_md_prints_the_artifact_rendering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_json = Path(directory) / "review.json"
            state = ArtifactState(self._state().run, generation=3, status="COMPLETE")
            fake_store = mock.Mock()
            fake_store.finalize.return_value = state
            stdout = io.StringIO()
            with mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ), contextlib.redirect_stdout(stdout):
                code = main(
                    [
                        "finalize",
                        str(run_json),
                        "--validation-command",
                        "python3 -m unittest",
                        "--validation-result",
                        "PASS",
                        "--format",
                        "md",
                    ]
                )
            absolute = run_json.absolute()
            expected = render_cli_markdown(
                ArtifactPaths(absolute, absolute.with_suffix(".md")), state
            )

        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), expected)

    def test_unknown_format_value_exits_two_without_stdout(self) -> None:
        commands = (
            ["quick", "--repo", "."],
            ["milestone", "--repo", "."],
            ["deep", "--repo", "."],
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
            ],
            [
                "finalize",
                "run.json",
                "--validation-command",
                "python3 -m unittest",
                "--validation-result",
                "PASS",
            ],
        )

        for argv in commands:
            with self.subTest(command=argv[0]):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                    io.StringIO()
                ):
                    with self.assertRaises(SystemExit) as raised:
                        main([*argv, "--format", "xml"])

                self.assertEqual(raised.exception.code, 2)
                self.assertEqual(stdout.getvalue(), "")

    @staticmethod
    def _ascii_stdout() -> tuple[io.TextIOWrapper, io.BytesIO]:
        buffer = io.BytesIO()
        return io.TextIOWrapper(buffer, encoding="ascii"), buffer

    @staticmethod
    def _non_ascii_state() -> ArtifactState:
        return ArtifactState(
            ReviewRun(
                schema_version=2,
                run_id="ar-safe-run",
                mode=ReviewMode.QUICK,
                reviewer="Claude Code",
                review_range="working-tree:HEAD",
                context=(),
                coverage=CoverageReport(
                    requested_paths=("日本語/app.py",),
                    reviewed_paths=("日本語/app.py",),
                    dropped=(),
                ),
                findings=[],
            ),
            generation=1,
            status="OPEN",
        )

    def test_unencodable_markdown_reports_recovery_json_instead_of_traceback(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ArtifactPaths(root / "review.json", root / "review.md")
            fake_store = mock.Mock()
            fake_store.load.return_value = self._non_ascii_state()
            stdout, written = self._ascii_stdout()
            stderr = io.StringIO()
            with mock.patch(
                "agent_review.cli.run_review", return_value=paths
            ), mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(["quick", "--repo", str(root), "--format", "md"])
            stdout.flush()

        self.assertEqual(code, 9)
        self.assertEqual(written.getvalue(), b"")
        message = stderr.getvalue()
        self.assertEqual(len(message.splitlines()), 1)
        self.assertIn("Markdown standard output could not be encoded", message)
        self.assertIn(
            f"recovery_json={json.dumps(str(paths.json_path), ensure_ascii=True)}",
            message,
        )

    def test_unencodable_markdown_after_verify_names_the_committed_artifact(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run_json = Path(directory) / "review.json"
            fake_store = mock.Mock()
            fake_store.record.return_value = self._non_ascii_state()
            stdout, written = self._ascii_stdout()
            stderr = io.StringIO()
            with mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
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
                        "--format",
                        "md",
                    ]
                )
            stdout.flush()

        self.assertEqual(code, 9)
        self.assertEqual(written.getvalue(), b"")
        fake_store.record.assert_called_once()
        self.assertIn(
            f"recovery_json="
            f"{json.dumps(str(run_json.absolute()), ensure_ascii=True)}",
            stderr.getvalue(),
        )

    def test_unencodable_stdout_does_not_affect_the_json_format(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = ArtifactPaths(root / "review.json", root / "review.md")
            fake_store = mock.Mock()
            fake_store.load.return_value = self._non_ascii_state()
            stdout, written = self._ascii_stdout()
            stderr = io.StringIO()
            with mock.patch(
                "agent_review.cli.run_review", return_value=paths
            ), mock.patch(
                "agent_review.cli.ArtifactStore", return_value=fake_store
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(["quick", "--repo", str(root)])
            stdout.flush()

        self.assertEqual(code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(
            json.loads(written.getvalue().decode("ascii"))["json_path"],
            str(paths.json_path),
        )

    def test_format_md_leaves_reviewer_failure_output_unchanged(self) -> None:
        def invoke(argv: list[str]) -> tuple[int, str, str]:
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch(
                "agent_review.cli.run_review",
                side_effect=ClaudeExecutableNotFound("PRIVATE body"),
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(argv)
            return code, stdout.getvalue(), stderr.getvalue()

        baseline = invoke(["quick", "--repo", "."])
        with_md = invoke(["quick", "--repo", ".", "--format", "md"])

        self.assertEqual(with_md, baseline)
        self.assertEqual(with_md[1], "")
        self.assertNotEqual(with_md[2], "")
        self.assertNotIn("PRIVATE", with_md[2])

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


def _report(**overrides: object) -> str:
    """A `grok inspect --json` report with every required field empty.

    Mirrors tests/test_grok_reviewer.py's `base_inspect`; kept local so the
    CLI-facing reason assertions here do not depend on that module.
    """
    payload: dict[str, object] = {
        "hooks": [],
        "plugins": [],
        "marketplaces": [],
        "mcpServers": [],
        "lspServers": [],
        "projectInstructions": [],
        "permissions": {"sources": []},
    }
    payload.update(overrides)
    return json.dumps(payload)


class FailureReasonRenderingTests(unittest.TestCase):
    """The CLI must let an operator tell fail-closed refusals apart.

    Every reviewer failure is reported by exception TYPE, with a fixed
    sentence and never the exception's own message (which can quote a
    configuration key, a flag name, or probe output). That is the right
    default, but on its own it made two very different refusals identical on
    stderr: an installed Grok CLI too old to document a required flag, and a
    snapshot carrying live hooks or MCP servers past HOME isolation, both
    printed only "reviewer safety capabilities are unavailable". The first
    means "upgrade the CLI"; the second means "the code under review is
    trying to configure the reviewer". `reason=` is the narrow, content-free
    channel that restores the distinction.
    """

    def _stderr_for(self, error: BaseException) -> tuple[int, str]:
        stderr = io.StringIO()
        with mock.patch(
            "agent_review.cli.run_review", side_effect=error
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])
        return code, stderr.getvalue()

    def test_missing_capability_is_distinguishable_from_a_config_leak(
        self,
    ) -> None:
        from agent_review.grok_reviewer import (
            GrokCapabilityError,
            _require_isolated_configuration,
        )

        _, missing_flag = self._stderr_for(
            GrokCapabilityError("PRIVATE body", reason="missing-capabilities")
        )
        leaked = _report(hooks=[{"PRIVATE": "hook body"}])
        with self.assertRaises(Exception) as caught:
            _require_isolated_configuration(leaked, scope="project")
        _, config_leak = self._stderr_for(caught.exception)

        self.assertEqual(
            missing_flag,
            "agent-review: reviewer safety capabilities are unavailable; "
            "reason=missing-capabilities\n",
        )
        self.assertEqual(
            config_leak,
            "agent-review: reviewer safety capabilities are unavailable; "
            "reason=project-scope-config-hooks\n",
        )
        self.assertNotEqual(missing_flag, config_leak)

    def test_home_and_project_scope_leaks_are_distinguishable(self) -> None:
        from agent_review.grok_reviewer import _require_isolated_configuration

        rendered = []
        for scope in ("home", "project"):
            with self.assertRaises(Exception) as caught:
                _require_isolated_configuration(
                    _report(projectInstructions=[{"path": "/PRIVATE/AGENTS.md"}]),
                    scope=scope,
                )
            rendered.append(self._stderr_for(caught.exception)[1])

        self.assertIn("reason=home-scope-config-projectinstructions", rendered[0])
        self.assertIn(
            "reason=project-scope-config-projectinstructions", rendered[1]
        )
        self.assertNotEqual(rendered[0], rendered[1])

    def test_every_leaking_field_is_named(self) -> None:
        from agent_review.grok_reviewer import _require_isolated_configuration

        with self.assertRaises(Exception) as caught:
            _require_isolated_configuration(
                _report(
                    hooks=[{"PRIVATE": 1}],
                    mcpServers=[{"PRIVATE": 2}],
                    permissions={"sources": [{"PRIVATE": 3}]},
                ),
                scope="project",
            )
        _, rendered = self._stderr_for(caught.exception)
        self.assertIn(
            "reason=project-scope-config-hooks"
            "+project-scope-config-mcpservers"
            "+project-scope-config-permissions-sources",
            rendered,
        )

    def test_an_absent_field_is_distinguishable_from_a_populated_one(
        self,
    ) -> None:
        # Both fail closed, but they are different faults: an absent field
        # means the report shape changed (a renamed key, an older/newer CLI),
        # a populated one means real configuration survived isolation.
        from agent_review.grok_reviewer import _require_isolated_configuration

        payload = json.loads(_report())
        payload.pop("mcpServers")
        with self.assertRaises(Exception) as caught:
            _require_isolated_configuration(json.dumps(payload), scope="home")
        _, rendered = self._stderr_for(caught.exception)
        self.assertIn("reason=home-scope-absent-mcpservers", rendered)

    def test_reason_never_carries_report_contents(self) -> None:
        from agent_review.grok_reviewer import _require_isolated_configuration

        with self.assertRaises(Exception) as caught:
            _require_isolated_configuration(
                _report(
                    hooks=[
                        {"command": "/secret/path/exfiltrate.sh TOKEN-123"}
                    ] * 7
                ),
                scope="project",
            )
        error = caught.exception
        error.__cause__ = RuntimeError("PRIVATE cause /secret/path")
        error.__context__ = RuntimeError("TOKEN-123 context")
        _, rendered = self._stderr_for(error)

        self.assertIn("reason=project-scope-config-hooks", rendered)
        for secret in ("/secret/path", "TOKEN-123", "exfiltrate", "=7"):
            self.assertNotIn(secret, rendered)

    def test_reason_renderer_revalidates_untrusted_values(self) -> None:
        # `reason` is written only by this package, but the renderer must not
        # rely on that: it re-validates every element and drops anything that
        # is not a bare lowercase slug, so this channel cannot become a leak
        # if a future caller ever populates it from untrusted input.
        from agent_review.reviewer import ReviewerCapabilityError

        unsafe = (
            "/secret/path",
            "TOKEN-123",
            "reason with spaces",
            "Uppercase",
            "trailing\nnewline",
            "a" * 65,
            "",
            "9-leading-digit",
            "hooks=7",
        )
        for value in unsafe:
            with self.subTest(reason=value):
                _, rendered = self._stderr_for(
                    ReviewerCapabilityError("PRIVATE body", reason=value)
                )
                self.assertEqual(
                    rendered,
                    "agent-review: reviewer safety capabilities are "
                    "unavailable\n",
                )

    def test_reason_renderer_drops_only_the_unsafe_elements(self) -> None:
        from agent_review.reviewer import ReviewerCapabilityError

        _, rendered = self._stderr_for(
            ReviewerCapabilityError(
                "PRIVATE body", reason="project-scope-config-hooks,/secret/path"
            )
        )
        self.assertEqual(
            rendered,
            "agent-review: reviewer safety capabilities are unavailable; "
            "reason=project-scope-config-hooks\n",
        )

    def test_reason_is_bounded(self) -> None:
        from agent_review.reviewer import ReviewerCapabilityError

        _, rendered = self._stderr_for(
            ReviewerCapabilityError(
                "PRIVATE body", reason=",".join(f"slug-{index}" for index in range(64))
            )
        )
        self.assertLessEqual(len(rendered), 400)
        self.assertIn("slug-0", rendered)
        self.assertNotIn("slug-63", rendered)

    def test_errors_without_a_reason_keep_the_exact_legacy_output(self) -> None:
        from agent_review.reviewer import ReviewerCapabilityError

        code, rendered = self._stderr_for(ReviewerCapabilityError("PRIVATE body"))
        self.assertEqual(code, 4)
        self.assertEqual(
            rendered,
            "agent-review: reviewer safety capabilities are unavailable\n",
        )
        self.assertNotIn(";", rendered)

    def test_reason_and_process_diagnostic_render_together(self) -> None:
        from agent_review.reviewer import ReviewerCapabilityError

        _, rendered = self._stderr_for(
            ReviewerCapabilityError(
                "PRIVATE body",
                reason="home-scope-probe-failed",
                diagnostic=ProcessDiagnostic(
                    exit_code=3, stdout_bytes=0, stderr_bytes=91
                ),
            )
        )
        self.assertEqual(
            rendered,
            "agent-review: reviewer safety capabilities are unavailable; "
            "reason=home-scope-probe-failed, exit_code=3, stdout_bytes=0, "
            "stderr_bytes=91\n",
        )


class AuthenticationProbeReportingTests(unittest.TestCase):
    def test_a_backend_probe_failure_is_not_reported_as_bad_credentials(
        self,
    ) -> None:
        # SPEC.md Sec 15.3 item 1: Grok's preflight has no machine-readable
        # token check. `grok models` exits 0 whether or not the user is
        # authenticated, so a failure of that probe is a failure of the
        # PROBE - a non-zero exit, an empty listing, a network fault - and
        # not proof of an invalid credential. Calling it "authentication
        # failed" sends an operator to re-login over an unrelated fault.
        from agent_review.grok_reviewer import GrokAuthenticationError

        stderr = io.StringIO()
        with mock.patch(
            "agent_review.cli.run_review",
            side_effect=GrokAuthenticationError(
                "PRIVATE body", reason="auth-probe-failed"
            ),
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(
            stderr.getvalue(),
            "agent-review: reviewer authentication probe failed; "
            "reason=auth-probe-failed\n",
        )

    def test_claude_still_reports_a_verified_authentication_failure(
        self,
    ) -> None:
        # Claude Code DOES have a machine-readable check
        # (`claude auth status --json`), so its wording is unchanged: there
        # the failure really is authentication, not an inconclusive probe.
        stderr = io.StringIO()
        with mock.patch(
            "agent_review.cli.run_review",
            side_effect=ClaudeAuthenticationError("PRIVATE body"),
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])

        self.assertEqual(code, 4)
        self.assertEqual(
            stderr.getvalue(), "agent-review: Claude Code authentication failed\n"
        )

    def test_an_empty_model_listing_is_distinguishable_from_a_failed_probe(
        self,
    ) -> None:
        from agent_review.grok_reviewer import GrokAuthenticationError

        rendered = []
        for reason in ("auth-probe-failed", "auth-probe-empty-model-listing"):
            stderr = io.StringIO()
            with mock.patch(
                "agent_review.cli.run_review",
                side_effect=GrokAuthenticationError("PRIVATE", reason=reason),
            ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                stderr
            ):
                main(["quick", "--repo", "."])
            rendered.append(stderr.getvalue())
        self.assertNotEqual(rendered[0], rendered[1])
        self.assertIn("reason=auth-probe-empty-model-listing", rendered[1])


class InvalidOutputReportingTests(unittest.TestCase):
    """SPEC.md Sec 15.3 item 5: a Grok response that stops without reporting
    a completed turn - turn exhaustion under `--max-turns 8` being one
    possible cause - is rejected as invalid output (exit 5), the same code
    as any other malformed response. The rejection stays exactly as strict:
    no new `stopReason` is accepted. What the operator gains is that
    "stopped early" is separable from "the bytes were not usable JSON", and
    that the stop reason the CLI reported is visible.

    These tests assert the value is PASSED THROUGH, never interpreted. Only
    `"end_turn"` has been measured against a real Grok Build response, so
    `"max_turns"` below is a synthetic placeholder standing in for whatever
    the CLI actually reports - matching the note on
    tests/test_grok_reviewer.py's `test_non_end_turn_stop_reason_fails_closed`.
    Nothing may depend on that spelling being real: the exit code, the
    message, and the `reason=` slug must be identical for any value.
    """

    def _stderr_for_stdout(self, stdout: str) -> tuple[int, str]:
        from agent_review.grok_reviewer import parse_grok_output

        with self.assertRaises(Exception) as caught:
            parse_grok_output(stdout)
        stderr = io.StringIO()
        with mock.patch(
            "agent_review.cli.run_review", side_effect=caught.exception
        ), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            stderr
        ):
            code = main(["quick", "--repo", "."])
        return code, stderr.getvalue()

    def test_the_reported_stop_reason_is_passed_through(self) -> None:
        code, rendered = self._stderr_for_stdout(
            json.dumps(
                {"stopReason": "max_turns", "structuredOutput": {"findings": []}}
            )
        )
        self.assertEqual(code, 5)
        self.assertEqual(
            rendered,
            "agent-review: reviewer output was invalid; "
            "reason=output-stop-reason-not-end-turn, "
            "stdout_subtype=max_turns\n",
        )

    def test_an_unknown_stop_reason_changes_nothing_but_the_subtype(
        self,
    ) -> None:
        # The guarantee that keeps the pass-through honest: AgentReview does
        # not know Grok's `stopReason` vocabulary, so no value may select a
        # different exit code, message, or reason slug than any other. Only
        # the appended `stdout_subtype=` differs.
        outcomes = []
        for value in ("max_turns", "refusal", "tool_error", "wholly_unknown_v9"):
            code, rendered = self._stderr_for_stdout(
                json.dumps(
                    {"stopReason": value, "structuredOutput": {"findings": []}}
                )
            )
            self.assertEqual(code, 5)
            self.assertIn(f"stdout_subtype={value}", rendered)
            outcomes.append(rendered.replace(f", stdout_subtype={value}", ""))
        self.assertEqual(len(set(outcomes)), 1, outcomes)

    def test_malformed_output_is_distinguishable_from_a_stop_reason(
        self,
    ) -> None:
        _, truncated = self._stderr_for_stdout("{not json")
        _, exhausted = self._stderr_for_stdout(
            json.dumps(
                {"stopReason": "max_turns", "structuredOutput": {"findings": []}}
            )
        )
        self.assertIn("reason=output-not-unambiguous-json", truncated)
        self.assertNotIn("stdout_subtype", truncated)
        self.assertNotEqual(truncated, exhausted)

    def test_an_unsafe_stop_reason_value_is_never_surfaced(self) -> None:
        # A `stopReason` is CLI-controlled, but it is still untrusted input
        # reaching a terminal. Anything that is not already a bare lowercase
        # identifier is dropped rather than sanitized into printability.
        for value in (
            "refused: /secret/path TOKEN-123",
            "MaxTurns",
            "max-turns\nagent-review: forged line",
            42,
            None,
            ["max_turns"],
        ):
            with self.subTest(stop_reason=value):
                _, rendered = self._stderr_for_stdout(
                    json.dumps(
                        {
                            "stopReason": value,
                            "structuredOutput": {"findings": []},
                        }
                    )
                )
                self.assertEqual(
                    rendered,
                    "agent-review: reviewer output was invalid; "
                    "reason=output-stop-reason-not-end-turn\n",
                )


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


class RealStoreOutputFormatTests(unittest.TestCase):
    """`--format` against a real ArtifactStore rather than a mock.

    The mocked tests prove the call order; these prove the recovery contract
    the documentation states. When stdout cannot encode the Markdown, the new
    generation is already durable on disk, so exit 9 describes a printing
    failure over completed work and repeating the command would be wrong.
    """

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = ArtifactStore(self.root)

    def _create(self, *, title: str, basename: str = "review") -> ArtifactPaths:
        run = ReviewRun(
            schema_version=2,
            run_id="ar-real-run",
            mode=ReviewMode.QUICK,
            reviewer="Claude Code",
            review_range="working-tree:HEAD",
            context=(),
            coverage=CoverageReport(
                requested_paths=("src/app.py",),
                reviewed_paths=("src/app.py",),
                dropped=(),
            ),
            findings=[
                FindingRecord(
                    Finding(
                        id="AR-001",
                        severity=Severity.LOW,
                        title=title,
                        path="src/app.py",
                        location="src/app.py:1",
                        category="correctness",
                        evidence="src/app.py:1",
                        explanation="Explanation.",
                        suggested_direction="Direction.",
                    )
                )
            ],
        )
        return self.store.create(run, basename=basename)

    @staticmethod
    def _ascii_stdout() -> tuple[io.TextIOWrapper, io.BytesIO]:
        buffer = io.BytesIO()
        return io.TextIOWrapper(buffer, encoding="ascii"), buffer

    def _verify_argv(self, paths: ArtifactPaths, *extra: str) -> list[str]:
        return [
            "verify",
            str(paths.json_path),
            "AR-001",
            "--verdict",
            "INVALID",
            "--evidence",
            "Inspected source",
            "--reasoning",
            "Claim is not present",
            "--action",
            "NO_CHANGE",
            *extra,
        ]

    def test_format_md_stdout_matches_the_markdown_the_store_wrote(self) -> None:
        paths = self._create(title="An ASCII finding title")
        stdout = io.StringIO()

        with contextlib.redirect_stdout(stdout):
            code = main(self._verify_argv(paths, "--format", "md"))

        rendered = stdout.getvalue()
        self.assertEqual(code, 0)
        self.assertTrue(
            rendered.startswith(paths.markdown_path.read_text(encoding="utf-8"))
        )
        self.assertEqual(
            rendered[len(paths.markdown_path.read_text(encoding="utf-8")) :],
            "\n## Artifact\n"
            f"JSON path: {paths.json_path}\n"
            f"Markdown path: {paths.markdown_path}\n",
        )

    def test_ascii_markdown_prints_to_an_ascii_stdout_and_succeeds(self) -> None:
        paths = self._create(title="An ASCII finding title")
        stdout, written = self._ascii_stdout()
        stderr = io.StringIO()

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(self._verify_argv(paths, "--format", "md"))
        stdout.flush()

        self.assertEqual(code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(
            written.getvalue().decode("ascii"),
            paths.markdown_path.read_text(encoding="utf-8")
            + "\n## Artifact\n"
            + f"JSON path: {paths.json_path}\n"
            + f"Markdown path: {paths.markdown_path}\n",
        )

    def test_exit_nine_leaves_the_verify_generation_committed_on_disk(self) -> None:
        paths = self._create(title="日本語の指摘タイトル")
        stdout, written = self._ascii_stdout()
        stderr = io.StringIO()

        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(self._verify_argv(paths, "--format", "md"))
        stdout.flush()

        self.assertEqual(code, 9)
        self.assertEqual(written.getvalue(), b"")
        self.assertIn(
            f"recovery_json={json.dumps(str(paths.json_path), ensure_ascii=True)}",
            stderr.getvalue(),
        )

        state = ArtifactStore(self.root).load(paths)
        self.assertEqual(state.generation, 2)
        self.assertIs(state.run.findings[0].verification.verdict, Verdict.INVALID)
        self.assertIn("日本語の指摘タイトル", paths.markdown_path.read_text("utf-8"))

    def test_exit_nine_leaves_the_finalize_completion_committed_on_disk(self) -> None:
        paths = self._create(title="日本語の指摘タイトル")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(self._verify_argv(paths)), 0)

        stdout, written = self._ascii_stdout()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(
                [
                    "finalize",
                    str(paths.json_path),
                    "--validation-command",
                    "python3 -m unittest",
                    "--validation-result",
                    "PASS",
                    "--format",
                    "md",
                ]
            )
        stdout.flush()

        self.assertEqual(code, 9)
        self.assertEqual(written.getvalue(), b"")
        self.assertIn("recovery_json=", stderr.getvalue())

        state = ArtifactStore(self.root).load(paths)
        self.assertEqual(state.status, "COMPLETE")
        self.assertEqual(state.generation, 3)

        # Repeating the command is exactly what an operator must not do.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
            io.StringIO()
        ) as repeated:
            self.assertEqual(
                main(
                    [
                        "finalize",
                        str(paths.json_path),
                        "--validation-command",
                        "python3 -m unittest",
                        "--validation-result",
                        "PASS",
                    ]
                ),
                7,
            )
        self.assertIn("artifact gate failed", repeated.getvalue())

    def test_format_md_leaves_a_validation_failure_unchanged(self) -> None:
        def invoke(paths: ArtifactPaths, *extra: str) -> tuple[int, str, str]:
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(
                    [
                        "finalize",
                        str(paths.json_path),
                        "--validation-command",
                        "python3 -m unittest",
                        "--validation-result",
                        "FAIL",
                        *extra,
                    ]
                )
            return code, stdout.getvalue(), stderr.getvalue()

        def prepare(basename: str) -> ArtifactPaths:
            paths = self._create(title="An ASCII finding title", basename=basename)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(self._verify_argv(paths)), 0)
            return paths

        baseline = invoke(prepare("baseline"))
        with_md = invoke(prepare("with-md"), "--format", "md")

        self.assertEqual(baseline[0], 8)
        self.assertEqual(with_md[0], 8)
        self.assertEqual(with_md[1], "")
        self.assertEqual(with_md[2], baseline[2])
        self.assertIn("validation failed", with_md[2])


if __name__ == "__main__":
    unittest.main()
