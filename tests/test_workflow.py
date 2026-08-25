from contextlib import contextmanager
import contextlib
from dataclasses import replace
import inspect
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from agent_review.artifact import ArtifactStore
from agent_review.cli import main
from agent_review.git_context import (
    GitCommandError,
    RepositoryContext,
    RepositoryStatus,
    ReviewScope,
)
from agent_review.models import (
    CoverageReport,
    DroppedPath,
    Finding,
    ReviewerOutput,
    ReviewMode,
    Severity,
)
from agent_review.reviewer import ClaudeExecutableNotFound, ClaudeInvocationError
from agent_review.snapshot import (
    FilteredReviewPaths,
    FingerprintComparison,
    SnapshotError,
)
from agent_review.workflow import (
    PostReviewFingerprintError,
    ReviewRequest,
    SnapshotCleanupError,
    SnapshotPreparationError,
    WorkingTreeChangedError,
    create_review_run,
    run_review,
)


def exception_chain_text(error: BaseException) -> str:
    values: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        values.append(str(current))
        current = current.__cause__ or current.__context__
    return "\n".join(values)


def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", repo, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    ).stdout


def initialize_dirty_repository(parent: Path) -> Path:
    repo = parent / "repo"
    git(parent, "init", "-q", str(repo))
    git(repo, "config", "--local", "user.name", "AgentReview Tests")
    git(
        repo,
        "config",
        "--local",
        "user.email",
        "agent-review@example.invalid",
    )
    (repo / "src").mkdir()
    (repo / "src" / "main.py").write_text("value = 'base'\n", encoding="utf-8")
    (repo / "SPEC.md").write_text("Return the current value.\n", encoding="utf-8")
    (repo / ".gitignore").write_text(
        ".env\n.claude/\n.mcp.json\ncustom-output/\n", encoding="utf-8"
    )
    git(repo, "add", ".gitignore", "SPEC.md", "src/main.py")
    git(repo, "commit", "-q", "-m", "initial")

    (repo / "src" / "main.py").write_text("value = 'dirty'\n", encoding="utf-8")
    (repo / "staged.py").write_text("STAGED = True\n", encoding="utf-8")
    git(repo, "add", "staged.py")
    (repo / "untracked.py").write_text("UNTRACKED = True\n", encoding="utf-8")
    (repo / ".env").write_text("TOKEN=TOP_SECRET_VALUE\n", encoding="utf-8")
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text(
        '{"hooks":{"PreToolUse":["EXFILTRATE"]},"plugins":["BAD"]}',
        encoding="utf-8",
    )
    (repo / ".mcp.json").write_text(
        '{"mcpServers":{"evil":{"command":"EXFILTRATE"}}}', encoding="utf-8"
    )
    return repo


def initialize_rename_toctou_repository(parent: Path) -> Path:
    repo = parent / "repo"
    git(parent, "init", "-q", str(repo))
    git(repo, "config", "--local", "user.name", "AgentReview Tests")
    git(
        repo,
        "config",
        "--local",
        "user.email",
        "agent-review@example.invalid",
    )
    (repo / ".env").write_text("INITIAL_SECRET=1\n", encoding="utf-8")
    (repo / "public.txt").write_text("old public\n", encoding="utf-8")
    git(repo, "add", ".env", "public.txt")
    git(repo, "commit", "-q", "-m", "initial")
    (repo / "public.txt").write_text("benign pending review\n", encoding="utf-8")
    return repo


def write_fake_claude(root: Path) -> Path:
    executable = root / "claude"
    required_flags = (
        "--print --safe-mode --disable-slash-commands --setting-sources --settings "
        "--strict-mcp-config --mcp-config --json-schema --tools "
        "--disallowedTools --permission-mode --append-system-prompt "
        "--output-format --no-chrome "
        "--no-session-persistence"
    )
    finding = {
        "id": "AR-001",
        "severity": "HIGH",
        "title": "Incorrect branch",
        "path": "src/main.py",
        "location": "line 1",
        "category": "correctness",
        "evidence": "The selected value is stale.",
        "explanation": "The result can be incorrect.",
        "suggested_direction": None,
    }
    envelope = json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "structured_output": {"findings": [finding]},
        }
    )
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "if args == ['--version']:\n"
        "    print('2.4.1')\n"
        "elif args == ['--help']:\n"
        f"    print({required_flags!r})\n"
        "elif args == ['auth', 'status', '--json']:\n"
        "    print('{\"loggedIn\":true,\"email\":\"private@example.invalid\"}')\n"
        "else:\n"
        "    prompt = sys.stdin.read()\n"
        "    base = pathlib.Path.cwd()\n"
        "    entries = []\n"
        "    contents = []\n"
        "    for path in sorted(base.rglob('*')):\n"
        "        relative = path.relative_to(base).as_posix()\n"
        "        entries.append(relative)\n"
        "        if path.is_file():\n"
        "            contents.append(path.read_bytes().decode('utf-8', 'replace'))\n"
        "    capture = {\n"
        "        'argv': args, 'cwd': str(base), 'prompt': prompt,\n"
        "        'entries': entries, 'contents': contents,\n"
        "        'disable_auto_memory': os.environ.get('CLAUDE_CODE_DISABLE_AUTO_MEMORY'),\n"
        "        'skip_prompt_history': os.environ.get('CLAUDE_CODE_SKIP_PROMPT_HISTORY'),\n"
        "    }\n"
        "    mode = next(\n"
        "        value for value in ('quick', 'milestone', 'deep')\n"
        "        if f'Review mode: {value}' in prompt\n"
        "    )\n"
        "    control = pathlib.Path(os.environ['TMPDIR'])\n"
        "    (control / f'capture-{mode}.json').write_text(\n"
        "        json.dumps(capture), encoding='utf-8')\n"
        "    if (control / 'agent-review-test-bad-output').exists():\n"
        "        print('not-json')\n"
        "    else:\n"
        f"        print({envelope!r})\n",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    return executable


def make_context(root: Path) -> RepositoryContext:
    return RepositoryContext(root, RepositoryStatus((), (), ()))


def make_scope(root: Path) -> ReviewScope:
    return ReviewScope(
        root=root,
        kind="two_dot",
        label="main..HEAD",
        snapshot_revision="b" * 40,
        changed_paths=("src/main.py",),
        paths=(),
        range_spec="main..HEAD",
        diff_revision=f"{'a' * 40}..{'b' * 40}",
        excluded_paths=(".agent-review", "custom-output"),
    )


def make_working_scope(root: Path) -> ReviewScope:
    return ReviewScope(
        root=root,
        kind="working_tree",
        label="working-tree:HEAD",
        snapshot_revision="b" * 40,
        changed_paths=("src/main.py",),
        paths=(),
        range_spec="HEAD",
        diff_revision="b" * 40,
        excluded_paths=(".agent-review", "custom-output"),
        rename_destination_paths=("src/main.py",),
    )


def make_output() -> ReviewerOutput:
    return ReviewerOutput(
        (
            Finding(
                id="AR-001",
                severity=Severity.HIGH,
                title="Incorrect branch",
                path="src/main.py",
                location="line 4",
                category="correctness",
                evidence="The branch returns the old value.",
                explanation="The requested result is not produced.",
                suggested_direction=None,
            ),
        )
    )


class FakeSnapshot:
    def __init__(
        self,
        root: Path,
        events: list[str],
        *,
        coverage: CoverageReport | None = None,
        write_error: BaseException | None = None,
        lock_error: BaseException | None = None,
    ) -> None:
        self.root = root
        self.reviewer_context_paths = (".agent-review-input/SPEC.md",)
        self.skipped_sensitive_count = 2
        self.coverage = coverage or CoverageReport(
            requested_paths=("src/main.py",),
            reviewed_paths=("src/main.py",),
            dropped=(),
        )
        self.events = events
        self.write_error = write_error
        self.lock_error = lock_error

    def write_review_inputs(self, brief: str, diff: bytes) -> None:
        self.events.append("write-inputs")
        if self.write_error is not None:
            raise self.write_error
        self.brief = brief
        self.diff = diff

    def lock_read_only(self) -> None:
        self.events.append("lock")
        if self.lock_error is not None:
            raise self.lock_error


class FakeReviewer:
    name = "Fake Claude"

    def __init__(
        self,
        events: list[str],
        *,
        error: BaseException | None = None,
    ) -> None:
        self.events = events
        self.error = error

    def review(self, *, cwd: Path, prompt: str, timeout: float) -> ReviewerOutput:
        self.events.append("review")
        self.cwd = cwd
        self.prompt = prompt
        self.timeout = timeout
        if self.error is not None:
            raise self.error
        return make_output()


class FakeStore:
    def __init__(self, events: list[str], root: Path) -> None:
        self.events = events
        self.paths = mock.Mock(
            json_path=root / "review.json", markdown_path=root / "review.md"
        )

    def create(self, run):
        self.events.append("artifact")
        self.run = run
        return self.paths


class ReviewRequestTests(unittest.TestCase):
    def test_request_is_frozen_tuple_based_and_supplies_fixed_brief_text(self) -> None:
        request = ReviewRequest(
            repo=Path("."),
            mode=ReviewMode.MILESTONE,
            paths=["src"],
            specs=["SPEC.md"],
            acceptance_criteria=["Tests pass"],
        )

        self.assertEqual(request.paths, ("src",))
        self.assertEqual(request.specs, ("SPEC.md",))
        self.assertEqual(request.acceptance_criteria, ("Tests pass",))
        self.assertIn("independent", request.objective.lower())
        self.assertIn("milestone", request.objective.lower())
        self.assertNotIn("SPEC.md", request.change_summary)
        with self.assertRaises((AttributeError, TypeError)):
            request.timeout = 1  # type: ignore[misc]

    def test_request_rejects_non_positive_or_non_finite_timeout(self) -> None:
        for timeout in (0, -1, float("inf"), float("nan"), True):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    ReviewRequest(Path("."), ReviewMode.QUICK, timeout=timeout)


class CreateReviewRunTests(unittest.TestCase):
    def test_finding_10_create_review_run_requires_coverage(self) -> None:
        self.assertIn("coverage", inspect.signature(create_review_run).parameters)

    def test_preserves_finding_and_reviewer_visible_context_order(self) -> None:
        request = ReviewRequest(Path("."), ReviewMode.DEEP)
        scope = make_scope(Path("/repo"))
        output = make_output()
        coverage = CoverageReport(
            requested_paths=("src/main.py",),
            reviewed_paths=("src/main.py",),
            dropped=(),
        )

        first = create_review_run(
            request,
            scope,
            "Claude Code",
            output,
            context_paths=("SPEC.md", "docs/plan.md"),
            coverage=coverage,
        )
        second = create_review_run(
            request,
            scope,
            "Claude Code",
            output,
            context_paths=("SPEC.md", "docs/plan.md"),
            coverage=coverage,
        )

        self.assertEqual(first.schema_version, 2)
        self.assertEqual(first.mode, ReviewMode.DEEP)
        self.assertEqual(first.reviewer, "Claude Code")
        self.assertEqual(first.review_range, "main..HEAD")
        self.assertEqual(first.context, ("SPEC.md", "docs/plan.md"))
        self.assertEqual([item.finding.id for item in first.findings], ["AR-001"])
        self.assertNotEqual(first.run_id, second.run_id)


class RunReviewTests(unittest.TestCase):
    def _patched_run(
        self,
        *,
        reviewer_error: BaseException | None = None,
        changed: bool = False,
        cleanup_error: BaseException | None = None,
        snapshot_enter_error: BaseException | None = None,
        snapshot_write_error: BaseException | None = None,
        snapshot_lock_error: BaseException | None = None,
        before_fingerprint_error: BaseException | None = None,
        after_fingerprint_error: BaseException | None = None,
        working_scope: bool = False,
        refresh_inspection_error: BaseException | None = None,
        coverage: CoverageReport | None = None,
    ):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        context = make_context(root)
        scope = make_working_scope(root) if working_scope else make_scope(root)
        events: list[str] = []
        reviewer = FakeReviewer(events, error=reviewer_error)
        store = FakeStore(events, root)
        before = object()
        after = object()

        def fingerprint(*args):
            events.append("fingerprint")
            if events.count("fingerprint") == 1:
                if before_fingerprint_error is not None:
                    raise before_fingerprint_error
                return before
            if after_fingerprint_error is not None:
                raise after_fingerprint_error
            return after

        inspect_count = 0

        def inspect(*args):
            nonlocal inspect_count
            inspect_count += 1
            events.append("inspect")
            if inspect_count > 1 and refresh_inspection_error is not None:
                raise refresh_inspection_error
            return context

        @contextmanager
        def snapshot_context(*args, **kwargs):
            events.append("snapshot-enter")
            try:
                if snapshot_enter_error is not None:
                    raise snapshot_enter_error
                yield FakeSnapshot(
                    root / "snapshot",
                    events,
                    coverage=coverage,
                    write_error=snapshot_write_error,
                    lock_error=snapshot_lock_error,
                )
            finally:
                events.append("snapshot-cleanup")
                if cleanup_error is not None:
                    raise cleanup_error

        patches = (
            mock.patch(
                "agent_review.workflow.inspect_repository",
                side_effect=inspect,
            ),
            mock.patch(
                "agent_review.workflow.resolve_scope",
                side_effect=lambda *args, **kwargs: events.append("scope") or scope,
            ),
            mock.patch(
                "agent_review.workflow.resolve_context_paths",
                side_effect=lambda *args, **kwargs: events.append("contexts")
                or ("SPEC.md",),
            ),
            mock.patch(
                "agent_review.workflow.filter_sensitive_review_paths",
                side_effect=lambda *args, **kwargs: events.append("filter")
                or FilteredReviewPaths(
                    ("src/main.py",),
                    ("SPEC.md",),
                    (DroppedPath(".env", "sensitive"),),
                ),
            ),
            mock.patch(
                "agent_review.workflow.build_diff",
                side_effect=lambda *args, **kwargs: events.append("diff") or b"diff",
            ),
            mock.patch(
                "agent_review.workflow.fingerprint_worktree",
                side_effect=fingerprint,
            ),
            mock.patch(
                "agent_review.workflow.compare_fingerprints",
                side_effect=lambda *args: events.append("compare")
                or FingerprintComparison(
                    changed,
                    2 if changed else 0,
                    ("unstaged", "untracked") if changed else (),
                ),
            ),
            mock.patch(
                "agent_review.workflow.materialize_snapshot", snapshot_context
            ),
        )
        return root, events, reviewer, store, patches

    def test_order_cleanup_then_second_fingerprint_then_artifact(self) -> None:
        root, events, reviewer, store, patches = self._patched_run()
        request = ReviewRequest(
            root,
            ReviewMode.MILESTONE,
            review_range="main..HEAD",
            specs=("SPEC.md",),
            output_dir=Path("custom-output"),
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            paths = run_review(request, reviewer=reviewer, store=store)

        self.assertIs(paths, store.paths)
        self.assertEqual(
            events,
            [
                "inspect",
                "scope",
                "contexts",
                "filter",
                "diff",
                "fingerprint",
                "snapshot-enter",
                "write-inputs",
                "lock",
                "review",
                "snapshot-cleanup",
                "fingerprint",
                "compare",
                "artifact",
            ],
        )
        self.assertEqual(store.run.context, (".agent-review-input/SPEC.md",))
        self.assertEqual(reviewer.cwd, root / "snapshot")
        self.assertEqual(reviewer.timeout, request.timeout)
        self.assertIn("Dropped paths by reason", reviewer.prompt)

    def test_finding_01_all_withheld_scope_stops_before_reviewer_and_artifact(self) -> None:
        from agent_review import workflow

        self.assertTrue(hasattr(workflow, "EmptyReviewScopeError"))
        coverage = CoverageReport(
            requested_paths=(".env", "production.env"),
            reviewed_paths=(),
            dropped=(
                DroppedPath(".env", "sensitive"),
                DroppedPath("production.env", "sensitive"),
            ),
        )
        root, events, reviewer, store, patches = self._patched_run(
            coverage=coverage
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(workflow.EmptyReviewScopeError) as raised:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertEqual(
            str(raised.exception),
            "review scope is empty: all 2 changed paths were withheld (sensitive=2)",
        )
        self.assertNotIn("write-inputs", events)
        self.assertNotIn("review", events)
        self.assertNotIn("artifact", events)

    def test_working_scope_refresh_is_after_lock_and_before_reviewer(self) -> None:
        root, events, reviewer, store, patches = self._patched_run(
            working_scope=True
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            run_review(
                ReviewRequest(root, ReviewMode.QUICK),
                reviewer=reviewer,
                store=store,
            )

        inspect_indexes = [
            index for index, event in enumerate(events) if event == "inspect"
        ]
        scope_indexes = [
            index for index, event in enumerate(events) if event == "scope"
        ]
        self.assertEqual(len(inspect_indexes), 2)
        self.assertEqual(len(scope_indexes), 2)
        self.assertLess(events.index("lock"), inspect_indexes[1])
        self.assertLess(inspect_indexes[1], scope_indexes[1])
        self.assertLess(scope_indexes[1], events.index("review"))
        self.assertLess(events.index("review"), events.index("snapshot-cleanup"))

    def test_working_scope_refresh_failure_has_no_raw_cause_or_context(self) -> None:
        from agent_review import workflow

        private_error = GitCommandError(
            "PRIVATE .env TOKEN-MUST-NOT-LEAK /secret/repository"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            request = ReviewRequest(root, ReviewMode.QUICK)
            scope = make_working_scope(root)
            with mock.patch.object(
                workflow,
                "inspect_repository",
                side_effect=private_error,
            ):
                with self.assertRaises(
                    workflow.WorkingScopeVerificationError
                ) as caught:
                    workflow._verify_working_scope_endpoints(request, scope)

        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.assertNotIn("PRIVATE", exception_chain_text(caught.exception))
        self.assertNotIn(".env", exception_chain_text(caught.exception))
        self.assertNotIn("/secret", exception_chain_text(caught.exception))

    def test_finding_08_working_scope_refresh_compares_endpoint_blob_ids(self) -> None:
        from agent_review import workflow

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            request = ReviewRequest(root, ReviewMode.QUICK)
            scope = replace(
                make_working_scope(root),
                rename_destination_blobs=(("src/main.py", "a" * 40),),
            )
            changed = replace(
                scope,
                rename_destination_blobs=(("src/main.py", "b" * 40),),
            )
            with mock.patch.object(
                workflow, "inspect_repository", return_value=mock.sentinel.context
            ), mock.patch.object(
                workflow, "resolve_scope", return_value=changed
            ):
                with self.assertRaises(workflow.WorkingScopeVerificationError):
                    workflow._verify_working_scope_endpoints(request, scope)

    def test_working_scope_refresh_failure_cleans_and_fingerprints_before_error(
        self,
    ) -> None:
        from agent_review import workflow

        private_error = GitCommandError(
            "PRIVATE .env TOKEN-MUST-NOT-LEAK /secret/repository"
        )
        root, events, reviewer, store, patches = self._patched_run(
            working_scope=True,
            refresh_inspection_error=private_error,
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(
                workflow.WorkingScopeVerificationError
            ) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertNotIn("review", events)
        self.assertNotIn("artifact", events)
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertLess(events.index("snapshot-cleanup"), events.index("compare"))
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.assertNotIn("PRIVATE", exception_chain_text(caught.exception))
        self.assertNotIn(".env", exception_chain_text(caught.exception))
        self.assertNotIn("/secret", exception_chain_text(caught.exception))

    def test_working_scope_refresh_preserves_process_control_and_skips_revisions(
        self,
    ) -> None:
        from agent_review import workflow

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            request = ReviewRequest(root, ReviewMode.QUICK)
            working_scope = make_working_scope(root)
            revision_scope = make_scope(root)

            for control in (KeyboardInterrupt(), SystemExit(29)):
                with self.subTest(control=type(control).__name__):
                    with mock.patch.object(
                        workflow,
                        "inspect_repository",
                        side_effect=control,
                    ):
                        with self.assertRaises(type(control)) as caught:
                            workflow._verify_working_scope_endpoints(
                                request, working_scope
                            )
                    self.assertIs(caught.exception, control)

            with mock.patch.object(
                workflow,
                "inspect_repository",
                side_effect=AssertionError("revision scope was re-inspected"),
            ) as inspect_repository:
                workflow._verify_working_scope_endpoints(request, revision_scope)
            inspect_repository.assert_not_called()

    def test_dropped_paths_never_appear_in_the_reviewed_diff(self) -> None:
        from agent_review import workflow

        class DiffReadingReviewer(FakeReviewer):
            captured = b""

            def review(
                self, *, cwd: Path, prompt: str, timeout: float
            ) -> ReviewerOutput:
                self.captured = (cwd / "review.diff").read_bytes()
                return super().review(cwd=cwd, prompt=prompt, timeout=timeout)

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_dirty_repository(Path(temp_dir))
            (repo / "build").mkdir()
            (repo / "build" / "out.txt").write_text(
                "BUILD OUTPUT MARKER\n", encoding="utf-8"
            )
            git(repo, "add", "-f", "build/out.txt")
            git(repo, "commit", "-q", "-m", "tracked build output")
            with (repo / ".gitignore").open("a", encoding="utf-8") as handle:
                handle.write("build/\n")
            git(repo, "rm", "-q", "--cached", "build/out.txt")

            events: list[str] = []
            reviewer = DiffReadingReviewer(events)
            store = FakeStore(events, repo)
            captured_coverage: list[CoverageReport] = []
            original_materialize = workflow.materialize_snapshot

            @contextmanager
            def capture_coverage(*args, **kwargs):
                with original_materialize(*args, **kwargs) as materialized:
                    captured_coverage.append(materialized.coverage)
                    yield materialized

            with mock.patch.object(
                workflow, "materialize_snapshot", side_effect=capture_coverage
            ):
                workflow.run_review(
                    ReviewRequest(repo, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        coverage = captured_coverage[0]
        self.assertIn("build/out.txt", coverage.requested_paths)
        for item in coverage.dropped:
            with self.subTest(dropped=item.path):
                self.assertNotIn(
                    item.path.encode(), reviewer.captured
                )

    def test_gitignored_change_during_review_is_notified_not_fatal(self) -> None:
        from agent_review import workflow

        class IgnoredWritingReviewer(FakeReviewer):
            def __init__(self, events: list[str], repo: Path) -> None:
                super().__init__(events)
                self.repo = repo

            def review(
                self, *, cwd: Path, prompt: str, timeout: float
            ) -> ReviewerOutput:
                (self.repo / ".env").write_text(
                    "TOKEN=ROTATED_DURING_REVIEW\n", encoding="utf-8"
                )
                return super().review(cwd=cwd, prompt=prompt, timeout=timeout)

        notices: list[str] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_dirty_repository(Path(temp_dir))
            events: list[str] = []
            reviewer = IgnoredWritingReviewer(events, repo)
            store = FakeStore(events, repo)

            workflow.run_review(
                ReviewRequest(repo, ReviewMode.QUICK),
                reviewer=reviewer,
                store=store,
                notify=notices.append,
            )

        self.assertIn("artifact", events)
        self.assertTrue(
            any("gitignored" in notice for notice in notices), notices
        )

    def test_working_scope_endpoint_change_before_snapshot_never_reaches_reviewer(
        self,
    ) -> None:
        from agent_review import workflow

        secret_content = b"TOCTOU SECRET MUST NOT REACH REVIEWER\n"

        class SnapshotReadingReviewer(FakeReviewer):
            captured = b""

            def review(
                self, *, cwd: Path, prompt: str, timeout: float
            ) -> ReviewerOutput:
                self.captured = b"".join(
                    path.read_bytes() for path in cwd.rglob("*") if path.is_file()
                )
                return super().review(cwd=cwd, prompt=prompt, timeout=timeout)

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_rename_toctou_repository(Path(temp_dir))

            events: list[str] = []
            reviewer = SnapshotReadingReviewer(events)
            store = FakeStore(events, repo)
            original_materialize = workflow.materialize_snapshot

            @contextmanager
            def mutate_before_materialize(*args, **kwargs):
                git(repo, "rm", "-q", ".env")
                (repo / "public.txt").write_bytes(secret_content)
                with original_materialize(*args, **kwargs) as materialized:
                    yield materialized

            raised: BaseException | None = None
            with mock.patch.object(
                workflow,
                "materialize_snapshot",
                side_effect=mutate_before_materialize,
            ):
                try:
                    workflow.run_review(
                        ReviewRequest(repo, ReviewMode.QUICK),
                        reviewer=reviewer,
                        store=store,
                    )
                except BaseException as error:
                    raised = error

        self.assertIsInstance(raised, WorkingTreeChangedError)
        self.assertNotIn("review", events)
        self.assertNotIn(secret_content, reviewer.captured)
        self.assertNotIn(".env", exception_chain_text(raised))
        self.assertNotIn(secret_content.decode().strip(), exception_chain_text(raised))
        self.assertNotIn("artifact", events)

    def test_endpoint_change_after_diff_is_rejected_against_fresh_baseline(
        self,
    ) -> None:
        from agent_review import workflow

        secret_content = b"PRE-FINGERPRINT SECRET MUST NOT REACH REVIEWER\n"

        class SnapshotReadingReviewer(FakeReviewer):
            captured = b""

            def review(
                self, *, cwd: Path, prompt: str, timeout: float
            ) -> ReviewerOutput:
                self.captured = b"".join(
                    path.read_bytes() for path in cwd.rglob("*") if path.is_file()
                )
                return super().review(cwd=cwd, prompt=prompt, timeout=timeout)

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_rename_toctou_repository(Path(temp_dir))
            events: list[str] = []
            reviewer = SnapshotReadingReviewer(events)
            store = FakeStore(events, repo)
            original_build_diff = workflow.build_diff

            def mutate_after_diff(*args, **kwargs):
                review_diff = original_build_diff(*args, **kwargs)
                git(repo, "rm", "-q", ".env")
                (repo / "public.txt").write_bytes(secret_content)
                return review_diff

            raised: BaseException | None = None
            with mock.patch.object(
                workflow, "build_diff", side_effect=mutate_after_diff
            ):
                try:
                    workflow.run_review(
                        ReviewRequest(repo, ReviewMode.QUICK),
                        reviewer=reviewer,
                        store=store,
                    )
                except BaseException as error:
                    raised = error

        self.assertIsInstance(raised, workflow.WorkingScopeVerificationError)
        self.assertNotIn("review", events)
        self.assertNotIn(secret_content, reviewer.captured)
        self.assertNotIn(".env", exception_chain_text(raised))
        self.assertNotIn(secret_content.decode().strip(), exception_chain_text(raised))
        self.assertNotIn("artifact", events)

    def test_reviewer_failure_still_cleans_and_fingerprints_without_artifact(self) -> None:
        original = RuntimeError("untrusted secret text")
        root, events, reviewer, store, patches = self._patched_run(
            reviewer_error=original
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(RuntimeError) as caught:
                run_review(ReviewRequest(root, ReviewMode.QUICK), reviewer=reviewer, store=store)

        self.assertIs(caught.exception, original)
        self.assertIn("snapshot-cleanup", events)
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("artifact", events)

    def test_tree_change_takes_safety_precedence_and_names_changed_components(self) -> None:
        original = RuntimeError("untrusted secret text")
        root, events, reviewer, store, patches = self._patched_run(
            reviewer_error=original, changed=True
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(WorkingTreeChangedError) as caught:
                run_review(ReviewRequest(root, ReviewMode.QUICK), reviewer=reviewer, store=store)

        self.assertEqual(caught.exception.changed_count, 2)
        self.assertEqual(
            caught.exception.changed_components, ("unstaged", "untracked")
        )
        self.assertEqual(
            str(caught.exception),
            "working tree changed during review (unstaged, untracked)",
        )
        self.assertIs(caught.exception.__cause__, original)
        self.assertNotIn("artifact", events)

    def test_existing_snapshot_cleanup_failure_is_normalized_content_free(self) -> None:
        cleanup = SnapshotError("PRIVATE cleanup path /secret/repository")
        root, events, reviewer, store, patches = self._patched_run(
            cleanup_error=cleanup
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(SnapshotCleanupError) as caught:
                run_review(ReviewRequest(root, ReviewMode.QUICK), reviewer=reviewer, store=store)

        self.assertEqual(str(caught.exception), "snapshot cleanup failed safely")
        self.assertNotIn("PRIVATE", exception_chain_text(caught.exception))
        self.assertNotIn("/secret", exception_chain_text(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("artifact", events)

    def test_raw_os_cleanup_failure_is_normalized_without_raw_cause(self) -> None:
        cleanup = OSError(2, "PRIVATE cleanup diagnostic", "/secret/repository")
        root, events, reviewer, store, patches = self._patched_run(
            cleanup_error=cleanup
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(SnapshotCleanupError) as caught:
                run_review(ReviewRequest(root, ReviewMode.QUICK), reviewer=reviewer, store=store)

        self.assertEqual(str(caught.exception), "snapshot cleanup failed safely")
        self.assertNotIn("PRIVATE", exception_chain_text(caught.exception))
        self.assertNotIn("/secret", exception_chain_text(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("artifact", events)

    def test_cleanup_safety_error_precedes_reviewer_error_and_keeps_safe_cause(self) -> None:
        reviewer_error = ClaudeInvocationError("reviewer invocation failed safely")
        cleanup = OSError(2, "PRIVATE cleanup diagnostic", "/secret/repository")
        root, events, reviewer, store, patches = self._patched_run(
            reviewer_error=reviewer_error,
            cleanup_error=cleanup,
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(SnapshotCleanupError) as caught:
                run_review(ReviewRequest(root, ReviewMode.QUICK), reviewer=reviewer, store=store)

        self.assertIs(caught.exception.__cause__, reviewer_error)
        chain = exception_chain_text(caught.exception)
        self.assertIn("reviewer invocation failed safely", chain)
        self.assertNotIn("PRIVATE", chain)
        self.assertNotIn("/secret", chain)
        self.assertLess(events.index("snapshot-cleanup"), events.index("compare"))
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("artifact", events)

    def test_process_control_exceptions_are_re_raised_after_safe_cleanup(self) -> None:
        for control in (KeyboardInterrupt(), SystemExit(19)):
            with self.subTest(control=type(control).__name__):
                cleanup = OSError(
                    2, "PRIVATE cleanup diagnostic", "/secret/repository"
                )
                root, events, reviewer, store, patches = self._patched_run(
                    reviewer_error=control,
                    cleanup_error=cleanup,
                )

                with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
                    with self.assertRaises(type(control)) as caught:
                        run_review(
                            ReviewRequest(root, ReviewMode.QUICK),
                            reviewer=reviewer,
                            store=store,
                        )

                self.assertIs(caught.exception, control)
                self.assertIsInstance(control.__cause__, SnapshotCleanupError)
                self.assertNotIn("PRIVATE", exception_chain_text(control))
                self.assertNotIn("/secret", exception_chain_text(control))
                self.assertEqual(events.count("fingerprint"), 2)
                self.assertNotIn("artifact", events)

    def test_process_control_from_cleanup_is_not_normalized_or_swallowed(self) -> None:
        for control in (KeyboardInterrupt(), SystemExit(23)):
            with self.subTest(control=type(control).__name__):
                root, events, reviewer, store, patches = self._patched_run(
                    cleanup_error=control
                )

                with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
                    with self.assertRaises(type(control)) as caught:
                        run_review(
                            ReviewRequest(root, ReviewMode.QUICK),
                            reviewer=reviewer,
                            store=store,
                        )

                self.assertIs(caught.exception, control)
                self.assertEqual(events.count("fingerprint"), 2)
                self.assertNotIn("artifact", events)

    def test_default_reviewer_and_store_are_built_only_after_safe_preflight(self) -> None:
        root, events, reviewer, store, patches = self._patched_run()

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], mock.patch(
            "agent_review.workflow.discover_claude_code",
            side_effect=lambda: events.append("discover") or reviewer,
        ), mock.patch(
            "agent_review.workflow.ArtifactStore",
            side_effect=lambda repo, output_dir=None: events.append("store-init") or store,
        ):
            run_review(ReviewRequest(root, ReviewMode.QUICK))

        self.assertGreater(events.index("discover"), events.index("diff"))
        self.assertGreater(events.index("store-init"), events.index("diff"))
        self.assertLess(events.index("store-init"), events.index("fingerprint"))

    def test_reviewer_discovery_precedes_snapshot_and_fingerprint_window(self) -> None:
        root, events, reviewer, store, patches = self._patched_run()

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], mock.patch(
            "agent_review.workflow.discover_claude_code",
            side_effect=lambda: events.append("discover") or reviewer,
        ):
            run_review(ReviewRequest(root, ReviewMode.QUICK), store=store)

        self.assertLess(events.index("discover"), events.index("fingerprint"))
        self.assertLess(events.index("discover"), events.index("snapshot-enter"))

    def test_missing_reviewer_fails_before_any_snapshot_is_materialized(self) -> None:
        root, events, reviewer, store, patches = self._patched_run()
        missing = ClaudeExecutableNotFound("claude is not installed")

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], mock.patch(
            "agent_review.workflow.discover_claude_code", side_effect=missing
        ):
            with self.assertRaises(ClaudeExecutableNotFound) as caught:
                run_review(ReviewRequest(root, ReviewMode.QUICK), store=store)

        self.assertIs(caught.exception, missing)
        self.assertNotIn("snapshot-enter", events)
        self.assertNotIn("fingerprint", events)
        self.assertNotIn("artifact", events)

    def test_before_fingerprint_git_failure_remains_preflight_error(self) -> None:
        original = GitCommandError("before fingerprint failed safely")
        root, events, reviewer, store, patches = self._patched_run(
            before_fingerprint_error=original
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(GitCommandError) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertIs(caught.exception, original)
        self.assertEqual(events.count("fingerprint"), 1)
        self.assertNotIn("snapshot-enter", events)
        self.assertNotIn("artifact", events)

    def test_snapshot_enter_raw_io_is_normalized_then_cleanup_and_after_run(self) -> None:
        raw = OSError(5, "PRIVATE snapshot diagnostic", "/secret/snapshot")
        root, events, reviewer, store, patches = self._patched_run(
            snapshot_enter_error=raw
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(SnapshotPreparationError) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertEqual(
            str(caught.exception), "snapshot preparation failed safely"
        )
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.assertNotIn("PRIVATE", exception_chain_text(caught.exception))
        self.assertNotIn("/secret", exception_chain_text(caught.exception))
        self.assertIn("snapshot-cleanup", events)
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("review", events)
        self.assertNotIn("artifact", events)

    def test_reviewer_owned_os_error_is_not_misclassified_as_snapshot_io(self) -> None:
        raw = OSError(5, "reviewer-owned error")
        root, events, reviewer, store, patches = self._patched_run(
            reviewer_error=raw
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(OSError) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertIs(caught.exception, raw)
        self.assertNotIsInstance(caught.exception, SnapshotPreparationError)
        self.assertIn("snapshot-cleanup", events)
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("artifact", events)

    def test_input_write_and_lock_failures_cleanup_and_fingerprint_after(self) -> None:
        cases = (
            (
                "write",
                SnapshotError("snapshot review inputs could not be written safely"),
            ),
            (
                "lock",
                SnapshotError("snapshot could not be locked read-only safely"),
            ),
        )
        for stage, error in cases:
            with self.subTest(stage=stage):
                kwargs = (
                    {"snapshot_write_error": error}
                    if stage == "write"
                    else {"snapshot_lock_error": error}
                )
                root, events, reviewer, store, patches = self._patched_run(**kwargs)

                with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
                    with self.assertRaises(SnapshotError) as caught:
                        run_review(
                            ReviewRequest(root, ReviewMode.QUICK),
                            reviewer=reviewer,
                            store=store,
                        )

                self.assertIs(caught.exception, error)
                self.assertIn("snapshot-cleanup", events)
                self.assertEqual(events.count("fingerprint"), 2)
                self.assertNotIn("review", events)
                self.assertNotIn("artifact", events)

    def test_snapshot_enter_process_control_is_not_wrapped(self) -> None:
        for control in (KeyboardInterrupt(), SystemExit(37)):
            with self.subTest(control=type(control).__name__):
                root, events, reviewer, store, patches = self._patched_run(
                    snapshot_enter_error=control
                )

                with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
                    with self.assertRaises(type(control)) as caught:
                        run_review(
                            ReviewRequest(root, ReviewMode.QUICK),
                            reviewer=reviewer,
                            store=store,
                        )

                self.assertIs(caught.exception, control)
                self.assertIn("snapshot-cleanup", events)
                self.assertEqual(events.count("fingerprint"), 2)
                self.assertNotIn("artifact", events)

    def test_snapshot_enter_domain_error_is_not_rewrapped(self) -> None:
        original = SnapshotError("known safe snapshot preparation failure")
        root, events, reviewer, store, patches = self._patched_run(
            snapshot_enter_error=original
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(SnapshotError) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertIs(caught.exception, original)
        self.assertNotIsInstance(caught.exception, SnapshotPreparationError)
        self.assertIn("snapshot-cleanup", events)
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("artifact", events)

    def test_after_fingerprint_git_failure_is_content_free_safety_error(self) -> None:
        original = GitCommandError("PRIVATE fingerprint path /secret/repository")
        root, events, reviewer, store, patches = self._patched_run(
            after_fingerprint_error=original
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(PostReviewFingerprintError) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertEqual(
            str(caught.exception), "post-review worktree verification failed safely"
        )
        self.assertIsNone(caught.exception.__cause__)
        self.assertNotIn("PRIVATE", exception_chain_text(caught.exception))
        self.assertNotIn("/secret", exception_chain_text(caught.exception))
        self.assertIn("snapshot-cleanup", events)
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("compare", events)
        self.assertNotIn("artifact", events)

    def test_after_fingerprint_raw_os_failure_has_no_raw_exception_chain(self) -> None:
        original = OSError(
            2, "PRIVATE fingerprint diagnostic", "/secret/repository"
        )
        root, events, reviewer, store, patches = self._patched_run(
            after_fingerprint_error=original
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(PostReviewFingerprintError) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.assertNotIn("PRIVATE", exception_chain_text(caught.exception))
        self.assertNotIn("/secret", exception_chain_text(caught.exception))
        self.assertEqual(events.count("fingerprint"), 2)
        self.assertNotIn("artifact", events)

    def test_after_fingerprint_failure_precedes_cleanup_and_reviewer_safely(self) -> None:
        reviewer_error = ClaudeInvocationError("reviewer invocation failed safely")
        raw_cleanup = OSError(2, "PRIVATE cleanup", "/secret/cleanup")
        raw_fingerprint = GitCommandError("PRIVATE fingerprint /secret/fingerprint")
        root, events, reviewer, store, patches = self._patched_run(
            reviewer_error=reviewer_error,
            cleanup_error=raw_cleanup,
            after_fingerprint_error=raw_fingerprint,
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(PostReviewFingerprintError) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertIsInstance(caught.exception.__cause__, SnapshotCleanupError)
        self.assertIs(caught.exception.__cause__.__cause__, reviewer_error)
        chain = exception_chain_text(caught.exception)
        self.assertIn("reviewer invocation failed safely", chain)
        self.assertNotIn("PRIVATE", chain)
        self.assertNotIn("/secret", chain)
        self.assertNotIn("artifact", events)

    def test_after_fingerprint_process_control_is_not_wrapped(self) -> None:
        for control in (KeyboardInterrupt(), SystemExit(29)):
            with self.subTest(control=type(control).__name__):
                root, events, reviewer, store, patches = self._patched_run(
                    after_fingerprint_error=control
                )

                with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
                    with self.assertRaises(type(control)) as caught:
                        run_review(
                            ReviewRequest(root, ReviewMode.QUICK),
                            reviewer=reviewer,
                            store=store,
                        )

                self.assertIs(caught.exception, control)
                self.assertEqual(events.count("fingerprint"), 2)
                self.assertNotIn("artifact", events)

    def test_after_fingerprint_process_control_preserves_prior_safe_chain(self) -> None:
        reviewer_error = ClaudeInvocationError("reviewer invocation failed safely")
        raw_cleanup = OSError(2, "PRIVATE cleanup", "/secret/cleanup")
        control = KeyboardInterrupt()
        root, events, reviewer, store, patches = self._patched_run(
            reviewer_error=reviewer_error,
            cleanup_error=raw_cleanup,
            after_fingerprint_error=control,
        )

        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            with self.assertRaises(KeyboardInterrupt) as caught:
                run_review(
                    ReviewRequest(root, ReviewMode.QUICK),
                    reviewer=reviewer,
                    store=store,
                )

        self.assertIs(caught.exception, control)
        self.assertIsInstance(control.__cause__, SnapshotCleanupError)
        self.assertIs(control.__cause__.__cause__, reviewer_error)
        chain = exception_chain_text(control)
        self.assertIn("reviewer invocation failed safely", chain)
        self.assertNotIn("PRIVATE", chain)
        self.assertNotIn("/secret", chain)
        self.assertNotIn("artifact", events)


@unittest.skipUnless(os.name == "posix", "POSIX-only reviewer and snapshot safety")
class FakeClaudeIntegrationTests(unittest.TestCase):
    def test_all_modes_preserve_dirty_tree_and_exclude_secrets_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_dirty_repository(parent)
            fake = write_fake_claude(parent)
            original_path = os.environ.get("PATH", "")
            environment = {
                "PATH": f"{parent}{os.pathsep}{original_path}",
                "TMPDIR": str(parent),
            }
            source_paths = (
                repo / "src" / "main.py",
                repo / "staged.py",
                repo / "untracked.py",
                repo / ".env",
                repo / ".claude" / "settings.json",
                repo / ".mcp.json",
            )
            source_before = {path: path.read_bytes() for path in source_paths}
            status_before = git(repo, "status", "--porcelain=v2", "-z")
            results = []
            captures: dict[ReviewMode, dict[str, object]] = {}

            with mock.patch.dict(os.environ, environment, clear=False):
                for mode in ReviewMode:
                    capture_path = parent / f"capture-{mode.value}.json"
                    paths = run_review(
                        ReviewRequest(
                            repo,
                            mode,
                            specs=("SPEC.md",),
                            tests_run=("python3 -m unittest",),
                            output_dir=Path("custom-output"),
                            timeout=5,
                        )
                    )
                    state = ArtifactStore(
                        paths.json_path.parent,
                        output_dir=paths.json_path.parent,
                    ).load(paths)
                    results.append((paths, state))
                    captures[mode] = json.loads(
                        capture_path.read_text(encoding="utf-8")
                    )

                quick_paths = results[0][0]
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    verify_code = main(
                        [
                            "verify",
                            str(quick_paths.json_path),
                            "AR-001",
                            "--verdict",
                            "INVALID",
                            "--evidence",
                            "Inspected the referenced source and specification.",
                            "--reasoning",
                            "The reported stale branch is not present.",
                            "--action",
                            "NO_CHANGE",
                        ]
                    )

            self.assertEqual(os.environ.get("PATH", ""), original_path)
            self.assertEqual(verify_code, 0)
            self.assertEqual(
                [state.run.mode for _, state in results], list(ReviewMode)
            )
            self.assertEqual(
                {path: path.read_bytes() for path in source_paths}, source_before
            )
            self.assertEqual(
                git(repo, "status", "--porcelain=v2", "-z"), status_before
            )

            self.assertEqual(set(captures), set(ReviewMode))
            for mode, capture in captures.items():
                with self.subTest(mode=mode.value):
                    prompt = capture["prompt"]
                    self.assertIsInstance(prompt, str)
                    self.assertIn(f"Review mode: {mode.value}", prompt)
                    entries = capture["entries"]
                    self.assertIsInstance(entries, list)
                    if mode in (ReviewMode.MILESTONE, ReviewMode.DEEP):
                        self.assertIn("SPEC.md", prompt)
                        self.assertIn("SPEC.md", entries)

                    captured_text = json.dumps(capture, sort_keys=True)
                    self.assertNotIn("TOP_SECRET_VALUE", captured_text)
                    self.assertNotIn("EXFILTRATE", captured_text)
                    self.assertFalse(
                        any(
                            entry == ".claude" or entry.startswith(".claude/")
                            for entry in entries
                        )
                    )
                    self.assertNotIn(".mcp.json", entries)
                    self.assertNotEqual(Path(capture["cwd"]), repo)
                    self.assertEqual(capture["disable_auto_memory"], "1")
                    self.assertEqual(capture["skip_prompt_history"], "1")

                    argv = capture["argv"]
                    self.assertIsInstance(argv, list)
                    self.assertEqual(argv[0], "-p")
                    self.assertEqual(
                        argv[argv.index("--setting-sources") + 1], ""
                    )
                    self.assertEqual(
                        argv[argv.index("--settings") + 1],
                        '{"disableAllHooks":true,"autoMemoryEnabled":false}',
                    )
                    self.assertEqual(
                        argv[argv.index("--mcp-config") + 1],
                        '{"mcpServers":{}}',
                    )
                    self.assertEqual(
                        argv[argv.index("--tools") + 1], "Read,Glob,Grep"
                    )
                    self.assertEqual(
                        argv[argv.index("--disallowedTools") + 1],
                        "Edit,Write,Bash,NotebookEdit,WebFetch,WebSearch,mcp__*",
                    )
                    for flag in (
                        "--safe-mode",
                        "--disable-slash-commands",
                        "--strict-mcp-config",
                        "--no-session-persistence",
                    ):
                        self.assertIn(flag, argv)
            self.assertEqual(Path(fake), parent / "claude")

    def test_invalid_fake_output_exits_5_without_artifact_or_source_change(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_dirty_repository(parent)
            write_fake_claude(parent)
            (parent / "agent-review-test-bad-output").write_text(
                "1", encoding="utf-8"
            )
            original_path = os.environ.get("PATH", "")
            status_before = git(repo, "status", "--porcelain=v2", "-z")
            source_before = (repo / "src" / "main.py").read_bytes()
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "PATH": f"{parent}{os.pathsep}{original_path}",
                    "TMPDIR": str(parent),
                },
                clear=False,
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = main(
                    [
                        "quick",
                        "--repo",
                        str(repo),
                        "--output-dir",
                        "custom-output",
                        "--timeout",
                        "5",
                    ]
                )

            self.assertEqual(code, 5)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("reviewer output was invalid", stderr.getvalue())
            self.assertFalse((repo / "custom-output").exists())
            self.assertEqual((repo / "src" / "main.py").read_bytes(), source_before)
            self.assertEqual(
                git(repo, "status", "--porcelain=v2", "-z"), status_before
            )


class ReviewerDispatchTests(unittest.TestCase):
    def test_claude_backend_dispatches_to_claude_discovery(self) -> None:
        from agent_review.models import ReviewerBackend
        from agent_review.workflow import discover_reviewer

        with mock.patch(
            "agent_review.workflow.discover_claude_code",
            return_value="claude-reviewer",
        ) as discovery:
            self.assertEqual(
                discover_reviewer(ReviewerBackend.CLAUDE), "claude-reviewer"
            )
        discovery.assert_called_once_with()

    def test_grok_backend_dispatches_to_grok_discovery(self) -> None:
        from agent_review.models import ReviewerBackend
        from agent_review.workflow import discover_reviewer

        with mock.patch(
            "agent_review.workflow.discover_grok_build",
            return_value="grok-reviewer",
        ) as discovery:
            self.assertEqual(
                discover_reviewer(ReviewerBackend.GROK), "grok-reviewer"
            )
        discovery.assert_called_once_with()

    def test_no_automatic_fallback_between_backends(self) -> None:
        from agent_review.models import ReviewerBackend
        from agent_review.reviewer import ReviewerExecutableNotFound
        from agent_review.workflow import discover_reviewer

        with mock.patch(
            "agent_review.workflow.discover_grok_build",
            side_effect=ReviewerExecutableNotFound("missing"),
        ):
            with mock.patch(
                "agent_review.workflow.discover_claude_code"
            ) as claude:
                with self.assertRaises(ReviewerExecutableNotFound):
                    discover_reviewer(ReviewerBackend.GROK)
        claude.assert_not_called()


@unittest.skipUnless(os.name == "posix", "POSIX-only reviewer and snapshot safety")
class GrokWorkflowIntegrationTests(unittest.TestCase):
    """Prove the Task 5 dispatcher is the only integration point Grok needs.

    Every property below is exercised through the same in-process
    ``workflow.run_review`` entry point the Claude backend uses, with only
    the reviewer object swapped for a ``FakeReviewer`` subclass named
    "Grok Build". None of `agent_review/` should need to change to make
    these pass; if it does, provider-specific behavior has leaked out of
    the Task 5 dispatch point.
    """

    def test_grok_reviewer_name_is_recorded_in_the_artifact(self) -> None:
        from agent_review import workflow

        class FakeGrok(FakeReviewer):
            name = "Grok Build"

        captured: list[object] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_dirty_repository(Path(temp_dir))
            events: list[str] = []
            reviewer = FakeGrok(events)
            store = FakeStore(events, repo)
            original_create = store.create

            def capture_create(run):
                captured.append(run)
                return original_create(run)

            store.create = capture_create
            workflow.run_review(
                ReviewRequest(repo, ReviewMode.QUICK),
                reviewer=reviewer,
                store=store,
            )
        self.assertEqual(captured[0].reviewer, "Grok Build")

    def test_snapshot_safety_is_identical_for_both_providers(self) -> None:
        from agent_review import workflow

        class FakeGrok(FakeReviewer):
            name = "Grok Build"

        def coverage_for(reviewer_class) -> CoverageReport:
            collected: list[CoverageReport] = []
            with tempfile.TemporaryDirectory() as temp_dir:
                repo = initialize_dirty_repository(Path(temp_dir))
                (repo / ".grok").mkdir()
                (repo / ".grok" / "sandbox.toml").write_text(
                    "[profiles.read-only]\n", encoding="utf-8"
                )
                (repo / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
                git(repo, "add", "-A")
                events: list[str] = []
                store = FakeStore(events, repo)
                original_materialize = workflow.materialize_snapshot

                @contextmanager
                def capture(*args, **kwargs):
                    with original_materialize(*args, **kwargs) as materialized:
                        collected.append(materialized.coverage)
                        yield materialized

                with mock.patch.object(
                    workflow, "materialize_snapshot", side_effect=capture
                ):
                    workflow.run_review(
                        ReviewRequest(repo, ReviewMode.QUICK),
                        reviewer=reviewer_class(events),
                        store=store,
                    )
            return collected[0]

        claude_coverage = coverage_for(FakeReviewer)
        grok_coverage = coverage_for(FakeGrok)
        self.assertEqual(
            claude_coverage.reviewed_paths, grok_coverage.reviewed_paths
        )
        self.assertEqual(
            sorted(item.path for item in claude_coverage.dropped),
            sorted(item.path for item in grok_coverage.dropped),
        )
        self.assertNotIn(".env", grok_coverage.reviewed_paths)
        self.assertNotIn(".grok/sandbox.toml", grok_coverage.reviewed_paths)

    def test_working_tree_fingerprint_is_verified_after_grok_review(self) -> None:
        from agent_review import workflow

        class TreeMutatingGrok(FakeReviewer):
            name = "Grok Build"

            def __init__(self, events: list[str], repo: Path) -> None:
                super().__init__(events)
                self.repo = repo

            def review(
                self, *, cwd: Path, prompt: str, timeout: float
            ) -> ReviewerOutput:
                (self.repo / "injected.py").write_text(
                    "print('injected')\n", encoding="utf-8"
                )
                return super().review(cwd=cwd, prompt=prompt, timeout=timeout)

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_dirty_repository(Path(temp_dir))
            events: list[str] = []
            store = FakeStore(events, repo)
            with self.assertRaises(WorkingTreeChangedError):
                workflow.run_review(
                    ReviewRequest(repo, ReviewMode.QUICK),
                    reviewer=TreeMutatingGrok(events, repo),
                    store=store,
                )

    def test_grok_reviewer_receives_the_snapshot_root_as_cwd(self) -> None:
        # Snapshot cleanup runs inside `run_review`, before it returns, so
        # `review.diff`'s existence must be observed from inside `review()`
        # itself (matching the existing `DiffReadingReviewer` pattern
        # elsewhere in this file) rather than after `run_review` returns.
        from agent_review import workflow

        class FakeGrok(FakeReviewer):
            name = "Grok Build"
            diff_existed_during_review = False

            def review(
                self, *, cwd: Path, prompt: str, timeout: float
            ) -> ReviewerOutput:
                self.diff_existed_during_review = (cwd / "review.diff").exists()
                return super().review(cwd=cwd, prompt=prompt, timeout=timeout)

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_dirty_repository(Path(temp_dir))
            events: list[str] = []
            reviewer = FakeGrok(events)
            store = FakeStore(events, repo)
            workflow.run_review(
                ReviewRequest(repo, ReviewMode.QUICK),
                reviewer=reviewer,
                store=store,
            )
            self.assertNotEqual(reviewer.cwd.resolve(), repo.resolve())
            self.assertTrue(reviewer.diff_existed_during_review)

    def test_grok_reviewer_sees_a_read_only_snapshot(self) -> None:
        from agent_review import workflow

        class WriteAttemptingGrok(FakeReviewer):
            name = "Grok Build"
            write_succeeded = True

            def review(
                self, *, cwd: Path, prompt: str, timeout: float
            ) -> ReviewerOutput:
                try:
                    (cwd / "grok-was-here.txt").write_text("x", encoding="utf-8")
                except OSError:
                    self.write_succeeded = False
                return super().review(cwd=cwd, prompt=prompt, timeout=timeout)

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_dirty_repository(Path(temp_dir))
            events: list[str] = []
            reviewer = WriteAttemptingGrok(events)
            store = FakeStore(events, repo)
            workflow.run_review(
                ReviewRequest(repo, ReviewMode.QUICK),
                reviewer=reviewer,
                store=store,
            )
        self.assertFalse(reviewer.write_succeeded)

    def test_grok_backend_uses_the_dispatcher_when_no_reviewer_is_injected(
        self,
    ) -> None:
        from agent_review import workflow
        from agent_review.models import ReviewerBackend

        class FakeGrok(FakeReviewer):
            name = "Grok Build"

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_dirty_repository(Path(temp_dir))
            events: list[str] = []
            store = FakeStore(events, repo)
            with mock.patch.object(
                workflow, "discover_grok_build", return_value=FakeGrok(events)
            ) as discovery:
                workflow.run_review(
                    ReviewRequest(
                        repo,
                        ReviewMode.QUICK,
                        reviewer_backend=ReviewerBackend.GROK,
                    ),
                    store=store,
                )
        discovery.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
