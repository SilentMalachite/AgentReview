from dataclasses import FrozenInstanceError
import importlib
import inspect
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock


def fixture_git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", repo, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )


def initialize_repository(parent: Path, *, commit: bool = True) -> Path:
    repo = parent / "repo"
    subprocess.run(
        ["git", "init", "-q", repo],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    fixture_git(repo, "config", "--local", "user.name", "AgentReview Tests")
    fixture_git(
        repo, "config", "--local", "user.email", "agent-review@example.invalid"
    )
    if commit:
        (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
        fixture_git(repo, "add", "tracked.txt")
        fixture_git(repo, "commit", "-q", "-m", "initial")
    return repo


class GitResultTests(unittest.TestCase):
    def test_git_result_is_frozen_and_preserves_bytes(self) -> None:
        try:
            module = importlib.import_module("agent_review.git_context")
        except ModuleNotFoundError:
            self.fail("agent_review.git_context.GitResult is not implemented")

        result = module.GitResult(
            args=("status", "--porcelain=v2"),
            returncode=0,
            stdout=b"\xff\x00",
            stderr=b"",
        )

        self.assertEqual(result.stdout, b"\xff\x00")
        with self.assertRaises(FrozenInstanceError):
            result.returncode = 1


class RunGitTests(unittest.TestCase):
    def test_run_git_uses_isolated_noninteractive_invocation(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        self.assertTrue(hasattr(module, "run_git"), "run_git is not implemented")

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir) / "repo"
            repo.mkdir()
            disabled_hooks = Path(temp_dir) / "hooks-disabled"
            completed = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=b"ok", stderr=b"warning"
            )
            with mock.patch.dict(
                os.environ,
                {"GIT_DIR": "must-not-leak", "AGENT_REVIEW_KEEP": "yes"},
            ):
                with mock.patch("subprocess.run", return_value=completed) as run:
                    result = module.run_git(
                        repo, disabled_hooks, "status", "--porcelain=v2", timeout=3.5
                    )

        command = run.call_args.args[0]
        options = run.call_args.kwargs
        self.assertEqual(
            command,
            [
                "git",
                "--no-pager",
                "--no-optional-locks",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.untrackedCache=false",
                "-c",
                f"core.hooksPath={disabled_hooks}",
                "-c",
                "submodule.recurse=false",
                "status",
                "--porcelain=v2",
            ],
        )
        self.assertEqual(options["cwd"], repo)
        self.assertFalse(options["shell"])
        self.assertIs(options["stdin"], subprocess.DEVNULL)
        self.assertIs(options["stdout"], subprocess.PIPE)
        self.assertIs(options["stderr"], subprocess.PIPE)
        self.assertFalse(options["check"])
        self.assertEqual(options["timeout"], 3.5)
        self.assertNotIn("GIT_DIR", options["env"])
        self.assertEqual(options["env"]["AGENT_REVIEW_KEEP"], "yes")
        self.assertEqual(options["env"]["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(options["env"]["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(options["env"]["GIT_ATTR_NOSYSTEM"], "1")
        self.assertEqual(options["env"]["GIT_OPTIONAL_LOCKS"], "0")
        self.assertEqual(options["env"]["GIT_NO_LAZY_FETCH"], "1")
        self.assertEqual(options["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(options["env"]["GIT_PAGER"], "cat")
        self.assertEqual(options["env"]["LC_ALL"], "C")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"ok")
        self.assertEqual(result.stderr, b"warning")

    def test_timeout_is_wrapped_without_subprocess_or_content_details(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        error = subprocess.TimeoutExpired(
            ["git", "show", "secret-token"],
            3,
            output=b"PRIVATE VALUE",
            stderr=b"PRIVATE ERROR",
        )

        with mock.patch("subprocess.run", side_effect=error):
            with self.assertRaises(module.GitCommandError) as caught:
                module.run_git(Path("/repo"), Path("/hooks"), "status")

        diagnostic = str(caught.exception)
        self.assertEqual(diagnostic, "isolated Git command timed out")
        self.assertNotIn("PRIVATE", diagnostic)
        self.assertNotIn("secret-token", diagnostic)

    def test_spawn_os_error_is_wrapped_without_path_or_error_text(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        error = OSError(2, "private diagnostic", "/secret/repository")

        with mock.patch("subprocess.run", side_effect=error):
            with self.assertRaises(module.GitCommandError) as caught:
                module.run_git(Path("/repo"), Path("/hooks"), "status")

        diagnostic = str(caught.exception)
        self.assertEqual(diagnostic, "isolated Git command could not execute")
        self.assertNotIn("secret", diagnostic)
        self.assertNotIn("private", diagnostic)


class RepositoryInspectionTests(unittest.TestCase):
    def test_non_git_directory_raises_not_git_repository(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        self.assertTrue(
            hasattr(module, "inspect_repository"),
            "inspect_repository is not implemented",
        )
        self.assertTrue(
            hasattr(module, "NotGitRepository"),
            "NotGitRepository is not implemented",
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaises(module.NotGitRepository):
                module.inspect_repository(Path(temp_dir))

    def test_status_keeps_staged_unstaged_and_untracked_paths_separate(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "staged.txt").write_text("staged\n", encoding="utf-8")
            fixture_git(repo, "add", "staged.txt")
            (repo / "tracked.txt").write_text("modified\n", encoding="utf-8")
            (repo / "untracked.txt").write_text("untracked\n", encoding="utf-8")
            nested = repo / "nested"
            nested.mkdir()

            context = module.inspect_repository(nested)

        self.assertIsNotNone(context, "inspect_repository did not return context")
        self.assertEqual(context.root, repo.resolve())
        self.assertEqual(context.status.staged_paths, ("staged.txt",))
        self.assertEqual(context.status.unstaged_paths, ("tracked.txt",))
        self.assertEqual(context.status.untracked_paths, ("untracked.txt",))

    def test_staged_rename_with_new_path_edit_does_not_mark_old_path_unstaged(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            fixture_git(repo, "mv", "tracked.txt", "renamed.txt")
            (repo / "renamed.txt").write_text(
                "edited after staged rename\n", encoding="utf-8"
            )

            context = module.inspect_repository(repo)

        self.assertEqual(context.status.staged_paths, ("renamed.txt", "tracked.txt"))
        self.assertEqual(context.status.unstaged_paths, ("renamed.txt",))

    def test_finding_07_unresolved_merge_conflicts_stop_with_specific_error(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            initial_branch = fixture_git(
                repo, "rev-parse", "--abbrev-ref", "HEAD"
            ).stdout.strip().decode("ascii")
            fixture_git(repo, "checkout", "-q", "-b", "conflicting")
            (repo / "tracked.txt").write_text("branch\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "branch edit")
            fixture_git(repo, "checkout", "-q", initial_branch)
            (repo / "tracked.txt").write_text("main\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "main edit")
            with self.assertRaises(subprocess.CalledProcessError):
                fixture_git(repo, "merge", "conflicting")

            with self.assertRaises(
                module.UnresolvedMergeConflictError
            ) as caught:
                module.inspect_repository(repo)

        self.assertEqual(caught.exception.path_count, 1)
        self.assertEqual(
            str(caught.exception),
            "repository has unresolved merge conflicts (1 paths); "
            "resolve them before review",
        )


class ReviewScopeTests(unittest.TestCase):
    def test_resolve_scope_is_the_only_public_scope_resolver(self) -> None:
        module = importlib.import_module("agent_review.git_context")

        self.assertTrue(hasattr(module, "resolve_scope"), "resolve_scope is missing")
        self.assertFalse(hasattr(module, "determine_review_scope"))
        self.assertEqual(
            tuple(inspect.signature(module.resolve_scope).parameters),
            ("context", "explicit_range", "paths", "output_dir"),
        )

    def test_dirty_default_scope_uses_head_and_lists_all_changed_paths(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        self.assertTrue(
            hasattr(module, "resolve_scope"),
            "resolve_scope is not implemented",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("unstaged\n", encoding="utf-8")
            (repo / "staged.txt").write_text("staged\n", encoding="utf-8")
            fixture_git(repo, "add", "staged.txt")
            (repo / "untracked.txt").write_text("untracked secret\n", encoding="utf-8")
            head = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()

            context = module.inspect_repository(repo)
            scope = module.resolve_scope(context)

        self.assertEqual(scope.kind, "working_tree")
        self.assertEqual(scope.label, "working-tree:HEAD")
        self.assertEqual(scope.snapshot_revision, head)
        self.assertEqual(
            scope.changed_paths,
            ("staged.txt", "tracked.txt", "untracked.txt"),
        )
        self.assertEqual(scope.paths, ())

    def test_finding_11_revision_path_is_checked_in_snapshot_tree(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            legacy = repo / "legacy"
            legacy.mkdir()
            (legacy / "code.py").write_text("target\n", encoding="utf-8")
            fixture_git(repo, "add", "legacy/code.py")
            fixture_git(repo, "commit", "-q", "-m", "target with legacy")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            fixture_git(repo, "rm", "-q", "legacy/code.py")
            fixture_git(repo, "commit", "-q", "-m", "remove legacy")
            self.assertFalse(legacy.exists())

            scope = module.resolve_scope(
                module.inspect_repository(repo),
                explicit_range=f"{base}..{target}",
                paths=("legacy",),
            )

        self.assertEqual(scope.snapshot_revision, target)
        self.assertEqual(scope.paths, ("legacy",))
        self.assertEqual(scope.changed_paths, ("legacy/code.py",))

    def test_finding_11_revision_root_path_matches_snapshot_tree(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))

            scope = module.resolve_scope(
                module.inspect_repository(repo),
                explicit_range="HEAD",
                paths=(".",),
            )

        self.assertEqual(scope.paths, (".",))
        self.assertIn("tracked.txt", scope.changed_paths)

    def test_unstaged_rename_records_both_add_delete_candidates(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").rename(repo / "renamed.txt")

            scope = module.resolve_scope(module.inspect_repository(repo))

        self.assertEqual(scope.changed_paths, ("renamed.txt", "tracked.txt"))
        self.assertEqual(
            scope.rename_source_paths, ("tracked.txt",)
        )
        self.assertEqual(
            scope.rename_destination_paths, ("renamed.txt",)
        )

    def test_rename_candidates_cover_single_two_and_three_dot_ranges(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            fixture_git(repo, "mv", "tracked.txt", "renamed.txt")
            fixture_git(repo, "commit", "-q", "-m", "rename target")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            context = module.inspect_repository(repo)

            for explicit_range in (
                target,
                f"{base}..{target}",
                f"{base}...{target}",
            ):
                with self.subTest(explicit_range=explicit_range):
                    scope = module.resolve_scope(
                        context, explicit_range=explicit_range
                    )
                    self.assertEqual(
                        scope.rename_source_paths,
                        ("tracked.txt",),
                    )
                    self.assertEqual(
                        scope.rename_destination_paths,
                        ("renamed.txt",),
                    )

    def test_rename_candidate_inspection_failure_stops_scope_resolution_safely(
        self,
    ) -> None:
        module = importlib.import_module("agent_review.git_context")
        private_output = b"credentials-private TOKEN-MUST-NOT-LEAK"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("dirty\n", encoding="utf-8")
            context = module.inspect_repository(repo)
            original = module._isolated_git

            def fail_raw(repo_path: Path, *args: str):
                if "--raw" in args:
                    return module.GitResult(
                        args=("git", "candidate-inspection"),
                        returncode=1,
                        stdout=private_output,
                        stderr=private_output,
                    )
                return original(repo_path, *args)

            with mock.patch.object(module, "_isolated_git", side_effect=fail_raw):
                with self.assertRaises(module.GitCommandError) as raised:
                    module.resolve_scope(context)

        self.assertNotIn(private_output.decode(), str(raised.exception))

    def test_malformed_or_unknown_raw_data_fails_closed_without_path(
        self,
    ) -> None:
        module = importlib.import_module("agent_review.git_context")
        private_path = b"credentials-private-MUST-NOT-LEAK"

        raw_cases = {
            "malformed": b"malformed metadata\0" + private_path + b"\0",
            **{
                status.decode(): (
                    b":100644 100644 "
                    + b"a" * 40
                    + b" "
                    + b"b" * 40
                    + b" "
                    + status
                    + b"\0"
                    + private_path
                    + b"\0"
                )
                for status in (b"X", b"B", b"R100")
            },
        }
        for label, raw in raw_cases.items():
            with self.subTest(label=label):
                with self.assertRaises(module.GitCommandError) as raised:
                    module._raw_blob_endpoints(raw)
                self.assertNotIn(private_path.decode(), str(raised.exception))

    def test_finding_07_raw_unmerged_status_is_accepted_for_preflight(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        raw = (
            b":100644 100644 "
            + b"a" * 40
            + b" "
            + b"b" * 40
            + b" U\0conflicted.py\0"
        )

        sources, destinations = module._raw_blob_endpoints(raw)

        self.assertEqual(sources, ())
        self.assertEqual(destinations, (("conflicted.py", "b" * 40),))
        self.assertFalse(hasattr(module, "_raw_rename_endpoints"))

    def test_clean_ahead_of_upstream_uses_three_dot_range(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            branch = fixture_git(repo, "branch", "--show-current").stdout.strip().decode()
            fixture_git(repo, "branch", "upstream-base", "HEAD")
            fixture_git(repo, "branch", "--set-upstream-to=upstream-base", branch)
            (repo / "tracked.txt").write_text("ahead\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "ahead")
            head = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            upstream = fixture_git(
                repo, "rev-parse", "upstream-base"
            ).stdout.strip().decode()

            with mock.patch.object(
                module, "_isolated_git", wraps=module._isolated_git
            ) as isolated_git:
                try:
                    scope = module.resolve_scope(module.inspect_repository(repo))
                except module.ReviewRangeUnavailable as error:
                    self.fail(f"clean upstream range was not selected: {error}")

        self.assertEqual(scope.kind, "three_dot")
        self.assertEqual(scope.label, "@{upstream}...HEAD")
        self.assertEqual(scope.range_spec, "@{upstream}...HEAD")
        self.assertEqual(scope.snapshot_revision, head)
        self.assertEqual(scope.changed_paths, ("tracked.txt",))
        self.assertIn(
            mock.call(
                repo.resolve(), "rev-list", "--count", f"{upstream}..{head}"
            ),
            isolated_git.call_args_list,
        )

    def test_clean_without_upstream_uses_previous_commit(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("second\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "second")

            try:
                scope = module.resolve_scope(module.inspect_repository(repo))
            except module.ReviewRangeUnavailable as error:
                self.fail(f"previous-commit range was not selected: {error}")

        self.assertEqual(scope.kind, "two_dot")
        self.assertEqual(scope.label, "HEAD^..HEAD")
        self.assertEqual(scope.range_spec, "HEAD^..HEAD")
        self.assertEqual(scope.changed_paths, ("tracked.txt",))

    def test_clean_root_commit_uses_single_commit_scope(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))

            try:
                scope = module.resolve_scope(module.inspect_repository(repo))
            except module.ReviewRangeUnavailable as error:
                self.fail(f"root-commit range was not selected: {error}")

        self.assertEqual(scope.kind, "single_commit")
        self.assertEqual(scope.label, "HEAD")
        self.assertEqual(scope.range_spec, "HEAD")
        self.assertEqual(scope.changed_paths, ("tracked.txt",))

    def test_repository_without_commits_has_no_review_range(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir), commit=False)

            with self.assertRaisesRegex(
                module.ReviewRangeUnavailable, "repository has no commits"
            ):
                module.resolve_scope(module.inspect_repository(repo))

    def test_invalid_explicit_ranges_are_rejected(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        self.assertTrue(
            hasattr(module, "InvalidReviewRange"),
            "InvalidReviewRange is not implemented",
        )
        invalid_ranges = (
            "",
            "HEAD..",
            "..HEAD",
            "HEAD....HEAD",
            "HEAD HEAD",
            "--all",
            "HEAD^@",
            "HEAD:tracked.txt",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            context = module.inspect_repository(repo)

            for review_range in invalid_ranges:
                with self.subTest(review_range=review_range):
                    with self.assertRaises(module.InvalidReviewRange):
                        module.resolve_scope(
                            context, explicit_range=review_range
                        )

    def test_explicit_ranges_resolve_non_head_target_snapshot(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "tracked.txt").write_text("target\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "target")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "later.txt").write_text("later\n", encoding="utf-8")
            fixture_git(repo, "add", "later.txt")
            fixture_git(repo, "commit", "-q", "-m", "later head")
            context = module.inspect_repository(repo)

            for operator, expected_kind in (
                ("..", "two_dot"),
                ("...", "three_dot"),
            ):
                review_range = f"{base}{operator}{target}"
                with self.subTest(review_range=review_range):
                    try:
                        scope = module.resolve_scope(
                            context, explicit_range=review_range
                        )
                    except module.ReviewRangeUnavailable as error:
                        self.fail(f"valid explicit range was rejected: {error}")
                    self.assertEqual(scope.kind, expected_kind)
                    self.assertEqual(scope.label, review_range)
                    self.assertEqual(scope.snapshot_revision, target)
                    self.assertEqual(scope.changed_paths, ("tracked.txt",))

    def test_explicit_single_commit_resolves_that_snapshot(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "later.txt").write_text("later\n", encoding="utf-8")
            fixture_git(repo, "add", "later.txt")
            fixture_git(repo, "commit", "-q", "-m", "later head")

            try:
                scope = module.resolve_scope(
                    module.inspect_repository(repo), explicit_range=target
                )
            except module.ReviewRangeUnavailable as error:
                self.fail(f"valid explicit commit was rejected: {error}")

        self.assertEqual(scope.kind, "single_commit")
        self.assertEqual(scope.label, target)
        self.assertEqual(scope.snapshot_revision, target)
        self.assertEqual(scope.changed_paths, ("tracked.txt",))

    def test_paths_outside_missing_or_under_output_roots_are_rejected(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        self.assertTrue(
            hasattr(module, "InvalidReviewPath"),
            "InvalidReviewPath is not implemented",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            outside = parent / "outside.txt"
            outside.write_text("outside\n", encoding="utf-8")
            (repo / ".agent-review").mkdir()
            (repo / ".agent-review" / "result.md").write_text(
                "artifact\n", encoding="utf-8"
            )
            (repo / "artifacts").mkdir()
            (repo / "artifacts" / "result.md").write_text(
                "artifact\n", encoding="utf-8"
            )
            context = module.inspect_repository(repo)
            invalid_paths = (
                str(outside),
                "../outside.txt",
                "missing.txt",
                ".agent-review",
                ".agent-review/result.md",
                "artifacts",
                "artifacts/result.md",
            )

            for review_path in invalid_paths:
                with self.subTest(review_path=review_path):
                    with self.assertRaises(module.InvalidReviewPath):
                        module.resolve_scope(
                            context,
                            paths=(review_path,),
                            output_dir=repo / "artifacts",
                        )

    def test_output_paths_remain_in_status_but_are_excluded_from_scope(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".agent-review").mkdir()
            (repo / ".agent-review" / "result.md").write_text(
                "old default output\n", encoding="utf-8"
            )
            (repo / "artifacts").mkdir()
            (repo / "artifacts" / "result.md").write_text(
                "old selected output\n", encoding="utf-8"
            )
            fixture_git(repo, "add", ".agent-review", "artifacts")
            fixture_git(repo, "commit", "-q", "-m", "tracked outputs")
            (repo / "tracked.txt").write_text("review me\n", encoding="utf-8")
            (repo / ".agent-review" / "result.md").write_text(
                "new default output\n", encoding="utf-8"
            )
            (repo / "artifacts" / "result.md").write_text(
                "new selected output\n", encoding="utf-8"
            )

            context = module.inspect_repository(repo)
            scope = module.resolve_scope(
                context, output_dir=repo / "artifacts"
            )

        self.assertEqual(
            context.status.unstaged_paths,
            (".agent-review/result.md", "artifacts/result.md", "tracked.txt"),
        )
        self.assertEqual(scope.changed_paths, ("tracked.txt",))
        self.assertEqual(scope.excluded_paths, (".agent-review", "artifacts"))

    def test_symlink_output_excludes_lexical_path_and_repo_target(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            actual_output = repo / "actual-output"
            actual_output.mkdir()
            (actual_output / "result.md").write_text(
                "selected output\n", encoding="utf-8"
            )
            output_link = repo / "output-link"
            output_link.symlink_to("actual-output", target_is_directory=True)
            (repo / "tracked.txt").write_text("review me\n", encoding="utf-8")
            context = module.inspect_repository(repo)

            scope = module.resolve_scope(context, output_dir=output_link)
            outside_scope = module.resolve_scope(
                context, output_dir=parent / "outside-output"
            )
            relative_outside_scope = module.resolve_scope(
                context, output_dir="../outside-output"
            )

            with self.assertRaises(module.InvalidReviewPath):
                module.resolve_scope(context, output_dir=repo)

        self.assertEqual(
            scope.excluded_paths,
            (".agent-review", "output-link", "actual-output"),
        )
        self.assertEqual(scope.changed_paths, ("tracked.txt",))
        self.assertEqual(outside_scope.excluded_paths, (".agent-review",))
        self.assertEqual(relative_outside_scope.excluded_paths, (".agent-review",))

    def test_excluded_matching_casefolds_without_expanding_includes(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        changed = (
            "Selected-Output/result.md",
            "Src/app.py",
            "src/other.py",
        )

        self.assertEqual(
            module._filter_paths(changed, (), ("selected-output",)),
            ("Src/app.py", "src/other.py"),
        )
        self.assertEqual(
            module._filter_paths(changed, ("Src",), ()),
            ("Src/app.py",),
        )
        self.assertEqual(
            module._git_pathspecs(("Src",), ("selected-output",)),
            (
                ":(top,literal)Src",
                ":(top,exclude,icase,literal)selected-output",
            ),
        )
        scope = module.ReviewScope(
            root=Path("/repo"),
            kind="working_tree",
            label="working-tree:HEAD",
            snapshot_revision="a" * 40,
            changed_paths=changed,
            paths=(),
            range_spec="HEAD",
            diff_revision="a" * 40,
            excluded_paths=("selected-output",),
        )
        with self.assertRaises(module.InvalidReviewPath):
            module._normalize_diff_paths(
                scope, ("Selected-Output/result.md",)
            )

    def test_case_variant_output_review_path_is_rejected(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            (root / "Selected-Output").mkdir()

            with self.assertRaises(module.InvalidReviewPath):
                module._normalize_review_paths(
                    root,
                    ("Selected-Output",),
                    ("selected-output",),
                )

    def test_case_variant_output_is_absent_from_working_and_revision_diffs(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        output_marker = b"CASE VARIANT OUTPUT MUST NOT ENTER DIFF"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            output = repo / "Selected-Output/result.md"
            output.parent.mkdir()
            output.write_text("old output\n", encoding="utf-8")
            fixture_git(repo, "add", "Selected-Output/result.md")
            fixture_git(repo, "commit", "-q", "-m", "case output base")
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "tracked.txt").write_text("review target\n", encoding="utf-8")
            output.write_bytes(output_marker + b"\n")
            working_context = module.inspect_repository(repo)
            working_scope = module.resolve_scope(
                working_context, output_dir="selected-output"
            )
            working_diff = module.build_diff(
                working_scope, working_scope.changed_paths
            )

            fixture_git(repo, "add", "tracked.txt", "Selected-Output/result.md")
            fixture_git(repo, "commit", "-q", "-m", "case output target")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            revision_scope = module.resolve_scope(
                module.inspect_repository(repo),
                explicit_range=f"{base}..{target}",
                output_dir="selected-output",
            )
            revision_diff = module.build_diff(
                revision_scope, revision_scope.changed_paths
            )

        self.assertEqual(working_scope.changed_paths, ("tracked.txt",))
        self.assertEqual(revision_scope.changed_paths, ("tracked.txt",))
        self.assertIn(b"review target", working_diff)
        self.assertIn(b"review target", revision_diff)
        self.assertNotIn(output_marker, working_diff)
        self.assertNotIn(output_marker, revision_diff)

    def test_path_filter_is_normalized_and_applied_to_range_calculation(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "src").mkdir()
            (repo / "docs").mkdir()
            (repo / "src" / "code.py").write_text("old src\n", encoding="utf-8")
            (repo / "docs" / "guide.md").write_text("old docs\n", encoding="utf-8")
            fixture_git(repo, "add", "src", "docs")
            fixture_git(repo, "commit", "-q", "-m", "add scoped files")
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "src" / "code.py").write_text("new src\n", encoding="utf-8")
            (repo / "docs" / "guide.md").write_text("new docs\n", encoding="utf-8")
            fixture_git(repo, "add", "src", "docs")
            fixture_git(repo, "commit", "-q", "-m", "change both")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()

            scope = module.resolve_scope(
                module.inspect_repository(repo),
                explicit_range=f"{base}..{target}",
                paths=("src/./",),
            )
            diff = module.build_diff(scope, scope.changed_paths)

        self.assertEqual(scope.paths, ("src",))
        self.assertEqual(scope.changed_paths, ("src/code.py",))
        self.assertIn(b"new src", diff)
        self.assertNotIn(b"new docs", diff)

    def test_repo_symlink_path_filter_preserves_lexical_path(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "scoped-link").symlink_to("tracked.txt")

            scope = module.resolve_scope(
                module.inspect_repository(repo), paths=(repo / "scoped-link",)
            )

        self.assertEqual(scope.paths, ("scoped-link",))
        self.assertEqual(scope.changed_paths, ("scoped-link",))


class ObjectStorageProbeTests(unittest.TestCase):
    def test_revision_scope_skips_the_object_storage_probe(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("second\n", encoding="utf-8")
            fixture_git(repo, "commit", "-q", "-am", "second")
            context = module.inspect_repository(repo)

            calls: list[tuple[str, ...]] = []
            original = module._isolated_git

            def recording(root, *args, **kwargs):
                calls.append(args)
                return original(root, *args, **kwargs)

            with mock.patch.object(module, "_isolated_git", recording):
                module.resolve_scope(context, explicit_range="HEAD~1..HEAD")

        self.assertFalse(
            [args for args in calls if "--show-object-format" in args],
            "revision scope probed object storage it never uses",
        )

    def test_working_tree_scope_still_resolves_object_storage(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "untracked.txt").write_text("new\n", encoding="utf-8")

            scope = module.resolve_scope(module.inspect_repository(repo))

        self.assertIsNotNone(scope.object_directory)
        self.assertEqual(scope.object_format, "sha1")


class BuildDiffTests(unittest.TestCase):
    def test_untracked_diff_supports_path_with_pathspec_magic_prefix(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ":colon.txt").write_text(
                "pathspec magic prefix\n", encoding="utf-8"
            )
            scope = module.resolve_scope(module.inspect_repository(repo))

            diff = module.build_diff(scope, scope.changed_paths)

        self.assertIn(b"pathspec magic prefix", diff)

    def test_finding_04_untracked_diff_supports_colon_object_path(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir) / "parent:with-colon"
            parent.mkdir()
            repo = initialize_repository(parent)
            (repo / "untracked.txt").write_text(
                "colon repository\n", encoding="utf-8"
            )
            scope = module.resolve_scope(module.inspect_repository(repo))

            diff = module.build_diff(scope, scope.changed_paths)

        self.assertIn(b"colon repository", diff)

    def test_finding_04_untracked_diff_supports_sha256_repository(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir) / "repo"
            initialized = subprocess.run(
                ["git", "init", "-q", "--object-format=sha256", repo],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            if initialized.returncode != 0:
                self.skipTest("Git does not support SHA-256 repositories")
            fixture_git(repo, "config", "--local", "user.name", "AgentReview Tests")
            fixture_git(
                repo,
                "config",
                "--local",
                "user.email",
                "agent-review@example.invalid",
            )
            (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "sha256 base")
            (repo / "untracked.txt").write_text(
                "sha256 repository\n", encoding="utf-8"
            )
            scope = module.resolve_scope(module.inspect_repository(repo))

            diff = module.build_diff(scope, scope.changed_paths)

        self.assertIn(b"sha256 repository", diff)

    def test_working_tree_rename_lists_old_and_new_paths_as_delete_and_add(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            fixture_git(repo, "mv", "tracked.txt", "renamed.txt")
            context = module.inspect_repository(repo)
            scope = module.resolve_scope(context)

            diff = module.build_diff(scope, scope.changed_paths)

        self.assertEqual(context.status.staged_paths, ("renamed.txt", "tracked.txt"))
        self.assertEqual(scope.changed_paths, ("renamed.txt", "tracked.txt"))
        self.assertEqual(
            scope.rename_source_paths, ("tracked.txt",)
        )
        self.assertEqual(
            scope.rename_destination_paths, ("renamed.txt",)
        )
        self.assertIn(b"deleted file mode", diff)
        self.assertIn(b"new file mode", diff)
        self.assertIn(b"--- a/tracked.txt", diff)
        self.assertIn(b"+++ b/renamed.txt", diff)
        self.assertNotIn(b"rename from", diff)
        self.assertNotIn(b"rename to", diff)

    def test_revision_range_rename_lists_old_and_new_paths_as_delete_and_add(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            fixture_git(repo, "mv", "tracked.txt", "renamed.txt")
            fixture_git(repo, "commit", "-q", "-m", "rename tracked file")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            scope = module.resolve_scope(
                module.inspect_repository(repo),
                explicit_range=f"{base}..{target}",
            )

            diff = module.build_diff(scope, scope.changed_paths)

        self.assertEqual(scope.changed_paths, ("renamed.txt", "tracked.txt"))
        self.assertEqual(
            scope.rename_source_paths, ("tracked.txt",)
        )
        self.assertEqual(
            scope.rename_destination_paths, ("renamed.txt",)
        )
        self.assertIn(b"deleted file mode", diff)
        self.assertIn(b"new file mode", diff)
        self.assertIn(b"--- a/tracked.txt", diff)
        self.assertIn(b"+++ b/renamed.txt", diff)
        self.assertNotIn(b"rename from", diff)
        self.assertNotIn(b"rename to", diff)

    def test_explicit_single_merge_uses_reproducible_first_parent_diff(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            main_branch = fixture_git(
                repo, "branch", "--show-current"
            ).stdout.strip().decode()
            fixture_git(repo, "branch", "feature", "HEAD")
            fixture_git(repo, "checkout", "-q", "feature")
            (repo / "feature.txt").write_text("FEATURE SIDE\n", encoding="utf-8")
            fixture_git(repo, "add", "feature.txt")
            fixture_git(repo, "commit", "-q", "-m", "feature side")
            fixture_git(repo, "checkout", "-q", main_branch)
            (repo / "main.txt").write_text("main side\n", encoding="utf-8")
            fixture_git(repo, "add", "main.txt")
            fixture_git(repo, "commit", "-q", "-m", "main side")
            fixture_git(repo, "merge", "-q", "--no-ff", "feature", "-m", "merge")
            merge_commit = fixture_git(
                repo, "rev-parse", "HEAD"
            ).stdout.strip().decode()
            fixture_git(repo, "branch", "review-merge", merge_commit)
            scope = module.resolve_scope(
                module.inspect_repository(repo), explicit_range="review-merge"
            )
            (repo / "later.txt").write_text("LATER REF TARGET\n", encoding="utf-8")
            fixture_git(repo, "add", "later.txt")
            fixture_git(repo, "commit", "-q", "-m", "move ref target")
            fixture_git(repo, "branch", "-f", "review-merge", "HEAD")

            diff = module.build_diff(scope, scope.changed_paths)

        self.assertEqual(scope.snapshot_revision, merge_commit)
        self.assertEqual(scope.changed_paths, ("feature.txt",))
        self.assertIn(b"+FEATURE SIDE", diff)
        self.assertNotIn(b"LATER REF TARGET", diff)

    def test_working_tree_diff_preserves_cancelled_staged_and_unstaged_layers(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("INDEX STATE B\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
            scope = module.resolve_scope(module.inspect_repository(repo))

            first_diff = module.build_diff(scope, scope.changed_paths)
            second_diff = module.build_diff(scope, scope.changed_paths)

        staged_header = b"=== AgentReview staged changes (HEAD -> index) ===\n"
        unstaged_header = (
            b"=== AgentReview unstaged changes (index -> working tree) ===\n"
        )
        self.assertEqual(first_diff, second_diff)
        self.assertIn(staged_header, first_diff)
        self.assertIn(unstaged_header, first_diff)
        staged_section, unstaged_section = first_diff.split(unstaged_header, 1)
        self.assertIn(b"+INDEX STATE B", staged_section)
        self.assertIn(b"-INDEX STATE B", unstaged_section)

    def test_working_tree_diff_labels_staged_only_changes(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("STAGED ONLY\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            scope = module.resolve_scope(module.inspect_repository(repo))

            diff = module.build_diff(scope, scope.changed_paths)

        unstaged_header = (
            b"=== AgentReview unstaged changes (index -> working tree) ===\n"
        )
        staged_section, unstaged_section = diff.split(unstaged_header, 1)
        self.assertIn(b"+STAGED ONLY", staged_section)
        self.assertNotIn(b"STAGED ONLY", unstaged_section)

    def test_working_tree_diff_labels_unstaged_only_changes(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("UNSTAGED ONLY\n", encoding="utf-8")
            scope = module.resolve_scope(module.inspect_repository(repo))

            diff = module.build_diff(scope, scope.changed_paths)

        unstaged_header = (
            b"=== AgentReview unstaged changes (index -> working tree) ===\n"
        )
        staged_section, unstaged_section = diff.split(unstaged_header, 1)
        self.assertNotIn(b"UNSTAGED ONLY", staged_section)
        self.assertIn(b"+UNSTAGED ONLY", unstaged_section)

    def test_repo_root_path_filter_allows_changed_file_diff(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("ROOT FILTER CHANGE\n", encoding="utf-8")
            scope = module.resolve_scope(
                module.inspect_repository(repo), paths=(".",)
            )

            try:
                diff = module.build_diff(scope, scope.changed_paths)
            except module.InvalidReviewPath as error:
                self.fail(f"repository-root path filter rejected a changed file: {error}")

        self.assertEqual(scope.paths, (".",))
        self.assertEqual(scope.changed_paths, ("tracked.txt",))
        self.assertIn(b"ROOT FILTER CHANGE", diff)

    def test_working_tree_diff_uses_staged_and_unstaged_git_commands(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
            scope = module.resolve_scope(module.inspect_repository(repo))
            staged_result = module.GitResult(
                args=(), returncode=0, stdout=b"staged diff\n", stderr=b""
            )
            unstaged_result = module.GitResult(
                args=(), returncode=0, stdout=b"unstaged diff\n", stderr=b""
            )

            with mock.patch.object(
                module,
                "_isolated_git",
                side_effect=(staged_result, unstaged_result),
            ) as isolated_git:
                diff = module.build_diff(scope, ("tracked.txt",))

        self.assertEqual(
            diff,
            b"=== AgentReview staged changes (HEAD -> index) ===\n"
            b"staged diff\n"
            b"=== AgentReview unstaged changes (index -> working tree) ===\n"
            b"unstaged diff\n"
            b"=== AgentReview new untracked files ===\n",
        )
        self.assertEqual(
            isolated_git.call_args_list,
            [
                mock.call(
                    repo.resolve(),
                    "diff",
                    "--binary",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-renames",
                    "--cached",
                    "HEAD",
                    "--",
                    ":(top,literal)tracked.txt",
                    ":(top,exclude,icase,literal).agent-review",
                ),
                mock.call(
                    repo.resolve(),
                    "diff",
                    "--binary",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-renames",
                    "--",
                    ":(top,literal)tracked.txt",
                    ":(top,exclude,icase,literal).agent-review",
                ),
            ],
        )

    def test_diff_accepts_changed_path_subset_and_omits_secret_file(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "public.txt").write_text("old public\n", encoding="utf-8")
            (repo / "secret.env").write_text("old secret\n", encoding="utf-8")
            fixture_git(repo, "add", "public.txt", "secret.env")
            fixture_git(repo, "commit", "-q", "-m", "review inputs")
            (repo / "public.txt").write_text("SAFE REVIEW CONTENT\n", encoding="utf-8")
            (repo / "secret.env").write_text(
                "SECRET MUST BE EXCLUDED\n", encoding="utf-8"
            )
            scope = module.resolve_scope(module.inspect_repository(repo))

            try:
                diff = module.build_diff(scope, ("public.txt",))
            except module.InvalidReviewPath as error:
                self.fail(f"safe changed-path subset was rejected: {error}")

        self.assertIn(b"SAFE REVIEW CONTENT", diff)
        self.assertNotIn(b"SECRET MUST BE EXCLUDED", diff)

    def test_diff_accepts_empty_included_paths_without_expanding_scope(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
            scope = module.resolve_scope(module.inspect_repository(repo))

            diff = module.build_diff(scope, ())

        self.assertEqual(diff, b"")

    def test_diff_accepts_deleted_file_from_changed_paths(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "deleted.txt").write_text("DELETE THIS CONTENT\n", encoding="utf-8")
            fixture_git(repo, "add", "deleted.txt")
            fixture_git(repo, "commit", "-q", "-m", "add deleted file")
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "deleted.txt").unlink()
            fixture_git(repo, "add", "deleted.txt")
            fixture_git(repo, "commit", "-q", "-m", "delete file")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            scope = module.resolve_scope(
                module.inspect_repository(repo),
                explicit_range=f"{base}..{target}",
            )

            try:
                diff = module.build_diff(scope, ("deleted.txt",))
            except module.InvalidReviewPath as error:
                self.fail(f"deleted changed path was rejected: {error}")

        self.assertIn(b"DELETE THIS CONTENT", diff)

    def test_diff_rejects_unsafe_or_out_of_scope_paths(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "public").mkdir()
            (repo / "private").mkdir()
            (repo / "public" / "code.py").write_text("old public\n", encoding="utf-8")
            (repo / "private" / "secret.py").write_text(
                "old private\n", encoding="utf-8"
            )
            fixture_git(repo, "add", "public", "private")
            fixture_git(repo, "commit", "-q", "-m", "scoped files")
            (repo / "public" / "code.py").write_text("new public\n", encoding="utf-8")
            (repo / "private" / "secret.py").write_text(
                "new private\n", encoding="utf-8"
            )
            scope = module.resolve_scope(
                module.inspect_repository(repo), paths=("public",)
            )
            invalid_paths = (
                str(repo / "public" / "code.py"),
                "../public/code.py",
                ".agent-review/result.md",
                "private/secret.py",
                "tracked.txt",
            )

            for included_path in invalid_paths:
                with self.subTest(included_path=included_path):
                    with self.assertRaises(module.InvalidReviewPath):
                        module.build_diff(scope, (included_path,))

    def test_finding_04_working_tree_diff_includes_untracked_without_mutating_git_state(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        self.assertTrue(hasattr(module, "build_diff"), "build_diff is not implemented")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "binary.dat").write_bytes(b"\x00old-binary\n")
            (repo / ".agent-review").mkdir()
            (repo / ".agent-review" / "result.md").write_text(
                "old artifact\n", encoding="utf-8"
            )
            fixture_git(repo, "add", "binary.dat", ".agent-review")
            fixture_git(repo, "commit", "-q", "-m", "binary and output")
            (repo / "tracked.txt").write_text("reviewed change\n", encoding="utf-8")
            (repo / "binary.dat").write_bytes(b"\x00new-binary\n")
            (repo / ".agent-review" / "result.md").write_text(
                "OUTPUT MUST NOT APPEAR\n", encoding="utf-8"
            )
            (repo / "untracked.dat").write_bytes(
                b"\x00UNTRACKED REVIEW CONTENT\n" * 16
            )
            scope = module.resolve_scope(module.inspect_repository(repo))
            status_before = fixture_git(
                repo, "status", "--porcelain=v2", "-z", "--untracked-files=all"
            ).stdout
            index_before = (repo / ".git" / "index").read_bytes()
            objects_before = tuple(
                sorted(
                    (
                        path.relative_to(repo / ".git" / "objects").as_posix(),
                        path.read_bytes(),
                    )
                    for path in (repo / ".git" / "objects").rglob("*")
                    if path.is_file()
                )
            )

            with mock.patch.object(
                module, "_isolated_git", wraps=module._isolated_git
            ) as isolated_git:
                diff = module.build_diff(scope, scope.changed_paths)
            index_after = (repo / ".git" / "index").read_bytes()
            status_after = fixture_git(
                repo, "status", "--porcelain=v2", "-z", "--untracked-files=all"
            ).stdout
            objects_after = tuple(
                sorted(
                    (
                        path.relative_to(repo / ".git" / "objects").as_posix(),
                        path.read_bytes(),
                    )
                    for path in (repo / ".git" / "objects").rglob("*")
                    if path.is_file()
                )
            )

        self.assertIn(b"reviewed change", diff)
        self.assertIn(b"GIT binary patch", diff)
        self.assertIn(b"=== AgentReview new untracked files ===\n", diff)
        self.assertIn(b"diff --git a/untracked.dat b/untracked.dat", diff)
        self.assertNotIn(b"OUTPUT MUST NOT APPEAR", diff)
        self.assertEqual(index_after, index_before)
        self.assertEqual(status_after, status_before)
        self.assertEqual(objects_after, objects_before)
        temporary_index_calls = [
            call
            for call in isolated_git.call_args_list
            if any(
                isinstance(argument, str) and argument.startswith("--git-dir=")
                for argument in call.args
            )
        ]
        self.assertEqual(len(temporary_index_calls), 3)

    def test_two_and_three_dot_diffs_use_non_head_target(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        self.assertTrue(hasattr(module, "build_diff"), "build_diff is not implemented")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "tracked.txt").write_text("target state\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "target")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "tracked.txt").write_text("later head state\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "later")
            context = module.inspect_repository(repo)

            for operator in ("..", "..."):
                with self.subTest(operator=operator):
                    scope = module.resolve_scope(
                        context, explicit_range=f"{base}{operator}{target}"
                    )
                    diff = module.build_diff(scope, scope.changed_paths)
                    self.assertIn(b"target state", diff)
                    self.assertNotIn(b"later head state", diff)

    def test_single_root_commit_diff_uses_show(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        self.assertTrue(hasattr(module, "build_diff"), "build_diff is not implemented")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            root_commit = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "later.txt").write_text("later head\n", encoding="utf-8")
            fixture_git(repo, "add", "later.txt")
            fixture_git(repo, "commit", "-q", "-m", "later")
            scope = module.resolve_scope(
                module.inspect_repository(repo), explicit_range=root_commit
            )

            diff = module.build_diff(scope, scope.changed_paths)

        self.assertIn(b"+base", diff)
        self.assertNotIn(b"later head", diff)

    def test_diff_uses_resolved_snapshot_when_explicit_ref_moves(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            fixture_git(repo, "branch", "review-base", "HEAD")
            (repo / "tracked.txt").write_text("captured target\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "captured target")
            fixture_git(repo, "branch", "review-target", "HEAD")
            (repo / "tracked.txt").write_text("moved target\n", encoding="utf-8")
            fixture_git(repo, "add", "tracked.txt")
            fixture_git(repo, "commit", "-q", "-m", "later")
            scope = module.resolve_scope(
                module.inspect_repository(repo),
                explicit_range="review-base..review-target",
            )
            fixture_git(repo, "branch", "-f", "review-target", "HEAD")

            diff = module.build_diff(scope, scope.changed_paths)

        self.assertIn(b"captured target", diff)
        self.assertNotIn(b"moved target", diff)


class GitIsolationIntegrationTests(unittest.TestCase):
    def test_finding_12_isolated_git_session_reuses_one_hooks_directory(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        from agent_review import snapshot

        created: list[str] = []
        original_temporary_directory = tempfile.TemporaryDirectory

        def tracked_temporary_directory(*args, **kwargs):
            prefix = kwargs.get("prefix", args[0] if args else None)
            if prefix == "agent-review-hooks-":
                created.append(prefix)
            return original_temporary_directory(*args, **kwargs)

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            with mock.patch.object(
                module.tempfile,
                "TemporaryDirectory",
                side_effect=tracked_temporary_directory,
            ):
                with module.isolated_git_session():
                    first = module._isolated_git(repo, "status", "--porcelain")
                    second = snapshot._git_result(repo, "diff", "--quiet")

        self.assertEqual(first.returncode, 0)
        self.assertEqual(second.returncode, 0)
        self.assertEqual(created, ["agent-review-hooks-"])

    def test_repository_git_config_cannot_execute_commands_or_mutate_state(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            marker_dir = repo / "markers"
            script_dir = repo / "configured-commands"
            hooks_dir = repo / "configured-hooks"
            marker_dir.mkdir()
            script_dir.mkdir()
            hooks_dir.mkdir()

            def marker_script(path: Path, marker: Path) -> None:
                path.write_text(
                    "#!/bin/sh\n"
                    f": > {shlex.quote(str(marker))}\n"
                    "exit 1\n",
                    encoding="utf-8",
                )
                path.chmod(0o755)

            fsmonitor_marker = marker_dir / "fsmonitor"
            external_marker = marker_dir / "external"
            textconv_marker = marker_dir / "textconv"
            hook_marker = marker_dir / "hook"
            fsmonitor = script_dir / "fsmonitor.sh"
            external = script_dir / "external.sh"
            textconv = script_dir / "textconv.sh"
            hook = hooks_dir / "post-index-change"
            marker_script(fsmonitor, fsmonitor_marker)
            marker_script(external, external_marker)
            marker_script(textconv, textconv_marker)
            marker_script(hook, hook_marker)
            (repo / ".gitattributes").write_text(
                "tracked.txt diff=marked\n", encoding="utf-8"
            )
            (repo / "tracked.txt").write_text("safety change\n", encoding="utf-8")
            fixture_git(
                repo,
                "add",
                "tracked.txt",
                ".gitattributes",
                "configured-commands",
                "configured-hooks",
            )
            fixture_git(repo, "commit", "-q", "-m", "configured commands")
            fixture_git(repo, "config", "--local", "core.fsmonitor", str(fsmonitor))
            fixture_git(repo, "config", "--local", "diff.external", str(external))
            fixture_git(
                repo, "config", "--local", "diff.marked.textconv", str(textconv)
            )
            fixture_git(repo, "config", "--local", "core.hooksPath", str(hooks_dir))
            index_path = repo / ".git" / "index"
            index_before = index_path.read_bytes()
            tracked_before = (repo / "tracked.txt").read_bytes()

            context = module.inspect_repository(repo)
            scope = module.resolve_scope(context)
            diff = module.build_diff(scope, scope.changed_paths)

            self.assertEqual(index_path.read_bytes(), index_before)
            self.assertEqual((repo / "tracked.txt").read_bytes(), tracked_before)
            self.assertIn(b"safety change", diff)
            for marker in (
                fsmonitor_marker,
                external_marker,
                textconv_marker,
                hook_marker,
            ):
                with self.subTest(marker=marker.name):
                    self.assertFalse(marker.exists(), f"unsafe command ran: {marker}")

    def test_finding_04_untracked_diff_does_not_run_clean_filter(self) -> None:
        module = importlib.import_module("agent_review.git_context")
        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            marker = parent / "clean-filter-ran"
            filter_script = parent / "clean-filter.sh"
            filter_script.write_text(
                "#!/bin/sh\n"
                f": > {shlex.quote(str(marker))}\n"
                "cat\n",
                encoding="utf-8",
            )
            filter_script.chmod(0o755)
            (repo / ".gitattributes").write_text(
                "*.txt filter=untrusted\n", encoding="utf-8"
            )
            fixture_git(repo, "add", ".gitattributes")
            fixture_git(repo, "commit", "-q", "-m", "filter attributes")
            fixture_git(
                repo,
                "config",
                "--local",
                "filter.untrusted.clean",
                str(filter_script),
            )
            (repo / "untracked.txt").write_text(
                "review content\n", encoding="utf-8"
            )
            scope = module.resolve_scope(module.inspect_repository(repo))
            marker.unlink(missing_ok=True)

            diff = module.build_diff(scope, scope.changed_paths)
            clean_filter_ran = marker.exists()

        self.assertFalse(clean_filter_ran)
        self.assertIn(b"diff --git a/untracked.txt b/untracked.txt", diff)


if __name__ == "__main__":
    unittest.main()
