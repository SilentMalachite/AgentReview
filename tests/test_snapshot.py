from dataclasses import FrozenInstanceError
import importlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock


def exception_chain_text(error: BaseException) -> str:
    values: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        values.append(str(current))
        current = current.__cause__ or current.__context__
    return "\n".join(values)


def fixture_git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", repo, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )


def initialize_repository(parent: Path) -> Path:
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
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    fixture_git(repo, "add", "tracked.txt")
    fixture_git(repo, "commit", "-q", "-m", "initial")
    return repo


class BlobBatchTimeoutTests(unittest.TestCase):
    def test_blob_batch_read_times_out_instead_of_hanging(self) -> None:
        module = importlib.import_module("agent_review.snapshot")
        from agent_review.git_context import ReviewScope

        with tempfile.TemporaryDirectory() as temp_dir:
            scope = ReviewScope(
                root=Path(temp_dir),
                kind="working_tree",
                label="working-tree:HEAD",
                snapshot_revision="a" * 40,
                changed_paths=(),
                paths=(),
                range_spec="HEAD",
                diff_revision="a" * 40,
            )
            outcome: dict[str, BaseException | None] = {}

            def stalled_command(disabled_hooks: Path, *args: str) -> list[str]:
                return [
                    sys.executable,
                    "-c",
                    "import time; time.sleep(20)",
                ]

            def worker() -> None:
                try:
                    with module._blob_batch_reader(scope) as read_blob:
                        read_blob("b" * 40)
                except BaseException as error:  # noqa: BLE001 - recorded for assertions
                    outcome["error"] = error
                else:
                    outcome["error"] = None

            with mock.patch.object(
                module, "BLOB_BATCH_READ_TIMEOUT_SECONDS", 0.5, create=True
            ), mock.patch.object(module, "_git_command", stalled_command):
                worker_thread = threading.Thread(target=worker, daemon=True)
                worker_thread.start()
                worker_thread.join(timeout=10.0)

            self.assertFalse(
                worker_thread.is_alive(),
                "blob batch read hung past its timeout",
            )
            self.assertIsInstance(outcome["error"], module.SnapshotError)


class SensitivePathTests(unittest.TestCase):
    def test_finding_05_env_suffix_and_infix_are_sensitive_without_env_py_false_positives(self) -> None:
        from agent_review import snapshot

        for path in ("production.env", "app.env", "staging.env.local"):
            with self.subTest(path=path):
                self.assertTrue(snapshot.is_sensitive_path(path))
        for path in ("env.py", "environment.py"):
            with self.subTest(path=path):
                self.assertFalse(snapshot.is_sensitive_path(path))

    def test_sensitive_path_contract_is_casefolded_and_conservative(self) -> None:
        try:
            module = importlib.import_module("agent_review.snapshot")
        except ModuleNotFoundError:
            self.fail("agent_review.snapshot is not implemented")

        sensitive = (
            ".env",
            ".ENV.local",
            "nested/private.PEM",
            "TLS.KEY",
            "archive.p12",
            "archive.PFX",
            "id_rsa",
            "id_RSA.backup",
            "id_dsa_test",
            "id_ecdsa-old",
            "id_ED25519.pub",
            "credentials",
            "Credentials.prod.json",
            "secrets.json",
            "secrets-backup",
            ".SSH/config",
            "nested/.Aws/credentials",
            ".gnupg/private-keys-v1.d/key",
        )
        safe = (
            "environment.py",
            "public.pem.txt",
            "mycredentials.txt",
            "src/secretary.py",
            "docs/rsa_identifier.md",
        )

        for path in sensitive:
            with self.subTest(path=path):
                self.assertTrue(module.is_sensitive_path(path))
        for path in safe:
            with self.subTest(path=path):
                self.assertFalse(module.is_sensitive_path(path))

        self.assertEqual(
            module.SECRET_NAMES,
            {
                ".env",
                "id_rsa",
                "id_dsa",
                "id_ecdsa",
                "id_ed25519",
                "credentials",
                "credentials.json",
                "secrets",
                "secrets.json",
            },
        )
        self.assertEqual(module.SECRET_SUFFIXES, (".pem", ".key", ".p12", ".pfx"))
        self.assertEqual(module.SECRET_DIRS, {".ssh", ".aws", ".gnupg"})

    def test_filter_returns_only_safe_paths_and_aggregate_counts(self) -> None:
        module = importlib.import_module("agent_review.snapshot")
        from agent_review.git_context import ReviewScope

        scope = ReviewScope(
            root=Path("/repo"),
            kind="working_tree",
            label="working-tree:HEAD",
            snapshot_revision="a" * 40,
            changed_paths=(
                ".agents/skill.md",
                ".env.local",
                "AGENTS.md",
                "src/app.py",
            ),
            paths=(),
            range_spec="HEAD",
            diff_revision="a" * 40,
        )

        result = module.filter_sensitive_review_paths(
            scope, ("docs/guide.md", "secrets.json")
        )

        self.assertEqual(scope.rename_source_paths, ())
        self.assertEqual(scope.rename_destination_paths, ())
        self.assertEqual(result.diff_paths, ("src/app.py",))
        self.assertEqual(result.context_paths, ("docs/guide.md",))
        self.assertEqual(result.skipped_sensitive_count, 2)
        self.assertEqual(result.skipped_execution_config_count, 1)
        self.assertEqual(result.skipped_project_instruction_count, 1)
        self.assertEqual(
            tuple((item.path, item.reason) for item in result.dropped),
            (
                (".agents/skill.md", "execution-config"),
                (".env.local", "sensitive"),
                ("AGENTS.md", "project-instruction"),
                ("secrets.json", "sensitive"),
            ),
        )
        rendered = repr(result)
        self.assertNotIn(".env.local", rendered)
        self.assertNotIn("secrets.json", rendered)

    def test_secret_markers_in_any_path_component_are_never_materialized_or_context(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        secret_files = {
            "credentials-prod/token.txt": "COMPONENT CREDENTIAL SECRET\n",
            "secrets-store/AGENTS.md": "COMPONENT INSTRUCTION SECRET\n",
            ".env.d/value.txt": "COMPONENT ENV SECRET\n",
        }
        for relative in secret_files:
            with self.subTest(relative=relative):
                self.assertTrue(snapshot.is_sensitive_path(relative))

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            for relative, content in secret_files.items():
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            fixture_git(repo, "add", ".")
            fixture_git(repo, "commit", "-q", "-m", "component secrets")
            (repo / "tracked.txt").write_text("safe dirty content\n", encoding="utf-8")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)

            for relative, secret_content in secret_files.items():
                with self.subTest(context=relative):
                    with self.assertRaises(snapshot.SensitiveContextError) as raised:
                        snapshot.resolve_context_paths(
                            context, scope, extra_contexts=(relative,)
                        )
                    rendered = str(raised.exception)
                    self.assertNotIn(relative, rendered)
                    self.assertNotIn(secret_content.strip(), rendered)

            with snapshot.materialize_snapshot(repo, scope) as materialized:
                for relative, secret_content in secret_files.items():
                    with self.subTest(snapshot=relative):
                        self.assertFalse((materialized.root / relative).exists())
                        all_content = b"".join(
                            path.read_bytes()
                            for path in materialized.root.rglob("*")
                            if path.is_file()
                        )
                        self.assertNotIn(secret_content.encode(), all_content)
                self.assertGreaterEqual(materialized.skipped_sensitive_count, 3)


class ContextResolutionTests(unittest.TestCase):
    def test_working_tree_context_accepts_current_regular_files_and_deduplicates(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "SPEC.md").write_text("current spec\n", encoding="utf-8")
            (repo / "AGENTS.md").write_text("instructions\n", encoding="utf-8")
            (repo / "tracked.txt").write_text("working change\n", encoding="utf-8")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)

            resolved = snapshot.resolve_context_paths(
                context,
                scope,
                specs=("SPEC.md",),
                plans=(repo / "SPEC.md",),
                extra_contexts=("AGENTS.md",),
            )

        self.assertEqual(resolved, ("SPEC.md", "AGENTS.md"))

    def test_context_rejects_secrets_without_disclosing_the_path(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            secret_name = "credentials.production.json"
            (repo / secret_name).write_text("TOKEN=do-not-log\n", encoding="utf-8")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)

            with self.assertRaises(snapshot.SensitiveContextError) as raised:
                snapshot.resolve_context_paths(
                    context, scope, extra_contexts=(secret_name,)
                )

        rendered = str(raised.exception)
        self.assertNotIn(secret_name, rendered)
        self.assertNotIn("do-not-log", rendered)

    def test_context_rejects_outside_execution_config_and_symlinks(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            outside = parent / "outside.md"
            outside.write_text("outside\n", encoding="utf-8")
            (repo / ".mcp.json").write_text("{}\n", encoding="utf-8")
            (repo / "inside.md").write_text("inside\n", encoding="utf-8")
            (repo / "internal-link.md").symlink_to("inside.md")
            (repo / "external-link.md").symlink_to(outside)
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)

            invalid = (
                (str(outside), snapshot.InvalidContextPathError),
                (".mcp.json", snapshot.InvalidContextPathError),
                ("internal-link.md", snapshot.UnsupportedScopedFileError),
                ("external-link.md", snapshot.UnsupportedScopedFileError),
            )
            for supplied, error_type in invalid:
                with self.subTest(supplied=supplied):
                    with self.assertRaises(error_type) as raised:
                        snapshot.resolve_context_paths(
                            context, scope, extra_contexts=(supplied,)
                        )
                    self.assertNotIn(Path(supplied).name, str(raised.exception))

    def test_context_rejects_reserved_review_input_paths(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            reserved = ("review-brief.md", "Review.Diff/child.txt")
            for relative in reserved:
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("repository collision\n", encoding="utf-8")
            fixture_git(repo, "add", "review-brief.md", "Review.Diff/child.txt")
            fixture_git(repo, "commit", "-q", "-m", "reserved context base")
            (repo / "tracked.txt").write_text("dirty\n", encoding="utf-8")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)

            for relative in reserved:
                with self.subTest(relative=relative):
                    with self.assertRaises(snapshot.InvalidContextPathError):
                        snapshot.resolve_context_paths(
                            context, scope, extra_contexts=(relative,)
                        )
                    with self.assertRaises(snapshot.InvalidContextPathError):
                        with snapshot.materialize_snapshot(
                            repo, scope, context_paths=(relative,)
                        ):
                            self.fail("reserved context was materialized")

    def test_revision_context_uses_only_target_commit_tracked_blobs(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "SPEC.md").write_text("target spec\n", encoding="utf-8")
            fixture_git(repo, "add", "SPEC.md")
            fixture_git(repo, "commit", "-q", "-m", "target spec")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            base = fixture_git(repo, "rev-parse", "HEAD^").stdout.strip().decode()
            (repo / "SPEC.md").write_text("dirty spec\n", encoding="utf-8")
            (repo / "untracked.md").write_text("dirty context\n", encoding="utf-8")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(
                context, explicit_range=f"{base}..{target}"
            )

            resolved = snapshot.resolve_context_paths(
                context, scope, specs=("SPEC.md",)
            )
            self.assertEqual(resolved, ("SPEC.md",))
            with self.assertRaises(snapshot.InvalidContextPathError):
                snapshot.resolve_context_paths(
                    context, scope, extra_contexts=("untracked.md",)
                )

    def test_revision_context_ignores_current_parent_symlink_and_reads_target_blob(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        target_content = "TARGET OBJECT STORE SPEC\n"
        outside_content = "OUTSIDE CURRENT SPEC MUST NOT APPEAR\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            docs = repo / "docs"
            docs.mkdir()
            (docs / "SPEC.md").write_text(target_content, encoding="utf-8")
            fixture_git(repo, "add", "docs/SPEC.md")
            fixture_git(repo, "commit", "-q", "-m", "target context blob")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (docs / "SPEC.md").unlink()
            docs.rmdir()
            outside = parent / "outside-docs"
            outside.mkdir()
            (outside / "SPEC.md").write_text(outside_content, encoding="utf-8")
            docs.symlink_to(outside, target_is_directory=True)
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(
                context,
                explicit_range=f"{base}..{target}",
                paths=("docs",),
            )

            absolute_context = scope.root / "docs/SPEC.md"
            with mock.patch.object(
                Path,
                "resolve",
                side_effect=AssertionError("revision context consulted current FS"),
            ):
                resolved = snapshot.resolve_context_paths(
                    context, scope, specs=(absolute_context,)
                )
            with snapshot.materialize_snapshot(
                repo, scope, context_paths=resolved
            ) as materialized:
                copied = (materialized.root / "docs/SPEC.md").read_text(
                    encoding="utf-8"
                )

        self.assertEqual(resolved, ("docs/SPEC.md",))
        self.assertEqual(copied, target_content)
        self.assertNotIn(outside_content, copied)


class PublicValueObjectTests(unittest.TestCase):
    def test_rename_endpoint_metadata_is_not_rendered(self) -> None:
        from agent_review.git_context import ReviewScope

        for name in ("rename_source_paths", "rename_destination_paths"):
            with self.subTest(name=name):
                self.assertFalse(ReviewScope.__dataclass_fields__[name].repr)

    def test_filter_result_is_immutable(self) -> None:
        from agent_review import snapshot
        from agent_review.git_context import ReviewScope

        scope = ReviewScope(
            root=Path("/repo"),
            kind="working_tree",
            label="working-tree:HEAD",
            snapshot_revision="a" * 40,
            changed_paths=("src/app.py",),
            paths=(),
            range_spec="HEAD",
            diff_revision="a" * 40,
        )
        result = snapshot.filter_sensitive_review_paths(scope, ())

        with self.assertRaises(FrozenInstanceError):
            result.skipped_sensitive_count = 10


class SnapshotMaterializationTests(unittest.TestCase):
    def test_finding_12_blob_copy_and_ignore_checks_use_one_process_each(self) -> None:
        from agent_review import git_context, snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
            for index in range(12):
                (repo / f"file-{index:02d}.txt").write_text(
                    f"content {index}\n", encoding="utf-8"
                )
            fixture_git(repo, "add", ".gitignore", "file-*.txt")
            fixture_git(repo, "commit", "-q", "-m", "batch fixture")
            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), explicit_range="HEAD"
            )
            git_commands: list[tuple[str, ...]] = []
            original_run_git = snapshot.run_git

            def counting_run_git(repo, disabled_hooks, *args, **kwargs):
                git_commands.append(tuple(args))
                return original_run_git(
                    repo, disabled_hooks, *args, **kwargs
                )

            self.assertTrue(hasattr(snapshot, "subprocess"))
            with mock.patch.object(
                snapshot, "run_git", side_effect=counting_run_git
            ), mock.patch.object(
                snapshot.subprocess,
                "Popen",
                wraps=snapshot.subprocess.Popen,
            ) as popen:
                with snapshot.materialize_snapshot(repo, scope):
                    pass

        cat_file_runs = [
            call
            for call in popen.call_args_list
            if "cat-file" in call.args[0] and "--batch" in call.args[0]
        ]
        ignore_commands = [
            command for command in git_commands if "check-ignore" in command
        ]
        self.assertEqual(len(cat_file_runs), 1)
        self.assertEqual(len(ignore_commands), 1)
        self.assertIn("-z", ignore_commands[0])
        self.assertIn("--stdin", ignore_commands[0])

    def test_finding_08_sensitive_delete_taints_only_matching_blob_destinations(self) -> None:
        from agent_review import git_context, snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
            for name in ("a.py", "b.py", "c.py"):
                (repo / name).write_text(f"{name} = 'base'\n", encoding="utf-8")
            fixture_git(repo, "add", ".env", "a.py", "b.py", "c.py")
            fixture_git(repo, "commit", "-q", "-m", "taint base")
            fixture_git(repo, "rm", "-q", ".env")
            for name in ("a.py", "b.py", "c.py"):
                (repo / name).write_text(f"{name} = 'changed'\n", encoding="utf-8")

            scope = git_context.resolve_scope(git_context.inspect_repository(repo))
            filtered = snapshot.filter_sensitive_review_paths(scope, ())

            self.assertEqual(filtered.diff_paths, ("a.py", "b.py", "c.py"))
            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertEqual(
                    materialized.coverage.reviewed_paths,
                    ("a.py", "b.py", "c.py"),
                )
                self.assertEqual(
                    tuple(
                        (item.path, item.reason)
                        for item in materialized.coverage.dropped
                    ),
                    ((".env", "sensitive"),),
                )

    def test_finding_03_tracked_gitignored_change_remains_in_snapshot(self) -> None:
        from agent_review import git_context, snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text("tracked.log\n", encoding="utf-8")
            (repo / "tracked.log").write_text("base\n", encoding="utf-8")
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "add", "-f", "tracked.log")
            fixture_git(repo, "commit", "-q", "-m", "tracked ignored fixture")
            (repo / "tracked.log").write_text("changed\n", encoding="utf-8")
            scope = git_context.resolve_scope(git_context.inspect_repository(repo))

            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertEqual(
                    (materialized.root / "tracked.log").read_text(encoding="utf-8"),
                    "changed\n",
                )
                self.assertIn("tracked.log", materialized.coverage.reviewed_paths)
                self.assertNotIn(
                    "tracked.log",
                    tuple(item.path for item in materialized.coverage.dropped),
                )

    def test_untracked_nested_repository_is_dropped_without_blocking_safe_changes(
        self,
    ) -> None:
        from agent_review import git_context, snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("changed\n", encoding="utf-8")
            nested_repo = repo / "nested-repo"
            nested_repo.mkdir()
            fixture_git(nested_repo, "init", "-q")
            nested_payload = nested_repo / "payload.txt"
            nested_payload.write_text("must not be traversed\n", encoding="utf-8")

            scope = git_context.resolve_scope(git_context.inspect_repository(repo))
            filtered = snapshot.filter_sensitive_review_paths(scope, ())

            self.assertEqual(filtered.diff_paths, ("tracked.txt",))
            self.assertEqual(
                tuple((item.path, item.reason) for item in filtered.dropped),
                (("nested-repo", "unsupported"),),
            )
            review_diff = git_context.build_diff(scope, filtered.diff_paths)
            self.assertNotIn(b"must not be traversed", review_diff)
            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertEqual(
                    (materialized.root / "tracked.txt").read_text(encoding="utf-8"),
                    "changed\n",
                )
                self.assertFalse((materialized.root / "nested-repo").exists())
                self.assertEqual(
                    materialized.coverage.requested_paths,
                    ("nested-repo", "tracked.txt"),
                )
                self.assertEqual(materialized.coverage.reviewed_paths, ("tracked.txt",))
                self.assertEqual(
                    tuple(
                        (item.path, item.reason)
                        for item in materialized.coverage.dropped
                    ),
                    (("nested-repo", "unsupported"),),
                )

    def test_staged_sensitive_to_public_rename_never_reaches_diff_or_snapshot(
        self,
    ) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        secret_content = b"RENAMED SECRET MUST NOT REACH REVIEWER\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".env").write_bytes(secret_content)
            fixture_git(repo, "add", ".env")
            fixture_git(repo, "commit", "-q", "-m", "tracked secret fixture")
            fixture_git(repo, "mv", ".env", "public-config.txt")

            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), paths=("public-config.txt",)
            )
            filtered = snapshot.filter_sensitive_review_paths(scope, ())
            review_diff = git_context.build_diff(scope, filtered.diff_paths)

            self.assertEqual(filtered.diff_paths, ())
            self.assertEqual(filtered.skipped_sensitive_count, 1)
            self.assertNotIn(".env", repr(filtered))
            self.assertNotIn("public-config.txt", repr(filtered))
            self.assertNotIn(secret_content, review_diff)
            with snapshot.materialize_snapshot(repo, scope) as materialized:
                contents = b"".join(
                    path.read_bytes()
                    for path in materialized.root.rglob("*")
                    if path.is_file()
                )
                self.assertNotIn(secret_content, contents)
                self.assertFalse((materialized.root / ".env").exists())
                self.assertFalse(
                    (materialized.root / "public-config.txt").exists()
                )
                self.assertEqual(materialized.skipped_sensitive_count, 2)
                self.assertEqual(
                    tuple(
                        (item.path, item.reason)
                        for item in materialized.coverage.dropped
                    ),
                    (("public-config.txt", "rename-taint"),),
                )

    def test_revision_snapshot_skips_the_index_listing(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "tracked.txt").write_text("second\n", encoding="utf-8")
            fixture_git(repo, "commit", "-q", "-am", "second")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(
                context, explicit_range="HEAD~1..HEAD"
            )

            calls: list[tuple[str, ...]] = []
            original = snapshot._git_read

            def recording(repo_path, *args):
                calls.append(args)
                return original(repo_path, *args)

            with mock.patch.object(snapshot, "_git_read", recording):
                with snapshot.materialize_snapshot(repo, scope):
                    pass

        self.assertFalse(
            [args for args in calls if args[:2] == ("ls-files", "--cached")],
            "revision snapshot listed the index it never consults",
        )

    def test_rename_taint_reads_each_candidate_file_at_most_once(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".env").write_bytes(b"SECRET=1\n")
            (repo / "public-config.txt").write_bytes(b"public\n")
            fixture_git(repo, "add", ".env", "public-config.txt")
            fixture_git(repo, "commit", "-q", "-m", "rename fixture")
            (repo / ".env").rename(repo / "renamed.env")
            (repo / "public-config.txt").rename(repo / "renamed-public.txt")

            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo)
            )
            reads: list[str] = []
            original = snapshot._read_rooted_regular_file

            def counting_read(root, relative, **kwargs):
                reads.append(relative)
                return original(root, relative, **kwargs)

            with mock.patch.object(
                snapshot, "_read_rooted_regular_file", counting_read
            ):
                snapshot._sensitive_rename_taint(scope)

        self.assertEqual(
            len(reads), len(set(reads)), f"duplicate blob reads: {reads}"
        )

    def test_unstaged_public_to_sensitive_rename_never_reaches_diff_or_snapshot(
        self,
    ) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        secret_content = b"PUBLIC NAME BECAME CREDENTIAL MATERIAL\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "public-config.txt").write_bytes(secret_content)
            fixture_git(repo, "add", "public-config.txt")
            fixture_git(repo, "commit", "-q", "-m", "public fixture")
            (repo / "public-config.txt").rename(repo / "credentials.json")

            scope = git_context.resolve_scope(git_context.inspect_repository(repo))
            filtered = snapshot.filter_sensitive_review_paths(scope, ())
            review_diff = git_context.build_diff(scope, filtered.diff_paths)

            self.assertEqual(filtered.diff_paths, ())
            self.assertEqual(filtered.skipped_sensitive_count, 2)
            self.assertNotIn("credentials.json", repr(filtered))
            self.assertNotIn("public-config.txt", repr(filtered))
            self.assertNotIn(secret_content, review_diff)
            with snapshot.materialize_snapshot(repo, scope) as materialized:
                contents = b"".join(
                    path.read_bytes()
                    for path in materialized.root.rglob("*")
                    if path.is_file()
                )
                self.assertNotIn(secret_content, contents)
                self.assertFalse(
                    (materialized.root / "public-config.txt").exists()
                )
                self.assertFalse(
                    (materialized.root / "credentials.json").exists()
                )
                self.assertEqual(materialized.skipped_sensitive_count, 2)

    def test_sensitive_rename_destination_cannot_be_reintroduced_as_context(
        self,
    ) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        secret_content = b"RENAMED SECRET MUST NOT RETURN AS CONTEXT\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".env").write_bytes(secret_content)
            fixture_git(repo, "add", ".env")
            fixture_git(repo, "commit", "-q", "-m", "tracked secret fixture")
            fixture_git(repo, "mv", ".env", "public-config.txt")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(
                context, paths=("public-config.txt",)
            )

            with self.assertRaises(snapshot.SensitiveContextError):
                snapshot.resolve_context_paths(
                    context,
                    scope,
                    extra_contexts=("public-config.txt",),
                )
            with self.assertRaises(snapshot.SensitiveContextError):
                with snapshot.materialize_snapshot(
                    repo,
                    scope,
                    context_paths=("public-config.txt",),
                ):
                    self.fail("tainted rename context was materialized")

    def test_sensitive_source_overwriting_existing_public_path_is_tainted(
        self,
    ) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        secret_content = b"SECRET SOURCE OVERWROTE PUBLIC DESTINATION\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".env").write_bytes(secret_content)
            (repo / "public-config.txt").write_text(
                "old public content\n", encoding="utf-8"
            )
            fixture_git(repo, "add", ".env", "public-config.txt")
            fixture_git(repo, "commit", "-q", "-m", "overwrite base")
            fixture_git(repo, "rm", "-q", ".env")
            (repo / "public-config.txt").write_bytes(secret_content)

            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), paths=("public-config.txt",)
            )
            filtered = snapshot.filter_sensitive_review_paths(scope, ())
            review_diff = git_context.build_diff(scope, filtered.diff_paths)

            self.assertEqual(filtered.diff_paths, ())
            self.assertEqual(filtered.skipped_sensitive_count, 1)
            self.assertNotIn(secret_content, review_diff)
            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertFalse(
                    (materialized.root / "public-config.txt").exists()
                )
                self.assertEqual(materialized.skipped_sensitive_count, 2)

    def test_public_source_overwriting_existing_sensitive_path_taints_source(
        self,
    ) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        secret_content = b"PUBLIC SOURCE BECAME SENSITIVE DESTINATION\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "public-config.txt").write_bytes(secret_content)
            (repo / ".env").write_text("old secret content\n", encoding="utf-8")
            fixture_git(repo, "add", "public-config.txt", ".env")
            fixture_git(repo, "commit", "-q", "-m", "overwrite base")
            fixture_git(repo, "rm", "-q", "public-config.txt")
            (repo / ".env").write_bytes(secret_content)

            scope = git_context.resolve_scope(git_context.inspect_repository(repo))
            filtered = snapshot.filter_sensitive_review_paths(scope, ())
            review_diff = git_context.build_diff(scope, filtered.diff_paths)

            self.assertEqual(filtered.diff_paths, ())
            self.assertEqual(filtered.skipped_sensitive_count, 2)
            self.assertNotIn(secret_content, review_diff)
            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertFalse(
                    (materialized.root / "public-config.txt").exists()
                )
                self.assertFalse((materialized.root / ".env").exists())
                self.assertEqual(materialized.skipped_sensitive_count, 2)

    def test_root_commit_sensitive_addition_keeps_unrelated_safe_addition(
        self,
    ) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        secret_content = b"ROOT SECRET MUST NOT REACH REVIEWER\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir) / "repo"
            subprocess.run(
                ["git", "init", "-q", repo],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            )
            fixture_git(repo, "config", "--local", "user.name", "AgentReview Tests")
            fixture_git(
                repo,
                "config",
                "--local",
                "user.email",
                "agent-review@example.invalid",
            )
            (repo / ".env").write_bytes(secret_content)
            (repo / "safe.py").write_text("SAFE_ROOT = True\n", encoding="utf-8")
            fixture_git(repo, "add", ".env", "safe.py")
            fixture_git(repo, "commit", "-q", "-m", "root target")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()

            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), explicit_range=target
            )
            filtered = snapshot.filter_sensitive_review_paths(scope, ())
            review_diff = git_context.build_diff(scope, filtered.diff_paths)

            self.assertEqual(scope.rename_source_paths, ())
            self.assertEqual(
                scope.rename_destination_paths, (".env", "safe.py")
            )
            self.assertEqual(filtered.diff_paths, ("safe.py",))
            self.assertEqual(filtered.skipped_sensitive_count, 1)
            self.assertIn(b"SAFE_ROOT", review_diff)
            self.assertNotIn(secret_content, review_diff)
            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertTrue((materialized.root / "safe.py").exists())
                self.assertFalse((materialized.root / ".env").exists())

    def test_revision_ranges_taint_sensitive_source_and_public_destination(
        self,
    ) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        secret_content = b"REVISION RENAMED SECRET MUST NOT REACH REVIEWER\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".env").write_bytes(secret_content)
            fixture_git(repo, "add", ".env")
            fixture_git(repo, "commit", "-q", "-m", "revision secret base")
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            fixture_git(repo, "mv", ".env", "public-config.txt")
            fixture_git(repo, "commit", "-q", "-m", "revision rename target")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            context = git_context.inspect_repository(repo)

            for explicit_range in (
                target,
                f"{base}..{target}",
                f"{base}...{target}",
            ):
                with self.subTest(explicit_range=explicit_range):
                    scope = git_context.resolve_scope(
                        context, explicit_range=explicit_range
                    )
                    filtered = snapshot.filter_sensitive_review_paths(scope, ())
                    review_diff = git_context.build_diff(
                        scope, filtered.diff_paths
                    )
                    self.assertEqual(filtered.diff_paths, ())
                    self.assertEqual(filtered.skipped_sensitive_count, 2)
                    self.assertNotIn(secret_content, review_diff)
                    with snapshot.materialize_snapshot(repo, scope) as materialized:
                        contents = b"".join(
                            path.read_bytes()
                            for path in materialized.root.rglob("*")
                            if path.is_file()
                        )
                        self.assertNotIn(secret_content, contents)
                        self.assertFalse(
                            (materialized.root / "public-config.txt").exists()
                        )

    def test_finding_02_instruction_context_rejects_c0_path(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        encoded_relative = b"docs-\xff\nnext/AGENTS.md"
        relative = os.fsdecode(encoded_relative)
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip()
            instruction_content = b"review instructions\n"
            blob = subprocess.run(
                ["git", "-C", repo, "hash-object", "-w", "--stdin"],
                input=instruction_content,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            ).stdout.strip()
            fixture_index = Path(temp_dir) / "fixture-index"
            fixture_env = dict(os.environ)
            fixture_env["GIT_INDEX_FILE"] = str(fixture_index)
            subprocess.run(
                ["git", "-C", repo, "read-tree", base.decode("ascii")],
                env=fixture_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            )
            subprocess.run(
                ["git", "-C", repo, "update-index", "-z", "--index-info"],
                input=b"100644 blob " + blob + b"\t" + encoded_relative + b"\0",
                env=fixture_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            )
            tree = subprocess.run(
                ["git", "-C", repo, "write-tree"],
                env=fixture_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            ).stdout.strip()
            target = subprocess.run(
                [
                    "git",
                    "-C",
                    repo,
                    "commit-tree",
                    tree.decode("ascii"),
                    "-p",
                    base.decode("ascii"),
                ],
                input=b"non-utf8 instruction fixture\n",
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            ).stdout.strip()
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(
                context,
                explicit_range=(
                    f"{base.decode('ascii')}..{target.decode('ascii')}"
                ),
            )
            context_paths = snapshot.resolve_context_paths(
                context, scope, extra_contexts=(relative,)
            )

            with self.assertRaises(snapshot.SnapshotError):
                with snapshot.materialize_snapshot(
                    repo, scope, context_paths=context_paths
                ):
                    self.fail("C0 path was materialized")

    def test_materialized_snapshot_exposes_reviewer_visible_context_paths(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "SPEC.md").write_text("specification\n", encoding="utf-8")
            (repo / "AGENTS.md").write_text("instructions\n", encoding="utf-8")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)
            context_paths = snapshot.resolve_context_paths(
                context,
                scope,
                specs=("SPEC.md",),
                extra_contexts=("AGENTS.md",),
            )

            with snapshot.materialize_snapshot(
                repo, scope, context_paths=context_paths
            ) as materialized:
                self.assertTrue(
                    hasattr(materialized, "reviewer_context_paths"),
                    "Snapshot does not expose reviewer-visible context paths",
                )
                self.assertEqual(
                    materialized.reviewer_context_paths,
                    (
                        "SPEC.md",
                        ".agent-review-input/project-instructions/0001.txt",
                    ),
                )
                for relative in materialized.reviewer_context_paths:
                    self.assertTrue((materialized.root / relative).is_file())
                self.assertFalse((materialized.root / "AGENTS.md").exists())

    def test_materialize_requires_rooted_open_capability_before_temp_creation(self) -> None:
        from agent_review import git_context
        from agent_review.git_context import ReviewScope
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            context = git_context.inspect_repository(repo)
            head = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            scope = ReviewScope(
                root=context.root,
                kind="working_tree",
                label="working-tree:HEAD",
                snapshot_revision=head,
                changed_paths=(),
                paths=(),
                range_spec="HEAD",
                diff_revision=head,
            )
            outside = parent / "outside.txt"
            outside.write_text("OUTSIDE UNCHANGED\n", encoding="utf-8")

            with mock.patch.object(snapshot.os, "supports_dir_fd", frozenset()), \
                 mock.patch.object(
                     snapshot.tempfile,
                     "TemporaryDirectory",
                     side_effect=AssertionError("materialization temp was created"),
                 ):
                with self.assertRaises(snapshot.UnsupportedScopedFileError):
                    with snapshot.materialize_snapshot(repo, scope):
                        self.fail("unsupported platform materialized a snapshot")

            self.assertEqual(
                (repo / "tracked.txt").read_text(encoding="utf-8"), "base\n"
            )
            self.assertEqual(
                outside.read_text(encoding="utf-8"), "OUTSIDE UNCHANGED\n"
            )

    def test_finding_02_tree_path_validator_uses_only_posix_safety_rules(self) -> None:
        from agent_review import snapshot

        valid_paths = (
            r"C:\outside.txt",
            r"C:relative-drive.txt",
            r"\\server\share\outside.txt",
            r"..\outside.txt",
            r"nested\..\outside.txt",
            "CON",
            "src/aux.py",
            "file.txt:stream",
            "trailing.",
            "trailing ",
            'symbols<>:"|?*.txt',
        )
        for relative in valid_paths:
            with self.subTest(relative=relative):
                self.assertEqual(
                    snapshot._validate_tree_path(relative).as_posix(), relative
                )

        unsafe_paths = (
            "",
            "/absolute",
            "nested//file",
            ".",
            "..",
            "nested/../file",
            "nul-\x00-byte",
            "line\nbreak",
            "control-\x1f",
        )
        for relative in unsafe_paths:
            with self.subTest(relative=relative):
                with self.assertRaises(snapshot.SnapshotError):
                    snapshot._validate_tree_path(relative)

    def test_finding_02_windows_component_rules_are_removed(self) -> None:
        from agent_review import snapshot

        self.assertFalse(hasattr(snapshot, "_is_windows_unsafe_component"))
        self.assertFalse(hasattr(snapshot, "WINDOWS_FORBIDDEN_CHARS"))
        self.assertFalse(hasattr(snapshot, "WINDOWS_DOS_DEVICE_NAMES"))

    def test_finding_02_project_instruction_paths_do_not_bypass_c0_rejection(self) -> None:
        from agent_review import snapshot

        rejected = (
            "nul-\x00-byte/AGENTS.md",
            "line\nbreak/AGENTS.md",
            "tab\tbreak/AGENTS.md",
        )
        for relative in rejected:
            with self.subTest(relative=relative):
                with self.assertRaises(snapshot.SnapshotError):
                    snapshot._validate_tree_path(relative)

    def test_finding_02_posix_aux_file_materializes_normally(self) -> None:
        from agent_review import git_context, snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            auxiliary = repo / "src" / "aux.py"
            auxiliary.parent.mkdir()
            auxiliary.write_text("VALUE = 'base'\n", encoding="utf-8")
            fixture_git(repo, "add", "src/aux.py")
            fixture_git(repo, "commit", "-q", "-m", "add aux")
            auxiliary.write_text("VALUE = 'changed'\n", encoding="utf-8")
            scope = git_context.resolve_scope(git_context.inspect_repository(repo))

            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertEqual(
                    (materialized.root / "src/aux.py").read_text(encoding="utf-8"),
                    "VALUE = 'changed'\n",
                )

    def test_unmodified_reserved_review_inputs_are_excluded_then_generated(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "review-brief.md").write_text(
                "COLLIDING BRIEF\n", encoding="utf-8"
            )
            collision = repo / "Review.Diff/child.txt"
            collision.parent.mkdir()
            collision.write_text("COLLIDING DIFF CHILD\n", encoding="utf-8")
            fixture_git(repo, "add", "review-brief.md", "Review.Diff/child.txt")
            fixture_git(repo, "commit", "-q", "-m", "reserved inputs")
            (repo / "tracked.txt").write_text("current\n", encoding="utf-8")
            scope = git_context.resolve_scope(git_context.inspect_repository(repo))

            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertFalse((materialized.root / "review-brief.md").exists())
                self.assertFalse((materialized.root / "Review.Diff").exists())
                self.assertGreaterEqual(materialized.skipped_excluded_count, 2)
                materialized.write_review_inputs("generated brief\n", b"generated diff\n")
                self.assertEqual(
                    (materialized.root / "review-brief.md").read_text(
                        encoding="utf-8"
                    ),
                    "generated brief\n",
                )
                self.assertEqual(
                    (materialized.root / "review.diff").read_bytes(),
                    b"generated diff\n",
                )
                self.assertTrue((materialized.root / "review.diff").is_file())

    def test_changed_reserved_review_input_paths_fail_closed(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        cases = ("Review-Brief.MD", "review.diff/child.txt")
        for relative in cases:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as temp_dir:
                repo = initialize_repository(Path(temp_dir))
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("reserved change\n", encoding="utf-8")
                scope = git_context.resolve_scope(git_context.inspect_repository(repo))

                with self.assertRaises(snapshot.SnapshotError):
                    with snapshot.materialize_snapshot(repo, scope):
                        self.fail("changed reserved path was materialized")

    def test_reserved_namespaces_are_excluded_case_insensitively(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        evil_content = "CASE VARIANT EVIL MUST NOT ENTER SNAPSHOT\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            untracked = {
                ".Agent-Review-Input/project-instructions/evil.txt": evil_content,
                ".Agent-Review/result.md": "OLD OUTPUT\n",
                "Selected-Output/result.md": "SELECTED OUTPUT\n",
                "docs/AGENTS.md": "EXPLICIT INSTRUCTION\n",
            }
            for relative, content in untracked.items():
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)
            contexts = snapshot.resolve_context_paths(
                context, scope, extra_contexts=("docs/AGENTS.md",)
            )
            self.assertNotIn(".Agent-Review/result.md", scope.changed_paths)

            with snapshot.materialize_snapshot(
                repo,
                scope,
                context_paths=contexts,
                excluded_roots=("selected-output",),
            ) as materialized:
                all_content = b"".join(
                    path.read_bytes()
                    for path in materialized.root.rglob("*")
                    if path.is_file()
                )
                self.assertNotIn(evil_content.encode(), all_content)
                self.assertNotIn(b"OLD OUTPUT", all_content)
                self.assertNotIn(b"SELECTED OUTPUT", all_content)
                instruction_files = tuple(
                    path
                    for path in materialized.root.rglob("*.txt")
                    if path.relative_to(materialized.root).parts[0].casefold()
                    == ".agent-review-input"
                )
                self.assertEqual(len(instruction_files), 1)
                neutral = instruction_files[0].read_text(encoding="utf-8")
                self.assertIn('Source path: "docs/AGENTS.md"', neutral)
                self.assertIn("EXPLICIT INSTRUCTION", neutral)
                self.assertGreaterEqual(materialized.skipped_excluded_count, 2)

    def test_normal_scope_matching_remains_case_sensitive(self) -> None:
        from agent_review.git_context import ReviewScope
        from agent_review import snapshot

        scope = ReviewScope(
            root=Path("/repo"),
            kind="working_tree",
            label="working-tree:HEAD",
            snapshot_revision="a" * 40,
            changed_paths=("Src/app.py", "src/other.py"),
            paths=("Src",),
            range_spec="HEAD",
            diff_revision="a" * 40,
        )

        self.assertTrue(snapshot._is_requested_scope_path(scope, "Src/app.py"))
        self.assertFalse(snapshot._is_requested_scope_path(scope, "src/other.py"))

    def test_working_context_ignored_by_overlay_rules_fails_closed(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text(
                "ignored-context.md\nAGENTS.md\n", encoding="utf-8"
            )
            (repo / "ignored-context.md").write_text(
                "IGNORED REGULAR CONTEXT\n", encoding="utf-8"
            )
            (repo / "AGENTS.md").write_text(
                "IGNORED INSTRUCTION CONTEXT\n", encoding="utf-8"
            )
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)

            for relative in ("ignored-context.md", "AGENTS.md"):
                with self.subTest(relative=relative):
                    contexts = snapshot.resolve_context_paths(
                        context, scope, extra_contexts=(relative,)
                    )
                    with self.assertRaises(snapshot.InvalidContextPathError):
                        with snapshot.materialize_snapshot(
                            repo, scope, context_paths=contexts
                        ):
                            self.fail("ignored working context was accepted")

    def test_finding_03_tracked_ignored_revision_contexts_are_preserved(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / ".gitignore").write_text(
                "ignored-context.md\nAGENTS.md\n", encoding="utf-8"
            )
            (repo / "ignored-context.md").write_text(
                "TARGET IGNORED REGULAR\n", encoding="utf-8"
            )
            (repo / "AGENTS.md").write_text(
                "TARGET IGNORED INSTRUCTION\n", encoding="utf-8"
            )
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "add", "-f", "ignored-context.md", "AGENTS.md")
            fixture_git(repo, "commit", "-q", "-m", "ignored target contexts")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(
                context, explicit_range=f"{base}..{target}"
            )

            contexts = snapshot.resolve_context_paths(
                context,
                scope,
                extra_contexts=("ignored-context.md", "AGENTS.md"),
            )
            with snapshot.materialize_snapshot(
                repo, scope, context_paths=contexts
            ) as materialized:
                self.assertEqual(
                    (materialized.root / "ignored-context.md").read_text(
                        encoding="utf-8"
                    ),
                    "TARGET IGNORED REGULAR\n",
                )
                instruction_path = materialized.reviewer_context_paths[1]
                instruction = (materialized.root / instruction_path).read_text(
                    encoding="utf-8"
                )
                self.assertIn("TARGET IGNORED INSTRUCTION", instruction)

    def test_protected_ignored_path_is_reported_as_reviewed_not_dropped(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "build").mkdir()
            (repo / "build" / "out.txt").write_text(
                "tracked build output\n", encoding="utf-8"
            )
            (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
            fixture_git(repo, "add", "-f", "build/out.txt", ".gitignore")
            fixture_git(repo, "commit", "-q", "-m", "tracked build output")
            fixture_git(repo, "rm", "-q", "--cached", "build/out.txt")

            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)
            self.assertIn("build/out.txt", scope.changed_paths)

            with snapshot.materialize_snapshot(repo, scope) as materialized:
                present = (materialized.root / "build" / "out.txt").exists()
                coverage = materialized.coverage

        dropped = {item.path for item in coverage.dropped}
        self.assertTrue(present)
        self.assertNotIn("build/out.txt", dropped)
        self.assertIn("build/out.txt", coverage.reviewed_paths)

    def test_snapshot_excludes_sensitive_runtime_ignored_instruction_and_symlink_files(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            outside = parent / "outside.txt"
            outside.write_text("OUTSIDE MUST NOT BE READ\n", encoding="utf-8")
            files = {
                "public.txt": "public base\n",
                ".env": "ENV_SECRET=one\n",
                ".env.local": "ENV_SECRET=two\n",
                "tls.pem": "PRIVATE KEY MATERIAL\n",
                "tls.key": "PRIVATE KEY MATERIAL\n",
                "archive.p12": "PRIVATE KEY MATERIAL\n",
                "archive.pfx": "PRIVATE KEY MATERIAL\n",
                "id_rsa_backup": "PRIVATE KEY MATERIAL\n",
                "credentials.production": "CREDENTIAL MATERIAL\n",
                "secrets.json": "SECRET MATERIAL\n",
                ".ssh/config": "Host private\n",
                ".aws/credentials": "AWS SECRET\n",
                ".gnupg/key": "GPG SECRET\n",
                ".claude/settings.json": "CLAUDE EXECUTION CONFIG\n",
                ".codex/config.toml": "CODEX EXECUTION CONFIG\n",
                ".agents/skills.md": "AGENT EXECUTION CONFIG\n",
                ".mcp.json": "MCP EXECUTION CONFIG\n",
                ".claude.json": "CLAUDE EXECUTION CONFIG\n",
                "AGENTS.md": "PROJECT INSTRUCTION EVIDENCE\n",
                "docs/CLAUDE.md": "NESTED PROJECT INSTRUCTION\n",
                ".agent-review/result.md": "OLD OUTPUT\n",
                ".agent-review-input/project-instructions/0001.txt": (
                    "FAKE COLLIDING INSTRUCTION\n"
                ),
                ".agent-review-input/project-instructions/extra.txt": (
                    "FAKE EXTRA INSTRUCTION\n"
                ),
                "ignored.log": "IGNORED TRACKED CONTENT\n",
                ".gitignore": "ignored.log\n*.cache\n",
            }
            for relative, content in files.items():
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            (repo / "internal-link").symlink_to("public.txt")
            (repo / "external-link").symlink_to(outside)
            fixture_git(repo, "add", ".")
            fixture_git(repo, "add", "-f", "ignored.log")
            fixture_git(repo, "commit", "-q", "-m", "snapshot fixtures")
            (repo / "tracked.txt").write_text("current tracked\n", encoding="utf-8")
            (repo / "untracked.txt").write_text("current untracked\n", encoding="utf-8")
            (repo / "ignored.cache").write_text(
                "IGNORED UNTRACKED CONTENT\n", encoding="utf-8"
            )
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)
            context_paths = snapshot.resolve_context_paths(
                context, scope, extra_contexts=("AGENTS.md",)
            )
            original_mode = stat.S_IMODE((repo / "public.txt").stat().st_mode)

            with snapshot.materialize_snapshot(
                repo, scope, context_paths=context_paths
            ) as materialized:
                root = materialized.root
                self.assertNotIn(str(root), repr(materialized))
                self.assertEqual((root / "tracked.txt").read_text(), "current tracked\n")
                self.assertEqual((root / "untracked.txt").read_text(), "current untracked\n")
                self.assertEqual((root / "public.txt").read_text(), "public base\n")
                self.assertEqual(
                    (root / "ignored.log").read_text(),
                    "IGNORED TRACKED CONTENT\n",
                )
                forbidden = (
                    ".git",
                    ".agent-review",
                    ".env",
                    ".env.local",
                    "tls.pem",
                    "tls.key",
                    "archive.p12",
                    "archive.pfx",
                    "id_rsa_backup",
                    "credentials.production",
                    "secrets.json",
                    ".ssh",
                    ".aws",
                    ".gnupg",
                    ".claude",
                    ".codex",
                    ".agents",
                    ".mcp.json",
                    ".claude.json",
                    "AGENTS.md",
                    "docs/CLAUDE.md",
                    "ignored.cache",
                    "internal-link",
                    "external-link",
                )
                for relative in forbidden:
                    with self.subTest(relative=relative):
                        self.assertFalse((root / relative).exists())
                        self.assertFalse((root / relative).is_symlink())
                instruction_files = sorted(
                    (root / ".agent-review-input/project-instructions").glob("*.txt")
                )
                self.assertEqual(len(instruction_files), 1)
                neutral = instruction_files[0].read_text(encoding="utf-8")
                self.assertIn('Source path: "AGENTS.md"', neutral)
                self.assertIn("PROJECT INSTRUCTION EVIDENCE", neutral)
                self.assertNotIn("FAKE", neutral)
                self.assertGreaterEqual(materialized.skipped_sensitive_count, 12)
                self.assertGreaterEqual(materialized.skipped_execution_config_count, 5)
                self.assertGreaterEqual(materialized.skipped_project_instruction_count, 2)
                self.assertGreaterEqual(materialized.skipped_unsupported_count, 2)
                # Nothing gitignored was withheld here: ignored.cache never
                # entered the snapshot and ignored.log is tracked, so it stays.
                self.assertEqual(materialized.skipped_ignored_count, 0)
                for item in materialized.coverage.dropped:
                    with self.subTest(dropped=item.path):
                        self.assertFalse((root / item.path).exists())

                materialized.write_review_inputs("safe brief\n", b"safe diff\n")
                materialized.lock_read_only()
                self.assertEqual(
                    stat.S_IMODE((root / "review-brief.md").stat().st_mode), 0o400
                )
                self.assertEqual(
                    stat.S_IMODE((root / "review.diff").stat().st_mode), 0o400
                )
                self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o500)
                snapshot_root = root

            self.assertFalse(snapshot_root.exists())
            self.assertEqual(
                stat.S_IMODE((repo / "public.txt").stat().st_mode), original_mode
            )

    def test_working_tree_path_scope_overlays_only_scoped_current_files(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            for relative, content in (
                ("src/app.py", "old app\n"),
                ("docs/guide.md", "old guide\n"),
                ("delete-me.txt", "delete base\n"),
            ):
                path = repo / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            fixture_git(repo, "add", ".")
            fixture_git(repo, "commit", "-q", "-m", "scoped base")
            (repo / "src/app.py").write_text("current app\n", encoding="utf-8")
            (repo / "docs/guide.md").write_text("unrelated dirty guide\n", encoding="utf-8")
            (repo / "src/new.py").write_text("new scoped\n", encoding="utf-8")
            (repo / "docs/new.md").write_text("new unrelated\n", encoding="utf-8")
            (repo / "delete-me.txt").unlink()
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context, paths=("src",))

            with snapshot.materialize_snapshot(repo, scope) as materialized:
                root = materialized.root
                self.assertEqual((root / "src/app.py").read_text(), "current app\n")
                self.assertEqual((root / "src/new.py").read_text(), "new scoped\n")
                self.assertEqual((root / "docs/guide.md").read_text(), "old guide\n")
                self.assertFalse((root / "docs/new.md").exists())
                self.assertEqual((root / "delete-me.txt").read_text(), "delete base\n")

            all_scope = git_context.resolve_scope(context)
            with snapshot.materialize_snapshot(repo, all_scope) as materialized:
                self.assertFalse((materialized.root / "delete-me.txt").exists())

    def test_nested_tracked_directory_deletion_removes_base_file(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            nested = repo / "gone/nested.txt"
            nested.parent.mkdir()
            nested.write_text("tracked nested base\n", encoding="utf-8")
            fixture_git(repo, "add", "gone/nested.txt")
            fixture_git(repo, "commit", "-q", "-m", "nested deletion base")
            nested.unlink()
            nested.parent.rmdir()
            scope = git_context.resolve_scope(git_context.inspect_repository(repo))

            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertFalse((materialized.root / "gone").exists())

    def test_revision_snapshot_uses_target_tree_and_target_context_not_dirty_tree(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "tracked.txt").write_text("target content\n", encoding="utf-8")
            (repo / "SPEC.md").write_text("target spec\n", encoding="utf-8")
            fixture_git(repo, "add", ".")
            fixture_git(repo, "commit", "-q", "-m", "target")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "tracked.txt").write_text("later content\n", encoding="utf-8")
            (repo / "later.txt").write_text("later only\n", encoding="utf-8")
            fixture_git(repo, "add", ".")
            fixture_git(repo, "commit", "-q", "-m", "later")
            (repo / "tracked.txt").write_text("dirty content\n", encoding="utf-8")
            (repo / "SPEC.md").write_text("dirty spec\n", encoding="utf-8")
            (repo / "untracked.txt").write_text("dirty untracked\n", encoding="utf-8")
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(
                context, explicit_range=f"{base}..{target}"
            )
            contexts = snapshot.resolve_context_paths(
                context, scope, specs=("SPEC.md",)
            )

            with snapshot.materialize_snapshot(
                repo, scope, context_paths=contexts
            ) as materialized:
                root = materialized.root
                self.assertEqual((root / "tracked.txt").read_text(), "target content\n")
                self.assertEqual((root / "SPEC.md").read_text(), "target spec\n")
                self.assertFalse((root / "later.txt").exists())
                self.assertFalse((root / "untracked.txt").exists())

    def test_scoped_symlink_fails_closed_for_working_and_revision_review(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "target.txt").write_text("target\n", encoding="utf-8")
            fixture_git(repo, "add", "target.txt")
            fixture_git(repo, "commit", "-q", "-m", "target")
            (repo / "scoped-link").symlink_to("target.txt")
            working_scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), paths=("scoped-link",)
            )
            with self.assertRaises(snapshot.UnsupportedScopedFileError):
                with snapshot.materialize_snapshot(repo, working_scope):
                    self.fail("scoped working-tree symlink was materialized")

            fixture_git(repo, "add", "scoped-link")
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            fixture_git(repo, "commit", "-q", "-m", "add symlink")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            revision_scope = git_context.resolve_scope(
                git_context.inspect_repository(repo),
                explicit_range=f"{base}..{target}",
            )
            with self.assertRaises(snapshot.UnsupportedScopedFileError):
                with snapshot.materialize_snapshot(repo, revision_scope):
                    self.fail("scoped revision symlink was materialized")

    def test_path_scope_with_symlink_component_fails_before_following_it(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            outside = parent / "outside"
            outside.mkdir()
            (outside / "child.txt").write_text(
                "OUTSIDE CONTENT MUST NOT BE READ\n", encoding="utf-8"
            )
            (repo / "linked-dir").symlink_to(outside, target_is_directory=True)
            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), paths=("linked-dir/child.txt",)
            )

            with self.assertRaises(snapshot.UnsupportedScopedFileError) as raised:
                with snapshot.materialize_snapshot(repo, scope):
                    self.fail("scope traversing a symlink was materialized")

        self.assertNotIn("linked-dir", str(raised.exception))
        self.assertNotIn("OUTSIDE CONTENT", str(raised.exception))

    def test_materialize_revalidates_direct_secret_context_without_reading_it(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            secret_name = "secrets.production"
            (repo / secret_name).write_text(
                "DIRECT SECRET MUST NOT BE READ\n", encoding="utf-8"
            )
            (repo / "tracked.txt").write_text("dirty\n", encoding="utf-8")
            scope = git_context.resolve_scope(git_context.inspect_repository(repo))

            with self.assertRaises(snapshot.SensitiveContextError) as raised:
                with snapshot.materialize_snapshot(
                    repo, scope, context_paths=(secret_name,)
                ):
                    self.fail("direct secret context was materialized")

        self.assertNotIn(secret_name, str(raised.exception))
        self.assertNotIn("DIRECT SECRET", str(raised.exception))

    def test_symlink_in_deleted_revision_or_staged_layer_fails_closed(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / "old-link").symlink_to("tracked.txt")
            fixture_git(repo, "add", "old-link")
            fixture_git(repo, "commit", "-q", "-m", "add old symlink")
            base = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            (repo / "old-link").unlink()
            fixture_git(repo, "add", "old-link")
            fixture_git(repo, "commit", "-q", "-m", "delete old symlink")
            target = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()
            deleted_scope = git_context.resolve_scope(
                git_context.inspect_repository(repo),
                explicit_range=f"{base}..{target}",
            )
            with self.assertRaises(snapshot.UnsupportedScopedFileError):
                with snapshot.materialize_snapshot(repo, deleted_scope):
                    self.fail("deleted revision symlink was accepted")

            (repo / "tracked.txt").unlink()
            (repo / "tracked.txt").symlink_to("staged-target")
            fixture_git(repo, "add", "tracked.txt")
            (repo / "tracked.txt").unlink()
            (repo / "tracked.txt").write_text("final regular state\n", encoding="utf-8")
            staged_scope = git_context.resolve_scope(
                git_context.inspect_repository(repo)
            )
            with self.assertRaises(snapshot.UnsupportedScopedFileError):
                with snapshot.materialize_snapshot(repo, staged_scope):
                    self.fail("staged symlink layer was accepted")

    def test_parent_directory_swap_after_precheck_fails_closed_without_outside_read(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        outside_content = b"OUTSIDE RACE CONTENT MUST NOT ENTER SNAPSHOT\n"
        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            source_dir = repo / "context-dir"
            source_dir.mkdir()
            (source_dir / "payload.txt").write_text(
                "repository context\n", encoding="utf-8"
            )
            fixture_git(repo, "add", "context-dir")
            fixture_git(repo, "commit", "-q", "-m", "context directory")
            (repo / "tracked.txt").write_text("dirty\n", encoding="utf-8")
            outside = parent / "outside"
            outside.mkdir()
            (outside / "payload.txt").write_bytes(outside_content)
            context = git_context.inspect_repository(repo)
            scope = git_context.resolve_scope(context)
            context_paths = snapshot.resolve_context_paths(
                context, scope, extra_contexts=("context-dir/payload.txt",)
            )
            original_normalize = snapshot._normalize_materialize_context
            swapped = False

            def swap_after_precheck(*args, **kwargs):
                nonlocal swapped
                normalized = original_normalize(*args, **kwargs)
                if not swapped:
                    swapped = True
                    source_dir.rename(repo / "context-dir-original")
                    source_dir.symlink_to(outside, target_is_directory=True)
                return normalized

            leaked = b""
            raised: Exception | None = None
            with mock.patch.object(
                snapshot,
                "_normalize_materialize_context",
                side_effect=swap_after_precheck,
            ):
                try:
                    with snapshot.materialize_snapshot(
                        repo, scope, context_paths=context_paths
                    ) as materialized:
                        leaked = b"".join(
                            path.read_bytes()
                            for path in materialized.root.rglob("*")
                            if path.is_file()
                        )
                except snapshot.UnsupportedScopedFileError as error:
                    raised = error

            self.assertNotIn(outside_content, leaked)
            self.assertIsNotNone(raised, "directory replacement must fail closed")
            self.assertNotIn("context-dir", str(raised))
            self.assertNotIn("OUTSIDE RACE", str(raised))

    def test_explicit_directory_or_root_scope_rejects_unchanged_symlink_below_it(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            src = repo / "src"
            src.mkdir()
            (src / "app.py").write_text("base app\n", encoding="utf-8")
            (src / "unchanged-link").symlink_to("app.py")
            fixture_git(repo, "add", "src")
            fixture_git(repo, "commit", "-q", "-m", "directory scope base")
            (src / "app.py").write_text("dirty app\n", encoding="utf-8")
            context = git_context.inspect_repository(repo)

            unfiltered_scope = git_context.resolve_scope(context)
            with snapshot.materialize_snapshot(repo, unfiltered_scope) as materialized:
                self.assertFalse((materialized.root / "src/unchanged-link").exists())
                self.assertGreaterEqual(materialized.skipped_unsupported_count, 1)

            file_scope = git_context.resolve_scope(context, paths=("src/app.py",))
            with snapshot.materialize_snapshot(repo, file_scope) as materialized:
                self.assertEqual(
                    (materialized.root / "src/app.py").read_text(encoding="utf-8"),
                    "dirty app\n",
                )

            for requested in (("src",), (".",)):
                with self.subTest(requested=requested):
                    scoped = git_context.resolve_scope(context, paths=requested)
                    with self.assertRaises(snapshot.UnsupportedScopedFileError):
                        with snapshot.materialize_snapshot(repo, scoped):
                            self.fail("unsupported file below explicit scope was accepted")

    def test_explicit_root_scope_classifies_excluded_tree_entries_before_type(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            for relative in (
                ".agent-review",
                ".agent-review-input",
                "selected-output",
                ".claude",
                "AGENTS.md",
            ):
                (repo / relative).symlink_to("tracked.txt")

            sensitive_repo = repo / "credentials-prod"
            subprocess.run(
                ["git", "init", "-q", sensitive_repo],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
            )
            fixture_git(
                sensitive_repo,
                "config",
                "--local",
                "user.name",
                "AgentReview Tests",
            )
            fixture_git(
                sensitive_repo,
                "config",
                "--local",
                "user.email",
                "agent-review@example.invalid",
            )
            (sensitive_repo / "child.txt").write_text(
                "nested repository\n", encoding="utf-8"
            )
            fixture_git(sensitive_repo, "add", "child.txt")
            fixture_git(sensitive_repo, "commit", "-q", "-m", "nested")
            fixture_git(
                repo,
                "add",
                "-f",
                "--",
                ".agent-review",
                ".agent-review-input",
                "selected-output",
                "credentials-prod",
                ".claude",
                "AGENTS.md",
            )
            fixture_git(repo, "commit", "-q", "-m", "excluded special tree")
            (repo / "tracked.txt").write_text("current tracked\n", encoding="utf-8")
            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), paths=(".",)
            )

            with snapshot.materialize_snapshot(
                repo, scope, excluded_roots=("selected-output",)
            ) as materialized:
                self.assertEqual(
                    (materialized.root / "tracked.txt").read_text(encoding="utf-8"),
                    "current tracked\n",
                )
                for relative in (
                    ".agent-review",
                    ".agent-review-input",
                    "selected-output",
                    "credentials-prod",
                    ".claude",
                    "AGENTS.md",
                ):
                    self.assertFalse((materialized.root / relative).exists())
                self.assertGreaterEqual(materialized.skipped_excluded_count, 3)
                self.assertGreaterEqual(materialized.skipped_sensitive_count, 1)
                self.assertGreaterEqual(
                    materialized.skipped_execution_config_count, 1
                )
                self.assertGreaterEqual(
                    materialized.skipped_project_instruction_count, 1
                )
                self.assertEqual(materialized.skipped_unsupported_count, 0)

    def test_symlink_output_path_and_target_are_excluded_and_counted(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            actual_output = repo / "actual-output"
            actual_output.mkdir()
            (actual_output / "result.md").write_text(
                "TRACKED OUTPUT CONTENT\n", encoding="utf-8"
            )
            output_link = repo / "output-link"
            output_link.symlink_to("actual-output", target_is_directory=True)
            fixture_git(repo, "add", "actual-output/result.md", "output-link")
            fixture_git(repo, "commit", "-q", "-m", "symlink output base")
            (repo / "tracked.txt").write_text("current tracked\n", encoding="utf-8")
            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), output_dir=output_link
            )

            with snapshot.materialize_snapshot(repo, scope) as materialized:
                self.assertEqual(
                    (materialized.root / "tracked.txt").read_text(encoding="utf-8"),
                    "current tracked\n",
                )
                self.assertFalse((materialized.root / "output-link").exists())
                self.assertFalse((materialized.root / "actual-output").exists())
                self.assertGreaterEqual(materialized.skipped_excluded_count, 2)
                self.assertEqual(materialized.skipped_unsupported_count, 0)

    def test_case_variant_selected_output_scope_matches_snapshot_exclusion(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        output_marker = b"CASE VARIANT OUTPUT MUST NOT ENTER SNAPSHOT"
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            output = repo / "Selected-Output/result.md"
            output.parent.mkdir()
            output.write_text("old output\n", encoding="utf-8")
            fixture_git(repo, "add", "Selected-Output/result.md")
            fixture_git(repo, "commit", "-q", "-m", "case output base")
            output.write_bytes(output_marker + b"\n")
            (repo / "tracked.txt").write_text("current tracked\n", encoding="utf-8")
            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo),
                output_dir="selected-output",
            )

            self.assertEqual(scope.changed_paths, ("tracked.txt",))
            with snapshot.materialize_snapshot(repo, scope) as materialized:
                all_content = b"".join(
                    path.read_bytes()
                    for path in materialized.root.rglob("*")
                    if path.is_file()
                )
                self.assertNotIn(output_marker, all_content)
                self.assertFalse(
                    (materialized.root / "Selected-Output").exists()
                )
                self.assertGreaterEqual(materialized.skipped_excluded_count, 1)

    def test_diff_layers_classify_excluded_special_entries_before_type(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            special_paths = (
                ".agent-review",
                ".agent-review-input",
                "selected-output",
                "credentials-prod",
                ".claude",
                "AGENTS.md",
            )
            for relative in special_paths:
                (repo / relative).write_text("regular base\n", encoding="utf-8")
            fixture_git(repo, "add", "-f", "--", *special_paths)
            fixture_git(repo, "commit", "-q", "-m", "excluded regular base")
            commit_oid = fixture_git(repo, "rev-parse", "HEAD").stdout.strip().decode()

            for relative in (".agent-review", "selected-output", ".claude"):
                (repo / relative).unlink()
                (repo / relative).symlink_to("tracked.txt")
                fixture_git(repo, "add", "-f", "--", relative)
            for relative in (".agent-review-input", "credentials-prod", "AGENTS.md"):
                fixture_git(
                    repo,
                    "update-index",
                    "--add",
                    "--cacheinfo",
                    f"160000,{commit_oid},{relative}",
                )

            scope = git_context.resolve_scope(
                git_context.inspect_repository(repo), paths=(".",)
            )
            with snapshot.materialize_snapshot(
                repo, scope, excluded_roots=("selected-output",)
            ) as materialized:
                self.assertEqual(
                    (materialized.root / "tracked.txt").read_text(encoding="utf-8"),
                    "base\n",
                )
                for relative in special_paths:
                    self.assertFalse((materialized.root / relative).exists())
                self.assertGreaterEqual(materialized.skipped_excluded_count, 3)
                self.assertGreaterEqual(materialized.skipped_sensitive_count, 1)
                self.assertGreaterEqual(
                    materialized.skipped_execution_config_count, 1
                )
                self.assertGreaterEqual(
                    materialized.skipped_project_instruction_count, 1
                )
                self.assertEqual(materialized.skipped_unsupported_count, 0)

    def test_gitlink_in_staged_diff_layer_fails_closed(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            working_repo = initialize_repository(parent / "working")
            (working_repo / "vendor").write_text("working regular\n", encoding="utf-8")
            fixture_git(working_repo, "add", "vendor")
            fixture_git(working_repo, "commit", "-q", "-m", "regular vendor")
            commit_oid = fixture_git(
                working_repo, "rev-parse", "HEAD"
            ).stdout.strip().decode()
            fixture_git(
                working_repo,
                "update-index",
                "--add",
                "--cacheinfo",
                f"160000,{commit_oid},vendor",
            )
            working_scope = git_context.resolve_scope(
                git_context.inspect_repository(working_repo)
            )

            with self.assertRaises(snapshot.UnsupportedScopedFileError):
                with snapshot.materialize_snapshot(working_repo, working_scope):
                    self.fail("staged gitlink layer was accepted")

    def test_gitlink_in_revision_diff_layer_fails_closed(self) -> None:
        from agent_review import git_context
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            revision_repo = initialize_repository(Path(temp_dir))
            revision_commit = fixture_git(
                revision_repo, "rev-parse", "HEAD"
            ).stdout.strip().decode()
            fixture_git(
                revision_repo,
                "update-index",
                "--add",
                "--cacheinfo",
                f"160000,{revision_commit},vendor",
            )
            fixture_git(revision_repo, "commit", "-q", "-m", "gitlink vendor")
            base = fixture_git(
                revision_repo, "rev-parse", "HEAD"
            ).stdout.strip().decode()
            (revision_repo / "vendor").write_text(
                "target regular vendor\n", encoding="utf-8"
            )
            fixture_git(revision_repo, "add", "vendor")
            fixture_git(revision_repo, "commit", "-q", "-m", "regular target")
            target = fixture_git(
                revision_repo, "rev-parse", "HEAD"
            ).stdout.strip().decode()
            revision_scope = git_context.resolve_scope(
                git_context.inspect_repository(revision_repo),
                explicit_range=f"{base}..{target}",
            )

            with self.assertRaises(snapshot.UnsupportedScopedFileError):
                with snapshot.materialize_snapshot(revision_repo, revision_scope):
                    self.fail("revision gitlink layer was accepted")


class SnapshotIOBoundaryTests(unittest.TestCase):
    def assert_content_free_snapshot_error(self, error: BaseException) -> None:
        self.assertIsInstance(error, importlib.import_module("agent_review.snapshot").SnapshotError)
        chain = exception_chain_text(error)
        self.assertNotIn("PRIVATE", chain)
        self.assertNotIn("/secret", chain)
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_write_review_inputs_normalizes_raw_io_without_raw_chain(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            materialized = snapshot.Snapshot(Path(directory))
            raw = OSError(2, "PRIVATE write diagnostic", "/secret/input")
            with mock.patch.object(snapshot, "_write_file", side_effect=raw):
                with self.assertRaises(snapshot.SnapshotError) as caught:
                    materialized.write_review_inputs("brief", b"diff")

        self.assertEqual(
            str(caught.exception), "snapshot review inputs could not be written safely"
        )
        self.assert_content_free_snapshot_error(caught.exception)

    def test_lock_read_only_normalizes_raw_chmod_without_raw_chain(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "input.txt").write_text("input", encoding="utf-8")
            materialized = snapshot.Snapshot(root)
            raw = OSError(13, "PRIVATE chmod diagnostic", "/secret/input")
            with mock.patch.object(Path, "chmod", side_effect=raw):
                with self.assertRaises(snapshot.SnapshotError) as caught:
                    materialized.lock_read_only()

        self.assertEqual(
            str(caught.exception), "snapshot could not be locked read-only safely"
        )
        self.assertFalse(materialized._locked)
        self.assert_content_free_snapshot_error(caught.exception)

    def test_snapshot_walk_uses_onerror_and_never_silently_omits_failures(self) -> None:
        from agent_review import snapshot

        def failing_walk(*args, **kwargs):
            onerror = kwargs.get("onerror")
            if onerror is None:
                raise AssertionError("os.walk onerror was not supplied")
            yield ("/snapshot", [], ["partially-visible.txt"])
            onerror(OSError(13, "PRIVATE walk diagnostic", "/secret/tree"))

        with mock.patch.object(snapshot.os, "walk", side_effect=failing_walk):
            with self.assertRaises(snapshot.SnapshotError) as caught:
                snapshot._snapshot_entries(Path("/snapshot"))

        self.assertEqual(
            str(caught.exception), "snapshot tree could not be traversed safely"
        )
        self.assert_content_free_snapshot_error(caught.exception)

    def test_snapshot_error_from_write_boundary_is_not_rewrapped(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            materialized = snapshot.Snapshot(Path(directory))
            original = snapshot.SnapshotError("known safe snapshot failure")
            with mock.patch.object(snapshot, "_write_file", side_effect=original):
                with self.assertRaises(snapshot.SnapshotError) as caught:
                    materialized.write_review_inputs("brief", b"diff")

        self.assertIs(caught.exception, original)

    def test_untracked_fingerprint_close_normalizes_raw_io_without_raw_chain(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "untracked.txt").write_text("content", encoding="utf-8")
            raw = OSError(5, "PRIVATE close diagnostic", "/secret/untracked")
            with mock.patch.object(snapshot.os, "close", side_effect=raw):
                with self.assertRaises(snapshot.SnapshotError) as caught:
                    snapshot._hash_regular_file_without_following(
                        root, "untracked.txt"
                    )

        self.assertEqual(
            str(caught.exception),
            "repository-relative file could not be closed safely",
        )
        self.assert_content_free_snapshot_error(caught.exception)

    def test_fstat_failures_are_normalized_without_raw_chain(self) -> None:
        from agent_review import snapshot

        failures = (
            OSError(5, "PRIVATE fstat diagnostic", "/secret/untracked"),
            TypeError("PRIVATE fstat type failure /secret/untracked"),
            NotImplementedError("PRIVATE fstat unsupported /secret/untracked"),
        )
        for raw in failures:
            with self.subTest(error=type(raw).__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "untracked.txt").write_text("content", encoding="utf-8")
                with mock.patch.object(snapshot.os, "fstat", side_effect=raw):
                    with self.assertRaises(
                        snapshot.UnsupportedScopedFileError
                    ) as caught:
                        with snapshot._open_rooted_regular_fd(
                            root, "untracked.txt"
                        ):
                            self.fail("fstat failure allowed the body to run")

                self.assertEqual(
                    str(caught.exception),
                    "repository-relative file could not be inspected safely",
                )
                self.assert_content_free_snapshot_error(caught.exception)

    def test_fstat_failure_remains_primary_when_close_also_fails(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "untracked.txt").write_text("content", encoding="utf-8")
            raw_fstat = OSError(
                5, "PRIVATE fstat diagnostic", "/secret/untracked"
            )
            raw_close = OSError(
                5, "PRIVATE close diagnostic", "/secret/untracked"
            )
            real_close = snapshot.os.close
            close_calls = 0

            def fail_first_close(descriptor: int) -> None:
                nonlocal close_calls
                close_calls += 1
                if close_calls == 1:
                    raise raw_close
                real_close(descriptor)

            with mock.patch.object(
                snapshot.os, "fstat", side_effect=raw_fstat
            ), mock.patch.object(
                snapshot.os, "close", side_effect=fail_first_close
            ):
                with self.assertRaises(
                    snapshot.UnsupportedScopedFileError
                ) as caught:
                    with snapshot._open_rooted_regular_fd(
                        root, "untracked.txt"
                    ):
                        self.fail("fstat failure allowed the body to run")

        self.assertEqual(
            str(caught.exception),
            "repository-relative file could not be inspected safely",
        )
        self.assert_content_free_snapshot_error(caught.exception)

    def test_fstat_process_control_identity_survives_close_oserror(self) -> None:
        from agent_review import snapshot

        for control in (KeyboardInterrupt(), SystemExit(47)):
            with self.subTest(error=type(control).__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "untracked.txt").write_text("content", encoding="utf-8")
                raw_close = OSError(
                    5, "PRIVATE close diagnostic", "/secret/untracked"
                )
                real_close = snapshot.os.close
                close_calls = 0

                def fail_first_close(descriptor: int) -> None:
                    nonlocal close_calls
                    close_calls += 1
                    if close_calls == 1:
                        raise raw_close
                    real_close(descriptor)

                with mock.patch.object(
                    snapshot.os, "fstat", side_effect=control
                ), mock.patch.object(
                    snapshot.os, "close", side_effect=fail_first_close
                ):
                    with self.assertRaises(type(control)) as caught:
                        with snapshot._open_rooted_regular_fd(
                            root, "untracked.txt"
                        ):
                            self.fail("fstat control allowed the body to run")

                self.assertIs(caught.exception, control)
                self.assertIsNone(control.__cause__)
                self.assertIsNone(control.__context__)
                self.assertNotIn("PRIVATE", exception_chain_text(control))
                self.assertNotIn("/secret", exception_chain_text(control))

    def test_close_oserror_preserves_body_control_exception_identity(self) -> None:
        from agent_review import snapshot

        for body_error in (KeyboardInterrupt(), SystemExit(41)):
            with self.subTest(error=type(body_error).__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "untracked.txt").write_text("content", encoding="utf-8")
                raw_close = OSError(
                    5, "PRIVATE close diagnostic", "/secret/untracked"
                )
                real_close = snapshot.os.close
                close_calls = 0

                def fail_first_close(descriptor: int) -> None:
                    nonlocal close_calls
                    close_calls += 1
                    if close_calls == 1:
                        raise raw_close
                    real_close(descriptor)

                with mock.patch.object(
                    snapshot.os, "close", side_effect=fail_first_close
                ):
                    with self.assertRaises(type(body_error)) as caught:
                        with snapshot._open_rooted_regular_fd(
                            root, "untracked.txt"
                        ):
                            raise body_error

            self.assertIs(caught.exception, body_error)
            self.assertIsNone(body_error.__cause__)
            self.assertIsNone(body_error.__context__)
            self.assertNotIn("PRIVATE", exception_chain_text(body_error))
            self.assertNotIn("/secret", exception_chain_text(body_error))

    def test_close_oserror_preserves_snapshot_body_error_identity(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "untracked.txt").write_text("content", encoding="utf-8")
            body_error = snapshot.SnapshotError("known safe snapshot failure")
            raw_close = OSError(5, "PRIVATE close diagnostic", "/secret/untracked")
            real_close = snapshot.os.close
            close_calls = 0

            def fail_first_close(descriptor: int) -> None:
                nonlocal close_calls
                close_calls += 1
                if close_calls == 1:
                    raise raw_close
                real_close(descriptor)

            with mock.patch.object(
                snapshot.os, "close", side_effect=fail_first_close
            ):
                with self.assertRaises(snapshot.SnapshotError) as caught:
                    with snapshot._open_rooted_regular_fd(
                        root, "untracked.txt"
                    ):
                        raise body_error

        self.assertIs(caught.exception, body_error)
        self.assertIsNone(body_error.__cause__)
        self.assertIsNone(body_error.__context__)
        self.assertNotIn("PRIVATE", exception_chain_text(body_error))
        self.assertNotIn("/secret", exception_chain_text(body_error))

    def test_close_oserror_preserves_existing_body_exception_chain(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "untracked.txt").write_text("content", encoding="utf-8")
            body_error = RuntimeError("known body failure")
            existing_cause = ValueError("known existing cause")
            existing_context = LookupError("known existing context")
            body_error.__cause__ = existing_cause
            body_error.__context__ = existing_context
            raw_close = OSError(5, "PRIVATE close diagnostic", "/secret/untracked")
            real_close = snapshot.os.close
            close_calls = 0

            def fail_first_close(descriptor: int) -> None:
                nonlocal close_calls
                close_calls += 1
                if close_calls == 1:
                    raise raw_close
                real_close(descriptor)

            with mock.patch.object(
                snapshot.os, "close", side_effect=fail_first_close
            ):
                with self.assertRaises(RuntimeError) as caught:
                    with snapshot._open_rooted_regular_fd(
                        root, "untracked.txt"
                    ):
                        raise body_error

        self.assertIs(caught.exception, body_error)
        self.assertIs(body_error.__cause__, existing_cause)
        self.assertIs(body_error.__context__, existing_context)
        self.assertNotIn("PRIVATE", exception_chain_text(body_error))
        self.assertNotIn("/secret", exception_chain_text(body_error))

    def test_process_control_from_close_is_not_swallowed(self) -> None:
        from agent_review import snapshot

        for close_error in (KeyboardInterrupt(), SystemExit(43)):
            with self.subTest(error=type(close_error).__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "untracked.txt").write_text("content", encoding="utf-8")
                real_close = snapshot.os.close
                close_calls = 0

                def fail_first_close(descriptor: int) -> None:
                    nonlocal close_calls
                    close_calls += 1
                    if close_calls == 1:
                        raise close_error
                    real_close(descriptor)

                with mock.patch.object(
                    snapshot.os, "close", side_effect=fail_first_close
                ):
                    with self.assertRaises(type(close_error)) as caught:
                        with snapshot._open_rooted_regular_fd(
                            root, "untracked.txt"
                        ):
                            pass

            self.assertIs(caught.exception, close_error)

    def test_untracked_fingerprint_read_normalizes_raw_io_without_raw_chain(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "untracked.txt").write_text("content", encoding="utf-8")
            git_results = (
                mock.Mock(stdout=b""),
                mock.Mock(stdout=b""),
                mock.Mock(stdout=b""),
                mock.Mock(stdout=b"untracked.txt\0"),
            )
            raw = OSError(5, "PRIVATE read diagnostic", "/secret/untracked")
            with mock.patch.object(
                snapshot, "_git_read", side_effect=git_results
            ), mock.patch.object(snapshot.os, "read", side_effect=raw):
                with self.assertRaises(snapshot.SnapshotError) as caught:
                    snapshot.fingerprint_worktree(root)

        self.assertEqual(
            str(caught.exception), "worktree could not be fingerprinted safely"
        )
        self.assert_content_free_snapshot_error(caught.exception)

    def test_git_temp_directory_io_is_normalized_without_raw_chain(self) -> None:
        from agent_review import snapshot

        raw = OSError(5, "PRIVATE temp diagnostic", "/secret/temp")
        with mock.patch.object(
            snapshot.tempfile, "TemporaryDirectory", side_effect=raw
        ):
            with self.assertRaises(snapshot.SnapshotError) as caught:
                snapshot._git_result(Path("/repo"), "status")

        self.assertEqual(
            str(caught.exception), "isolated Git workspace could not be prepared safely"
        )
        self.assert_content_free_snapshot_error(caught.exception)

    def test_snapshot_io_does_not_swallow_process_control(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as directory:
            materialized = snapshot.Snapshot(Path(directory))
            for control in (KeyboardInterrupt(), SystemExit(31)):
                with self.subTest(control=type(control).__name__), mock.patch.object(
                    snapshot, "_write_file", side_effect=control
                ):
                    with self.assertRaises(type(control)) as caught:
                        materialized.write_review_inputs("brief", b"diff")

                self.assertIs(caught.exception, control)


class WorktreeFingerprintTests(unittest.TestCase):
    def test_finding_09_fingerprint_comparison_names_changed_components(self) -> None:
        from agent_review import snapshot

        before = snapshot.WorktreeFingerprint(
            _status_digest=b"status-before",
            _unstaged_digest=b"unstaged",
            _staged_digest=b"staged-before",
            _untracked_digest=b"untracked",
            untracked_record_count=0,
        )
        after = snapshot.WorktreeFingerprint(
            _status_digest=b"status-after",
            _unstaged_digest=b"unstaged",
            _staged_digest=b"staged-after",
            _untracked_digest=b"untracked",
            untracked_record_count=0,
        )

        comparison = snapshot.compare_fingerprints(before, after)

        self.assertEqual(comparison.changed_components, ("status", "staged"))
        self.assertEqual(comparison.changed_count, 2)

    def test_gitignored_changes_are_reported_without_invalidating_the_run(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text("ignored.cache\n", encoding="utf-8")
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "commit", "-q", "-m", "ignore cache")
            ignored = repo / "ignored.cache"
            ignored.write_text("first\n", encoding="utf-8")
            before = snapshot.fingerprint_worktree(repo)
            ignored.write_text("second\n", encoding="utf-8")
            after = snapshot.fingerprint_worktree(repo)

        comparison = snapshot.compare_fingerprints(before, after)

        self.assertFalse(comparison.changed)
        self.assertTrue(comparison.ignored_changed)

    def test_unchanged_gitignored_files_are_not_reported(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text("ignored.cache\n", encoding="utf-8")
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "commit", "-q", "-m", "ignore cache")
            (repo / "ignored.cache").write_text("stable\n", encoding="utf-8")
            before = snapshot.fingerprint_worktree(repo)
            after = snapshot.fingerprint_worktree(repo)

        comparison = snapshot.compare_fingerprints(before, after)

        self.assertFalse(comparison.changed)
        self.assertFalse(comparison.ignored_changed)

    def test_ignored_nested_repository_marker_is_fingerprinted_without_traversal(
        self,
    ) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text("ignored-repo/\n", encoding="utf-8")
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "commit", "-q", "-m", "ignore nested repository")
            ignored_repo = repo / "ignored-repo"
            ignored_repo.mkdir()
            fixture_git(ignored_repo, "init", "-q")
            (ignored_repo / "payload.txt").write_text("first\n", encoding="utf-8")

            listing = fixture_git(
                repo,
                "ls-files",
                "--others",
                "--ignored",
                "--exclude-standard",
                "-z",
            ).stdout
            self.assertEqual(listing, b"ignored-repo/\0")

            try:
                before = snapshot.fingerprint_worktree(repo)
                (ignored_repo / "payload.txt").write_text(
                    "second\n", encoding="utf-8"
                )
                after = snapshot.fingerprint_worktree(repo)
            except snapshot.SnapshotError:
                self.fail("ignored nested repository marker was rejected")

        comparison = snapshot.compare_fingerprints(before, after)

        self.assertEqual(before.ignored_record_count, 1)
        self.assertFalse(comparison.changed)
        self.assertFalse(comparison.ignored_changed)

    def test_untracked_nested_repository_marker_is_fingerprinted_without_traversal(
        self,
    ) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            nested_repo = repo / "nested-repo"
            nested_repo.mkdir()
            fixture_git(nested_repo, "init", "-q")
            (nested_repo / "payload.txt").write_text("first\n", encoding="utf-8")

            listing = fixture_git(
                repo,
                "ls-files",
                "--others",
                "--exclude-standard",
                "-z",
            ).stdout
            self.assertEqual(listing, b"nested-repo/\0")

            try:
                before = snapshot.fingerprint_worktree(repo)
                (nested_repo / "payload.txt").write_text(
                    "second\n", encoding="utf-8"
                )
                after = snapshot.fingerprint_worktree(repo)
            except snapshot.SnapshotError:
                self.fail("untracked nested repository marker was rejected")

        comparison = snapshot.compare_fingerprints(before, after)

        self.assertEqual(before.untracked_record_count, 1)
        self.assertFalse(comparison.changed)

    def test_directory_marker_appearance_and_removal_change_the_fingerprint(
        self,
    ) -> None:
        # Uses the ignored component: `git status` never reports ignored paths,
        # so `ignored_changed` isolates the directory-marker record itself.
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text("nested\n", encoding="utf-8")
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "commit", "-q", "-m", "ignore nested")
            nested_repo = repo / "nested"

            absent = snapshot.fingerprint_worktree(repo)
            nested_repo.mkdir()
            fixture_git(nested_repo, "init", "-q")
            (nested_repo / "payload.txt").write_text("payload\n", encoding="utf-8")
            present = snapshot.fingerprint_worktree(repo)
            shutil.rmtree(nested_repo)
            removed = snapshot.fingerprint_worktree(repo)

        self.assertTrue(snapshot.compare_fingerprints(absent, present).ignored_changed)
        self.assertTrue(snapshot.compare_fingerprints(present, removed).ignored_changed)

    def test_directory_marker_is_distinguishable_from_a_file_of_the_same_name(
        self,
    ) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text("nested\n", encoding="utf-8")
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "commit", "-q", "-m", "ignore nested")

            # An empty file, so the only differences left between the two
            # fingerprints are the record path and its kind.
            (repo / "nested").write_text("", encoding="utf-8")
            as_file = snapshot.fingerprint_worktree(repo)

            (repo / "nested").unlink()
            nested_repo = repo / "nested"
            nested_repo.mkdir()
            fixture_git(nested_repo, "init", "-q")
            as_marker = snapshot.fingerprint_worktree(repo)

        self.assertTrue(
            snapshot.compare_fingerprints(as_file, as_marker).ignored_changed
        )

    def test_finding_09_ignored_untracked_changes_do_not_invalidate_fingerprint(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text("ignored.cache\n", encoding="utf-8")
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "commit", "-q", "-m", "ignore cache")
            ignored = repo / "ignored.cache"
            ignored.write_text("first\n", encoding="utf-8")
            before = snapshot.fingerprint_worktree(repo)
            ignored.write_text("second\n", encoding="utf-8")
            after = snapshot.fingerprint_worktree(repo)

        self.assertFalse(snapshot.compare_fingerprints(before, after).changed)

    def test_fingerprint_detects_reviewable_layers_but_ignores_gitignored_changes(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            (repo / ".gitignore").write_text(
                "credentials.local\n", encoding="utf-8"
            )
            fixture_git(repo, "add", ".gitignore")
            fixture_git(repo, "commit", "-q", "-m", "ignore secret fixture")
            clean = snapshot.fingerprint_worktree(repo)

            (repo / "tracked.txt").write_text("unstaged\n", encoding="utf-8")
            unstaged = snapshot.fingerprint_worktree(repo)
            self.assertTrue(snapshot.compare_fingerprints(clean, unstaged).changed)

            fixture_git(repo, "add", "tracked.txt")
            staged = snapshot.fingerprint_worktree(repo)
            self.assertTrue(snapshot.compare_fingerprints(unstaged, staged).changed)

            secret_name = "credentials.local"
            (repo / secret_name).write_text("FIRST SECRET VALUE\n", encoding="utf-8")
            first_secret = snapshot.fingerprint_worktree(repo)
            (repo / secret_name).write_text("SECOND SECRET VALUE\n", encoding="utf-8")
            second_secret = snapshot.fingerprint_worktree(repo)
            secret_comparison = snapshot.compare_fingerprints(
                first_secret, second_secret
            )
            self.assertFalse(secret_comparison.changed)
            self.assertEqual(secret_comparison.changed_count, 0)
            self.assertTrue(secret_comparison.ignored_changed)

            (repo / "pointer").symlink_to("first-target")
            first_link = snapshot.fingerprint_worktree(repo)
            (repo / "pointer").unlink()
            (repo / "pointer").symlink_to("second-target")
            second_link = snapshot.fingerprint_worktree(repo)
            self.assertTrue(
                snapshot.compare_fingerprints(first_link, second_link).changed
            )

        self.assertEqual(
            set(vars(secret_comparison)),
            {
                "changed",
                "changed_count",
                "changed_components",
                "ignored_changed",
            },
        )
        self.assertNotIn(secret_name, repr(first_secret))
        self.assertNotIn("FIRST SECRET VALUE", repr(first_secret))
        with self.assertRaises(FrozenInstanceError):
            first_secret.untracked_record_count = 0

    def test_fingerprint_does_not_run_repository_configured_commands_or_mutate_state(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            repo = initialize_repository(Path(temp_dir))
            markers = repo / "markers"
            commands = repo / "commands"
            hooks = repo / "hooks"
            markers.mkdir()
            commands.mkdir()
            hooks.mkdir()

            def marker_script(path: Path, marker: Path) -> None:
                path.write_text(
                    "#!/bin/sh\n"
                    f": > {shlex.quote(str(marker))}\n"
                    "exit 1\n",
                    encoding="utf-8",
                )
                path.chmod(0o755)

            fsmonitor_marker = markers / "fsmonitor"
            external_marker = markers / "external"
            textconv_marker = markers / "textconv"
            hook_marker = markers / "hook"
            fsmonitor = commands / "fsmonitor.sh"
            external = commands / "external.sh"
            textconv = commands / "textconv.sh"
            hook = hooks / "post-index-change"
            marker_script(fsmonitor, fsmonitor_marker)
            marker_script(external, external_marker)
            marker_script(textconv, textconv_marker)
            marker_script(hook, hook_marker)
            (repo / ".gitattributes").write_text(
                "tracked.txt diff=marked\n", encoding="utf-8"
            )
            fixture_git(repo, "add", ".gitattributes")
            fixture_git(repo, "commit", "-q", "-m", "attributes")
            fixture_git(repo, "config", "--local", "core.fsmonitor", str(fsmonitor))
            fixture_git(repo, "config", "--local", "diff.external", str(external))
            fixture_git(repo, "config", "--local", "diff.marked.textconv", str(textconv))
            fixture_git(repo, "config", "--local", "core.hooksPath", str(hooks))
            (repo / "tracked.txt").write_text("dirty but preserved\n", encoding="utf-8")
            index_path = Path(
                fixture_git(repo, "rev-parse", "--git-path", "index")
                .stdout.strip()
                .decode()
            )
            if not index_path.is_absolute():
                index_path = repo / index_path
            index_before = index_path.read_bytes()
            content_before = (repo / "tracked.txt").read_bytes()

            first = snapshot.fingerprint_worktree(repo)
            second = snapshot.fingerprint_worktree(repo)

            self.assertFalse(snapshot.compare_fingerprints(first, second).changed)
            self.assertEqual(index_path.read_bytes(), index_before)
            self.assertEqual((repo / "tracked.txt").read_bytes(), content_before)
            for marker in (
                fsmonitor_marker,
                external_marker,
                textconv_marker,
                hook_marker,
            ):
                with self.subTest(marker=marker.name):
                    self.assertFalse(marker.exists())

    def test_untracked_fingerprint_parent_swap_fails_closed(self) -> None:
        from agent_review import snapshot

        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            repo = initialize_repository(parent)
            source_dir = repo / "untracked-dir"
            source_dir.mkdir()
            (source_dir / "payload.txt").write_text(
                "repository untracked\n", encoding="utf-8"
            )
            outside = parent / "outside"
            outside.mkdir()
            (outside / "payload.txt").write_text(
                "outside untracked\n", encoding="utf-8"
            )
            real_hash = snapshot._hash_regular_file_without_following
            swapped = False

            def swap_then_hash(*args, **kwargs):
                nonlocal swapped
                if not swapped:
                    swapped = True
                    source_dir.rename(repo / "untracked-dir-original")
                    source_dir.symlink_to(outside, target_is_directory=True)
                return real_hash(*args, **kwargs)

            with mock.patch.object(
                snapshot,
                "_hash_regular_file_without_following",
                side_effect=swap_then_hash,
            ):
                with self.assertRaises(snapshot.SnapshotError) as raised:
                    snapshot.fingerprint_worktree(repo)

        self.assertNotIn("untracked-dir", str(raised.exception))
        self.assertNotIn("outside untracked", str(raised.exception))


class GrokExecutionConfigExclusionTests(unittest.TestCase):
    def test_grok_directory_is_execution_config(self) -> None:
        from agent_review.snapshot import EXECUTION_CONFIG_DIRS

        self.assertIn(".grok", EXECUTION_CONFIG_DIRS)

    def test_cursor_directory_is_execution_config(self) -> None:
        from agent_review.snapshot import EXECUTION_CONFIG_DIRS

        self.assertIn(".cursor", EXECUTION_CONFIG_DIRS)

    def test_existing_execution_config_dirs_are_preserved(self) -> None:
        from agent_review.snapshot import EXECUTION_CONFIG_DIRS

        self.assertTrue(
            {".claude", ".codex", ".agents"}.issubset(EXECUTION_CONFIG_DIRS)
        )

    def test_existing_project_instruction_files_are_preserved(self) -> None:
        from agent_review.snapshot import PROJECT_INSTRUCTION_FILES

        self.assertTrue(
            {"agents.md", "claude.md", "claude.local.md"}.issubset(
                PROJECT_INSTRUCTION_FILES
            )
        )

    def test_grok_and_cursor_paths_are_dropped_at_any_depth(self) -> None:
        from agent_review import snapshot
        from agent_review.git_context import ReviewScope

        scope = ReviewScope(
            root=Path("/repo"),
            kind="working_tree",
            label="working-tree:HEAD",
            snapshot_revision="a" * 40,
            changed_paths=(
                ".grok/sandbox.toml",
                "sub/.grok/config.toml",
                ".cursor/settings.json",
                "src/app.py",
            ),
            paths=(),
            range_spec="HEAD",
            diff_revision="a" * 40,
        )

        result = snapshot.filter_sensitive_review_paths(scope, ())

        self.assertEqual(result.diff_paths, ("src/app.py",))
        self.assertEqual(result.skipped_execution_config_count, 3)
        self.assertEqual(
            tuple((item.path, item.reason) for item in result.dropped),
            (
                (".grok/sandbox.toml", "execution-config"),
                ("sub/.grok/config.toml", "execution-config"),
                (".cursor/settings.json", "execution-config"),
            ),
        )

    def test_cursorrules_and_cursorignore_root_files_are_dropped(self) -> None:
        from agent_review import snapshot
        from agent_review.git_context import ReviewScope

        scope = ReviewScope(
            root=Path("/repo"),
            kind="working_tree",
            label="working-tree:HEAD",
            snapshot_revision="a" * 40,
            changed_paths=(
                ".cursorrules",
                ".cursorignore",
                "src/app.py",
            ),
            paths=(),
            range_spec="HEAD",
            diff_revision="a" * 40,
        )

        result = snapshot.filter_sensitive_review_paths(scope, ())

        self.assertEqual(result.diff_paths, ("src/app.py",))
        self.assertEqual(result.skipped_execution_config_count, 2)
        self.assertEqual(
            tuple((item.path, item.reason) for item in result.dropped),
            (
                (".cursorrules", "execution-config"),
                (".cursorignore", "execution-config"),
            ),
        )


if __name__ == "__main__":
    unittest.main()
