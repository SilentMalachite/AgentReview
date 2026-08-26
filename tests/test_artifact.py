import contextlib
from collections.abc import Callable
import errno
import json
import os
from pathlib import Path
import stat
import tempfile
import types
import unittest
from unittest import mock

import agent_review.artifact as artifact
import agent_review.models as models

from agent_review.artifact import (
    ARTIFACT_SCHEMA_VERSION,
    AlreadyVerifiedError,
    ArtifactConflictError,
    ArtifactDurabilityError,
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
    finalize_run,
    record_verification,
    render_cli_markdown,
    render_markdown,
)
from agent_review.models import (
    Finding,
    FindingRecord,
    ReviewMode,
    ReviewRun,
    Severity,
    Verdict,
)


def make_finding(
    finding_id: str,
    *,
    severity: Severity = Severity.HIGH,
    title: str | None = None,
    path: str | None = None,
) -> Finding:
    return Finding(
        id=finding_id,
        severity=severity,
        title=title or f"Title for {finding_id}",
        path=path if path is not None else f"src/{finding_id.lower()}.py",
        location="line 12",
        category="correctness",
        evidence=f"Reviewer evidence for {finding_id}",
        explanation=f"Reviewer rationale for {finding_id}",
        suggested_direction=f"Direction for {finding_id}",
    )


def make_run(*, pending: int = 2, run_id: str = "run-001") -> ReviewRun:
    findings = [
        FindingRecord(
            finding=make_finding(
                f"AR-{number:03d}",
                severity=Severity.HIGH if number == 1 else Severity.MEDIUM,
            )
        )
        for number in range(1, pending + 1)
    ]
    return ReviewRun(
        schema_version=ARTIFACT_SCHEMA_VERSION,
        run_id=run_id,
        mode=ReviewMode.MILESTONE,
        reviewer="Claude Code",
        review_range="main..feature",
        context=("SPEC.md", "docs/plan.md"),
        coverage=models.CoverageReport(
            requested_paths=("src/ar-001.py", "production.env"),
            reviewed_paths=("src/ar-001.py",),
            dropped=(models.DroppedPath("production.env", "sensitive"),),
        ),
        findings=findings,
    )


def verify_all(run: ReviewRun) -> None:
    for index, record in enumerate(run.findings):
        verdict = Verdict.INVALID if index else Verdict.VALID
        record_verification(
            run,
            record.finding.id,
            verdict=verdict,
            evidence=f"Primary evidence {index}",
            reasoning=f"Primary reasoning {index}",
            action="NO_CHANGE" if verdict is Verdict.INVALID else "FIXED",
        )


def exception_chain_text(error: BaseException) -> str:
    values: list[str] = []
    current: BaseException | None = error
    while current is not None:
        values.append(str(current))
        current = current.__cause__ or current.__context__
    return "\n".join(values)


class RendererTests(unittest.TestCase):
    def test_markdown_marks_unrecorded_coverage_distinctly_from_empty(self) -> None:
        run = make_run(pending=1)
        run.coverage = artifact.UNRECORDED_COVERAGE
        state = ArtifactState(run=run, generation=1, status="OPEN")

        markdown = render_markdown(state)

        self.assertIn("Coverage was not recorded for this run.", markdown)
        self.assertNotIn("Requested paths: (none)", markdown)

    def test_markdown_contains_complete_state_in_finding_order(self) -> None:
        run = make_run()
        record_verification(
            run,
            "AR-001",
            verdict=Verdict.PARTIALLY_VALID,
            evidence="Primary evidence",
            reasoning="Primary reasoning",
            action="FIXED_VERIFIED_PORTION",
        )
        state = ArtifactState(run=run, generation=7, status="OPEN")

        markdown = render_markdown(state)

        required = (
            "# AgentReview Result",
            "State generation: 7",
            "Mode: milestone",
            "Reviewer: Claude Code",
            "Review range: main..feature",
            "Context: SPEC.md, docs/plan.md",
            "## Coverage",
            "Requested paths: src/ar-001.py, production.env",
            "Reviewed paths: src/ar-001.py",
            "Dropped path: production.env (sensitive)",
            "## Finding AR-001",
            "Severity: HIGH",
            "Category: correctness",
            "Path: src/ar-001.py",
            "Location: line 12",
            "Reviewer evidence: Reviewer evidence for AR-001",
            "Reviewer assessment: Reviewer rationale for AR-001",
            "Suggested direction: Direction for AR-001",
            "### Primary-agent verification",
            "Verdict: PARTIALLY_VALID",
            "Evidence: Primary evidence",
            "Reasoning: Primary reasoning",
            "Action: FIXED_VERIFIED_PORTION",
            "## Validation",
            "Results: PENDING",
        )
        for text in required:
            with self.subTest(text=text):
                self.assertIn(text, markdown)
        self.assertLess(
            markdown.index("## Finding AR-001"),
            markdown.index("## Finding AR-002"),
        )

    def test_markdown_uses_the_planned_human_readable_shape(self) -> None:
        run = make_run(pending=1)
        run.mode = ReviewMode.QUICK

        markdown = render_markdown(ArtifactState(run, generation=1, status="OPEN"))

        self.assertIn("Mode: quick", markdown)
        self.assertIn("Reviewer: Claude Code", markdown)
        self.assertIn("Review range: main..feature", markdown)
        self.assertIn("## Finding AR-001", markdown)
        self.assertIn("Severity: HIGH", markdown)
        self.assertIn("Category: correctness", markdown)
        self.assertIn("Location: line 12", markdown)
        self.assertIn("Verdict: PENDING", markdown)

    def test_untrusted_markdown_cannot_create_a_forged_section(self) -> None:
        run = make_run(pending=1)
        run.findings[0] = FindingRecord(
            make_finding("AR-001", title="real\n## Forged\n```\nattack")
        )

        markdown = render_markdown(ArtifactState(run, generation=1, status="OPEN"))

        self.assertNotIn("\n## Forged\n", markdown)
        self.assertIn(r"real\n## Forged\n\`\`\`\nattack", markdown)

    def test_surrogates_and_controls_render_as_safe_single_line_text(self) -> None:
        run = make_run(pending=1)
        run.findings[0] = FindingRecord(
            make_finding("AR-001", title="bad\ud800\r\n# forged <tag>")
        )

        markdown = render_markdown(ArtifactState(run, generation=1, status="OPEN"))

        markdown.encode("utf-8", errors="strict")
        self.assertIn(r"Title: bad\ud800\r\n# forged \<tag\>", markdown)
        self.assertNotIn("\n# forged", markdown)

    def test_render_is_deterministic(self) -> None:
        state = ArtifactState(make_run(), generation=1, status="OPEN")

        self.assertEqual(render_markdown(state), render_markdown(state))


class CliMarkdownRendererTests(unittest.TestCase):
    @staticmethod
    def _paths(
        json_path: str = "/tmp/reviews/review.json",
        markdown_path: str = "/tmp/reviews/review.md",
    ) -> ArtifactPaths:
        return ArtifactPaths(Path(json_path), Path(markdown_path))

    def test_cli_markdown_starts_with_the_artifact_rendering(self) -> None:
        state = ArtifactState(make_run(pending=1), generation=1, status="OPEN")

        rendered = render_cli_markdown(self._paths(), state)

        self.assertTrue(rendered.startswith(render_markdown(state)))

    def test_cli_markdown_appends_both_paths_under_one_artifact_section(self) -> None:
        state = ArtifactState(make_run(), generation=1, status="OPEN")
        paths = self._paths("/tmp/reviews/run.json", "/tmp/reviews/run.md")

        rendered = render_cli_markdown(paths, state)

        suffix = rendered[len(render_markdown(state)) :]
        self.assertEqual(
            suffix,
            "\n## Artifact\n"
            "JSON path: /tmp/reviews/run.json\n"
            "Markdown path: /tmp/reviews/run.md\n",
        )

    def test_cli_markdown_is_deterministic(self) -> None:
        state = ArtifactState(make_run(pending=1), generation=1, status="OPEN")
        paths = self._paths()

        self.assertEqual(
            render_cli_markdown(paths, state), render_cli_markdown(paths, state)
        )


class PureVerificationGateTests(unittest.TestCase):
    def test_record_rejects_unknown_id_without_mutation(self) -> None:
        run = make_run(pending=1)
        before = run.to_dict()

        with self.assertRaises(UnknownFindingError):
            record_verification(
                run,
                "AR-999",
                verdict=Verdict.VALID,
                evidence="evidence",
                reasoning="reasoning",
                action="FIXED",
            )

        self.assertEqual(run.to_dict(), before)

    def test_record_rejects_double_verification(self) -> None:
        run = make_run(pending=1)
        record_verification(
            run,
            "AR-001",
            verdict=Verdict.VALID,
            evidence="evidence",
            reasoning="reasoning",
            action="FIXED",
        )

        with self.assertRaises(AlreadyVerifiedError):
            record_verification(
                run,
                "AR-001",
                verdict=Verdict.INVALID,
                evidence="new evidence",
                reasoning="new reasoning",
                action="NO_CHANGE",
            )

        self.assertEqual(run.findings[0].verification.verdict, Verdict.VALID)

    def test_record_rejects_unknown_verdict_without_mutation(self) -> None:
        run = make_run(pending=1)
        before = run.to_dict()

        with self.assertRaises(InvalidVerdictError):
            record_verification(
                run,
                "AR-001",
                verdict="MAYBE",  # type: ignore[arg-type]
                evidence="evidence",
                reasoning="reasoning",
                action="FIXED",
            )

        self.assertEqual(run.to_dict(), before)

    def test_record_rejects_each_blank_field_without_mutation(self) -> None:
        for field in ("evidence", "reasoning", "action"):
            with self.subTest(field=field):
                run = make_run(pending=1)
                values = {
                    "evidence": "evidence",
                    "reasoning": "reasoning",
                    "action": "FIXED",
                }
                values[field] = " \t\n"
                before = run.to_dict()

                with self.assertRaises(VerificationIncompleteError):
                    record_verification(
                        run,
                        "AR-001",
                        verdict=Verdict.VALID,
                        **values,
                    )

                self.assertEqual(run.to_dict(), before)

    def test_invalid_requires_exact_no_change(self) -> None:
        run = make_run(pending=1)

        with self.assertRaises(InvalidActionError):
            record_verification(
                run,
                "AR-001",
                verdict=Verdict.INVALID,
                evidence="evidence",
                reasoning="reasoning",
                action="no_change",
            )

        self.assertIsNone(run.findings[0].verification.verdict)

    def test_cannot_finalize_pending_finding_without_mutation(self) -> None:
        run = make_run(pending=1)

        with self.assertRaises(PendingVerificationError):
            finalize_run(run, commands=["python3 -m unittest"], result="PASS")

        self.assertEqual(run.validation_commands, [])
        self.assertEqual(run.validation_result, "PENDING")

    def test_finalize_rejects_empty_commands_and_pending_result(self) -> None:
        for commands, result in (([], "PASS"), (["   "], "PASS"), (["tests"], "PENDING")):
            with self.subTest(commands=commands, result=result):
                run = make_run(pending=1)
                verify_all(run)
                with self.assertRaises(InvalidValidationError):
                    finalize_run(run, commands=commands, result=result)
                self.assertEqual(run.validation_result, "PENDING")

    def test_pass_marks_complete(self) -> None:
        run = make_run(pending=1)
        verify_all(run)

        status = finalize_run(run, commands=["python3 -m unittest"], result="PASS")

        self.assertEqual(status, "COMPLETE")
        self.assertEqual(run.validation_result, "PASS")

    def test_fail_is_recorded_but_not_complete(self) -> None:
        run = make_run(pending=1)
        verify_all(run)

        with self.assertRaises(ValidationFailedError):
            finalize_run(run, commands=["python3 -m unittest"], result="FAIL")

        self.assertEqual(run.validation_commands, ["python3 -m unittest"])
        self.assertEqual(run.validation_result, "FAIL")


class ArtifactCapabilityTests(unittest.TestCase):
    def test_missing_safety_capabilities_fail_before_any_filesystem_change(self) -> None:
        missing_dir_fd = set(os.supports_dir_fd) - {os.open}
        missing_follow_symlinks = set(os.supports_follow_symlinks) - {os.stat}
        incomplete_replace_signature = types.SimpleNamespace(
            parameters={"src": object(), "dst": object()}
        )
        cases = (
            ("non-posix", mock.patch("agent_review.artifact.os.name", "nt")),
            ("fcntl", mock.patch("agent_review.artifact.fcntl", None)),
            (
                "flock",
                mock.patch(
                    "agent_review.artifact.fcntl",
                    types.SimpleNamespace(LOCK_EX=1, LOCK_UN=2),
                ),
            ),
            (
                "flock-locks",
                mock.patch(
                    "agent_review.artifact.fcntl",
                    types.SimpleNamespace(flock=lambda *_: None),
                ),
            ),
            (
                "O_NOFOLLOW",
                mock.patch("agent_review.artifact.os.O_NOFOLLOW", 0),
            ),
            (
                "O_DIRECTORY",
                mock.patch("agent_review.artifact.os.O_DIRECTORY", 0),
            ),
            (
                "open-dir-fd",
                mock.patch(
                    "agent_review.artifact.os.supports_dir_fd", missing_dir_fd
                ),
            ),
            (
                "dir-fd-set",
                mock.patch(
                    "agent_review.artifact.os.supports_dir_fd", None
                ),
            ),
            (
                "stat-follow-symlinks",
                mock.patch(
                    "agent_review.artifact.os.supports_follow_symlinks",
                    missing_follow_symlinks,
                ),
            ),
            (
                "follow-symlinks-set",
                mock.patch(
                    "agent_review.artifact.os.supports_follow_symlinks",
                    None,
                ),
            ),
            (
                "replace-dir-fd",
                mock.patch(
                    "agent_review.artifact.inspect.signature",
                    return_value=incomplete_replace_signature,
                ),
            ),
            (
                "replace-signature-inspection",
                mock.patch(
                    "agent_review.artifact.inspect.signature",
                    side_effect=ValueError("private-signature-diagnostic"),
                ),
            ),
            ("fsync", mock.patch("agent_review.artifact.os.fsync", None)),
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            for index, (name, missing_capability) in enumerate(cases):
                with self.subTest(capability=name):
                    root = parent / f"missing-repository-{index}"
                    self.assertFalse(root.exists())
                    with missing_capability:
                        with self.assertRaises(ArtifactSafetyError) as raised:
                            ArtifactStore(root)
                    self.assertFalse(root.exists())
                    self.assertNotIn(str(root), str(raised.exception))
                    self.assertIsNone(raised.exception.__cause__)
                    self.assertIsNone(raised.exception.__context__)

    def test_each_required_dir_fd_operation_is_checked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            for index, operation in enumerate(
                (os.open, os.mkdir, os.unlink, os.stat)
            ):
                with self.subTest(operation=operation.__name__):
                    root = parent / f"missing-dir-fd-{index}"
                    supported = set(os.supports_dir_fd) - {operation}
                    with mock.patch(
                        "agent_review.artifact.os.supports_dir_fd", supported
                    ):
                        with self.assertRaises(ArtifactSafetyError):
                            ArtifactStore(root)
                    self.assertFalse(root.exists())

    def test_each_required_os_primitive_is_checked_without_io(self) -> None:
        primitives = (
            "open",
            "mkdir",
            "unlink",
            "stat",
            "lstat",
            "replace",
            "fsync",
            "fdopen",
            "fstat",
            "read",
            "close",
        )
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            for index, primitive in enumerate(primitives):
                with self.subTest(primitive=primitive):
                    root = parent / f"missing-primitive-{index}"
                    with mock.patch(
                        f"agent_review.artifact.os.{primitive}", None
                    ):
                        with self.assertRaises(ArtifactSafetyError):
                            ArtifactStore(root)
                    self.assertFalse(root.exists())


class ArtifactStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = ArtifactStore(self.root)

    def create(self, *, basename: str = "review") -> ArtifactPaths:
        return self.store.create(make_run(), basename=basename)

    def test_finding_10_artifact_schema_is_v2(self) -> None:
        self.assertEqual(ARTIFACT_SCHEMA_VERSION, 2)

    def test_schema_v1_artifact_is_migrated_on_load_and_stays_verifiable(self) -> None:
        paths = self.store.create(make_run(pending=1), basename="legacy-v1")
        payload = json.loads(paths.json_path.read_text(encoding="utf-8"))
        payload["schema_version"] = 1
        payload["run"]["schema_version"] = 1
        del payload["run"]["coverage"]
        paths.json_path.write_text(json.dumps(payload), encoding="utf-8")

        state = self.store.load(paths.json_path)

        self.assertEqual(state.run.schema_version, ARTIFACT_SCHEMA_VERSION)
        self.assertEqual(
            state.run.coverage, models.CoverageReport((), (), ())
        )

        self.store.record(
            paths.json_path,
            "AR-001",
            verdict=Verdict.VALID,
            evidence="Primary evidence",
            reasoning="Primary reasoning",
            action="FIXED",
        )
        upgraded = json.loads(paths.json_path.read_text(encoding="utf-8"))

        self.assertEqual(upgraded["schema_version"], ARTIFACT_SCHEMA_VERSION)
        self.assertEqual(
            upgraded["run"]["schema_version"], ARTIFACT_SCHEMA_VERSION
        )

    def test_schema_v1_artifact_carrying_coverage_is_rejected(self) -> None:
        paths = self.store.create(make_run(pending=1), basename="legacy-v1-bad")
        payload = json.loads(paths.json_path.read_text(encoding="utf-8"))
        payload["schema_version"] = 1
        payload["run"]["schema_version"] = 1
        paths.json_path.write_text(json.dumps(payload), encoding="utf-8")

        with self.assertRaises(ArtifactFormatError):
            self.store.load(paths.json_path)

    def test_coverage_accepts_posix_legal_paths_rejected_by_finding_paths(self) -> None:
        run = make_run(pending=1)
        run.coverage = models.CoverageReport(
            requested_paths=("a\\b.txt", "c:test.txt", "production.env"),
            reviewed_paths=("a\\b.txt", "c:test.txt"),
            dropped=(models.DroppedPath("production.env", "sensitive"),),
        )

        paths = self.store.create(run, basename="posix-legal-coverage")
        reloaded = self.store.load(paths.json_path)

        self.assertEqual(
            reloaded.run.coverage.reviewed_paths, ("a\\b.txt", "c:test.txt")
        )

    @staticmethod
    def fail_fsync_for_directory(
        target: Path,
        secret: str,
        *,
        error_number: int = errno.EIO,
        failure_at: int = 1,
    ) -> Callable[[int], None]:
        matching_calls = 0

        def fsync(descriptor: int) -> None:
            nonlocal matching_calls
            descriptor_info = os.fstat(descriptor)
            target_info = target.stat()
            if (
                descriptor_info.st_dev,
                descriptor_info.st_ino,
            ) == (target_info.st_dev, target_info.st_ino):
                matching_calls += 1
                if matching_calls == failure_at:
                    raise OSError(error_number, secret)

        return fsync

    def test_create_uses_same_run_and_generation_in_json_and_markdown(self) -> None:
        paths = self.create()

        payload = json.loads(paths.json_path.read_text(encoding="utf-8"))
        markdown = paths.markdown_path.read_text(encoding="utf-8")
        loaded = self.store.load(paths.json_path)

        self.assertEqual(payload["artifact_type"], "agent-review")
        self.assertEqual(payload["schema_version"], ARTIFACT_SCHEMA_VERSION)
        self.assertEqual(payload["generation"], 1)
        self.assertEqual(payload["run"]["run_id"], "run-001")
        self.assertEqual(
            payload["run"]["coverage"],
            {
                "requested_paths": ["src/ar-001.py", "production.env"],
                "reviewed_paths": ["src/ar-001.py"],
                "dropped": [{"path": "production.env", "reason": "sensitive"}],
            },
        )
        self.assertIn("State generation: 1", markdown)
        self.assertEqual(loaded.run.run_id, "run-001")
        self.assertEqual(loaded.generation, 1)
        self.assertEqual(paths.json_path.stem, paths.markdown_path.stem)

    def test_create_rejects_noncanonical_finding_ids_without_disclosure(self) -> None:
        invalid_ids = (
            "AR-12",
            "AR-1234",
            "ar-123",
            "AR-１２３",
            "AR-123\nsecret",
        )
        for index, invalid_id in enumerate(invalid_ids):
            with self.subTest(invalid_id=invalid_id):
                run = make_run(pending=1)
                run.findings[0] = FindingRecord(make_finding(invalid_id))

                with self.assertRaises(ArtifactFormatError) as raised:
                    self.store.create(run, basename=f"invalid-id-{index}")

                self.assertNotIn(invalid_id, exception_chain_text(raised.exception))
                self.assertFalse(
                    (
                        self.root
                        / ".agent-review"
                        / "reviews"
                        / f"invalid-id-{index}.json"
                    ).exists()
                )

    def test_create_enforces_canonical_finding_path_parity_contract(self) -> None:
        cases = (
            ("src/main.py", True),
            ("README", True),
            ("日本語/実装.py", True),
            ("src/.hidden", True),
            ("", False),
            (".", False),
            ("src//main.py", False),
            ("src/./main.py", False),
            ("src\\main.py", False),
            ("src/nu\x00ll.py", False),
            ("src/control\x1f.py", False),
            ("src/delete\x7f.py", False),
            ("/etc/passwd", False),
            ("C:/Windows/system.ini", False),
            ("../outside", False),
            ("src/../outside", False),
            ("src/main.py/", False),
        )
        for index, (finding_path, valid) in enumerate(cases):
            with self.subTest(path=finding_path, valid=valid):
                run = make_run(pending=1)
                run.findings[0] = FindingRecord(
                    make_finding("AR-001", path=finding_path)
                )
                basename = f"path-contract-{index}"
                if valid:
                    paths = self.store.create(run, basename=basename)
                    self.assertEqual(
                        self.store.load(paths.json_path)
                        .run.findings[0]
                        .finding.path,
                        finding_path,
                    )
                else:
                    with self.assertRaises(ArtifactFormatError) as raised:
                        self.store.create(run, basename=basename)
                    if finding_path not in {"", "."}:
                        self.assertNotIn(
                            finding_path, exception_chain_text(raised.exception)
                        )

    def test_default_name_has_timestamp_mode_and_random_suffix(self) -> None:
        paths = self.store.create(make_run())

        self.assertRegex(
            paths.json_path.name,
            r"^\d{8}T\d{6}\.\d{6}Z-milestone-[0-9a-f]{8}\.json$",
        )

    def test_new_agent_review_directory_fsyncs_repository_before_progress(self) -> None:
        secret = "private-root-directory-fsync-diagnostic"
        with mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=self.fail_fsync_for_directory(self.root, secret),
        ):
            with self.assertRaises(ArtifactDurabilityError) as raised:
                self.create(basename="root-fsync-failure")

        self.assertNotIn(secret, exception_chain_text(raised.exception))
        self.assertIsNone(raised.exception.json_path)
        self.assertTrue((self.root / ".agent-review").is_dir())
        self.assertFalse((self.root / ".agent-review" / "reviews").exists())
        self.assertEqual(list(self.root.rglob("*.json")), [])
        self.assertEqual(list(self.root.rglob("*.md")), [])

        repository_fsync_observed = False

        def observe_repository_fsync(descriptor: int) -> None:
            nonlocal repository_fsync_observed
            descriptor_info = os.fstat(descriptor)
            repository_info = self.root.stat()
            if (
                descriptor_info.st_dev,
                descriptor_info.st_ino,
            ) == (repository_info.st_dev, repository_info.st_ino):
                repository_fsync_observed = True

        with mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=observe_repository_fsync,
        ):
            paths = self.create(basename="root-fsync-retry")

        self.assertTrue(repository_fsync_observed)
        self.assertTrue(paths.json_path.exists())
        self.assertTrue(paths.markdown_path.exists())

    def test_new_reviews_directory_fsyncs_parent_before_artifact_files(self) -> None:
        secret = "private-agent-review-directory-fsync-diagnostic"
        agent_review = self.root / ".agent-review"
        with mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=self.fail_fsync_for_directory(agent_review, secret),
        ):
            with self.assertRaises(ArtifactDurabilityError) as raised:
                self.create(basename="reviews-fsync-failure")

        self.assertNotIn(secret, exception_chain_text(raised.exception))
        self.assertIsNone(raised.exception.json_path)
        self.assertTrue(agent_review.is_dir())
        self.assertTrue((agent_review / "reviews").is_dir())
        self.assertEqual(list(agent_review.rglob("*.json")), [])
        self.assertEqual(list(agent_review.rglob("*.md")), [])

        agent_review_fsync_observed = False

        def observe_agent_review_fsync(descriptor: int) -> None:
            nonlocal agent_review_fsync_observed
            descriptor_info = os.fstat(descriptor)
            agent_review_info = agent_review.stat()
            if (
                descriptor_info.st_dev,
                descriptor_info.st_ino,
            ) == (agent_review_info.st_dev, agent_review_info.st_ino):
                agent_review_fsync_observed = True

        with mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=observe_agent_review_fsync,
        ):
            paths = self.create(basename="reviews-fsync-retry")

        self.assertTrue(agent_review_fsync_observed)
        self.assertTrue(paths.json_path.exists())
        self.assertTrue(paths.markdown_path.exists())

    def test_create_never_overwrites_existing_file(self) -> None:
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        existing = output / "review.json"
        existing.write_text("sentinel", encoding="utf-8")

        with self.assertRaises(ArtifactExistsError):
            self.create()

        self.assertEqual(existing.read_text(encoding="utf-8"), "sentinel")
        self.assertFalse((output / "review.md").exists())

    def test_create_never_overwrites_existing_markdown(self) -> None:
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        existing = output / "review.md"
        existing.write_text("sentinel", encoding="utf-8")

        with self.assertRaises(ArtifactExistsError):
            self.create()

        self.assertEqual(existing.read_text(encoding="utf-8"), "sentinel")
        self.assertFalse((output / "review.json").exists())

    def test_create_markdown_fsync_failure_keeps_json_for_repair(self) -> None:
        regular_file_fsyncs = 0

        def fail_markdown_fsync(descriptor: int) -> None:
            nonlocal regular_file_fsyncs
            if stat.S_ISREG(os.fstat(descriptor).st_mode):
                regular_file_fsyncs += 1
                if regular_file_fsyncs == 2:
                    raise OSError("markdown fsync failed")

        with mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=fail_markdown_fsync,
        ):
            with self.assertRaises(ArtifactRenderError) as raised:
                self.create()

        output = self.root / ".agent-review" / "reviews"
        self.assertEqual(raised.exception.json_path, output / "review.json")
        self.assertTrue((output / "review.json").exists())
        self.assertFalse((output / "review.md").exists())

        state = self.store.load(output / "review.json")
        self.assertEqual(state.generation, 1)
        self.assertTrue((output / "review.md").exists())

    def test_create_markdown_encode_failure_keeps_json_for_repair(self) -> None:
        with mock.patch(
            "agent_review.artifact.render_markdown", return_value="\ud800"
        ):
            with self.assertRaises(ArtifactRenderError) as raised:
                self.create(basename="encode-failure")

        self.assertTrue(raised.exception.json_path.exists())
        self.assertFalse(raised.exception.json_path.with_suffix(".md").exists())

        state = self.store.load(raised.exception.json_path)
        self.assertEqual(state.run.run_id, "run-001")

    def test_create_markdown_write_failure_keeps_json_for_repair(self) -> None:
        original = self.store._write_exclusive
        calls = 0

        def fail_markdown(directory: int, name: str, data: bytes) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("markdown write failed")
            original(directory, name, data)

        with mock.patch.object(self.store, "_write_exclusive", fail_markdown):
            with self.assertRaises(ArtifactRenderError) as raised:
                self.create(basename="write-failure")

        self.assertTrue(raised.exception.json_path.exists())
        self.assertFalse(raised.exception.json_path.with_suffix(".md").exists())
        self.assertEqual(self.store.load(raised.exception.json_path).generation, 1)

    def test_compound_markdown_and_directory_fsync_failures_are_sanitized(self) -> None:
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        for failure_kind in ("render", "encode", "write", "file-fsync"):
            with self.subTest(failure_kind=failure_kind):
                primary_secret = f"private-{failure_kind}-diagnostic"
                durability_secret = f"private-{failure_kind}-directory-diagnostic"
                basename = f"compound-{failure_kind}"
                original_write = self.store._write_exclusive
                write_calls = 0
                regular_file_fsyncs = 0

                def fail_artifact_fsync(descriptor: int) -> None:
                    nonlocal regular_file_fsyncs
                    descriptor_info = os.fstat(descriptor)
                    if stat.S_ISREG(descriptor_info.st_mode):
                        regular_file_fsyncs += 1
                        if (
                            failure_kind == "file-fsync"
                            and regular_file_fsyncs == 2
                        ):
                            raise OSError(errno.ENOSPC, primary_secret)
                        return
                    output_info = output.stat()
                    if (
                        descriptor_info.st_dev,
                        descriptor_info.st_ino,
                    ) == (output_info.st_dev, output_info.st_ino):
                        raise OSError(errno.EIO, durability_secret)

                def fail_markdown_write(
                    directory: int, name: str, data: bytes
                ) -> None:
                    nonlocal write_calls
                    write_calls += 1
                    if write_calls == 2:
                        raise OSError(errno.ENOSPC, primary_secret)
                    original_write(directory, name, data)

                with contextlib.ExitStack() as stack:
                    if failure_kind == "render":
                        stack.enter_context(
                            mock.patch(
                                "agent_review.artifact.render_markdown",
                                side_effect=OSError(errno.EIO, primary_secret),
                            )
                        )
                    elif failure_kind == "encode":
                        stack.enter_context(
                            mock.patch(
                                "agent_review.artifact.render_markdown",
                                return_value="\ud800",
                            )
                        )
                    elif failure_kind == "write":
                        stack.enter_context(
                            mock.patch.object(
                                self.store,
                                "_write_exclusive",
                                fail_markdown_write,
                            )
                        )
                    stack.enter_context(
                        mock.patch(
                            "agent_review.artifact.os.fsync",
                            side_effect=fail_artifact_fsync,
                        )
                    )

                    with self.assertRaises(ArtifactRenderError) as raised:
                        self.create(basename=basename)

                chain = exception_chain_text(raised.exception)
                self.assertNotIn(primary_secret, chain)
                self.assertNotIn(durability_secret, chain)
                self.assertIsInstance(
                    raised.exception.__cause__, ArtifactDurabilityError
                )
                self.assertIsNone(raised.exception.__context__)
                self.assertIsNone(raised.exception.__cause__.__cause__)
                self.assertIsNone(raised.exception.__cause__.__context__)
                json_path = raised.exception.json_path
                self.assertTrue(json_path.exists())
                self.assertFalse(json_path.with_suffix(".md").exists())
                self.assertEqual(self.store.load(json_path).generation, 1)

    def test_create_directory_fsync_eio_fails_explicitly_with_consistent_pair(self) -> None:
        secret = "private-create-fsync-diagnostic"
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        with mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=self.fail_fsync_for_directory(output, secret),
        ):
            with self.assertRaises(ArtifactDurabilityError) as raised:
                self.create(basename="create-dir-fsync-eio")

        self.assertNotIn(secret, exception_chain_text(raised.exception))
        self.assertEqual(
            raised.exception.json_path,
            output / "create-dir-fsync-eio.json",
        )
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)
        json_path = output / "create-dir-fsync-eio.json"
        markdown_path = output / "create-dir-fsync-eio.md"
        self.assertTrue(json_path.exists())
        self.assertTrue(markdown_path.exists())
        self.assertEqual(self.store.load(json_path).generation, 1)

    def test_default_name_directory_fsync_failure_identifies_created_pair_after_collision(
        self,
    ) -> None:
        secret = "private-default-create-fsync-diagnostic"
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        occupied_json = output / "occupied.json"
        occupied_markdown = output / "occupied.md"
        occupied_json.write_text("existing-json", encoding="utf-8")
        occupied_markdown.write_text("existing-markdown", encoding="utf-8")

        with mock.patch.object(
            self.store,
            "_default_basename",
            side_effect=("occupied", "selected"),
        ), mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=self.fail_fsync_for_directory(output, secret),
        ):
            with self.assertRaises(ArtifactDurabilityError) as raised:
                self.store.create(make_run())

        selected_json = output / "selected.json"
        self.assertEqual(raised.exception.json_path, selected_json)
        self.assertNotIn(secret, exception_chain_text(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)
        self.assertTrue(selected_json.exists())
        self.assertTrue(selected_json.with_suffix(".md").exists())
        self.assertEqual(self.store.load(selected_json).generation, 1)
        self.assertEqual(occupied_json.read_text(encoding="utf-8"), "existing-json")
        self.assertEqual(
            occupied_markdown.read_text(encoding="utf-8"),
            "existing-markdown",
        )

    def test_only_unsupported_directory_fsync_errnos_are_tolerated(self) -> None:
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        unsupported = {
            errno.EINVAL,
            *(
                value
                for name in ("ENOTSUP", "EOPNOTSUPP")
                if (value := getattr(errno, name, None)) is not None
            ),
        }
        for index, error_number in enumerate(sorted(unsupported)):
            with self.subTest(errno=error_number):
                with mock.patch(
                    "agent_review.artifact.os.fsync",
                    side_effect=self.fail_fsync_for_directory(
                        output,
                        "unsupported directory fsync",
                        error_number=error_number,
                    ),
                ):
                    paths = self.create(basename=f"unsupported-fsync-{index}")
                self.assertEqual(self.store.load(paths.json_path).generation, 1)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlink unavailable")
    def test_existing_markdown_symlink_collision_preserves_target_and_removes_json(self) -> None:
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        target = self.root / "existing-markdown-target"
        target.write_text("sentinel", encoding="utf-8")
        markdown = output / "review.md"
        markdown.symlink_to(target)

        with self.assertRaises(ArtifactExistsError):
            self.create()

        self.assertTrue(markdown.is_symlink())
        self.assertEqual(target.read_text(encoding="utf-8"), "sentinel")
        self.assertFalse((output / "review.json").exists())

    def test_existing_markdown_special_collision_is_not_replaced(self) -> None:
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        markdown = output / "review.md"
        markdown.mkdir()

        with self.assertRaises(ArtifactExistsError):
            self.create()

        self.assertTrue(markdown.is_dir())
        self.assertFalse((output / "review.json").exists())

    @unittest.skipUnless(hasattr(os, "symlink"), "symlink unavailable")
    def test_output_directory_symlink_is_rejected(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / ".agent-review").symlink_to(outside, target_is_directory=True)

        with self.assertRaises(ArtifactSafetyError):
            self.create()

        self.assertEqual(list(outside.iterdir()), [])

    @unittest.skipUnless(hasattr(os, "symlink"), "symlink unavailable")
    def test_existing_json_symlink_is_rejected_without_touching_target(self) -> None:
        output = self.root / ".agent-review" / "reviews"
        output.mkdir(parents=True)
        target = self.root / "target"
        target.write_text("sentinel", encoding="utf-8")
        (output / "review.json").symlink_to(target)

        with self.assertRaises(ArtifactExistsError):
            self.create()

        self.assertEqual(target.read_text(encoding="utf-8"), "sentinel")

    def test_record_commits_generation_and_preserves_finding_order(self) -> None:
        paths = self.create()

        state = self.store.record(
            paths,
            "AR-002",
            verdict=Verdict.INVALID,
            evidence="checked source",
            reasoning="not reachable",
            action="NO_CHANGE",
            expected_generation=1,
        )

        self.assertEqual(state.generation, 2)
        self.assertEqual(
            [record.finding.id for record in state.run.findings],
            ["AR-001", "AR-002"],
        )
        self.assertEqual(self.store.load(paths.json_path).generation, 2)
        self.assertIn("State generation: 2", paths.markdown_path.read_text())

    def test_rejected_record_does_not_partially_update_memory_or_disk(self) -> None:
        paths = self.create()
        before = paths.json_path.read_bytes()

        with self.assertRaises(InvalidActionError):
            self.store.record(
                paths,
                "AR-001",
                verdict=Verdict.INVALID,
                evidence="evidence",
                reasoning="reasoning",
                action="FIXED",
                expected_generation=1,
            )

        self.assertEqual(paths.json_path.read_bytes(), before)
        self.assertIsNone(
            self.store.load(paths.json_path).run.findings[0].verification.verdict
        )

    def test_stale_expected_generation_prevents_lost_update(self) -> None:
        paths = self.create()
        self.store.record(
            paths,
            "AR-001",
            verdict=Verdict.VALID,
            evidence="evidence",
            reasoning="reasoning",
            action="FIXED",
            expected_generation=1,
        )

        with self.assertRaises(ArtifactConflictError):
            self.store.record(
                paths,
                "AR-002",
                verdict=Verdict.INVALID,
                evidence="evidence",
                reasoning="reasoning",
                action="NO_CHANGE",
                expected_generation=1,
            )

        state = self.store.load(paths.json_path)
        self.assertEqual(state.generation, 2)
        self.assertEqual(state.run.findings[0].verification.verdict, Verdict.VALID)
        self.assertIsNone(state.run.findings[1].verification.verdict)

    def test_json_replace_failure_leaves_previous_json_and_markdown(self) -> None:
        paths = self.create()
        old_json = paths.json_path.read_bytes()
        old_markdown = paths.markdown_path.read_bytes()

        with mock.patch("agent_review.artifact.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                self.store.record(
                    paths,
                    "AR-001",
                    verdict=Verdict.VALID,
                    evidence="evidence",
                    reasoning="reasoning",
                    action="FIXED",
                    expected_generation=1,
                )

        self.assertEqual(paths.json_path.read_bytes(), old_json)
        self.assertEqual(paths.markdown_path.read_bytes(), old_markdown)

    def test_json_directory_fsync_eio_reports_possible_new_generation_and_repairs(self) -> None:
        paths = self.create()
        old_markdown = paths.markdown_path.read_bytes()
        secret = "private-json-dir-fsync-diagnostic"
        output = self.root / ".agent-review" / "reviews"

        with mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=self.fail_fsync_for_directory(output, secret),
        ):
            with self.assertRaises(ArtifactDurabilityError) as raised:
                self.store.record(
                    paths,
                    "AR-001",
                    verdict=Verdict.VALID,
                    evidence="checked source",
                    reasoning="confirmed defect",
                    action="FIXED",
                    expected_generation=1,
                )

        self.assertNotIn(secret, exception_chain_text(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsNone(raised.exception.__context__)
        self.assertEqual(json.loads(paths.json_path.read_text())["generation"], 2)
        self.assertEqual(paths.markdown_path.read_bytes(), old_markdown)
        repaired = self.store.load(paths.json_path)
        self.assertEqual(repaired.generation, 2)
        self.assertEqual(
            repaired.run.findings[0].verification.verdict,
            Verdict.VALID,
        )

    def test_markdown_directory_fsync_eio_never_reports_update_success(self) -> None:
        paths = self.create()
        secret = "private-markdown-dir-fsync-diagnostic"
        output = self.root / ".agent-review" / "reviews"

        with mock.patch(
            "agent_review.artifact.os.fsync",
            side_effect=self.fail_fsync_for_directory(
                output,
                secret,
                failure_at=2,
            ),
        ):
            with self.assertRaises(ArtifactRenderError) as raised:
                self.store.record(
                    paths,
                    "AR-001",
                    verdict=Verdict.VALID,
                    evidence="checked source",
                    reasoning="confirmed defect",
                    action="FIXED",
                    expected_generation=1,
                )

        self.assertNotIn(secret, exception_chain_text(raised.exception))
        self.assertIsInstance(raised.exception.__cause__, ArtifactDurabilityError)
        self.assertEqual(json.loads(paths.json_path.read_text())["generation"], 2)
        self.assertIn("State generation: 2", paths.markdown_path.read_text())
        self.assertEqual(self.store.load(paths.json_path).generation, 2)

    def test_render_failure_after_json_commit_is_explicit_and_load_repairs(self) -> None:
        paths = self.create()
        old_markdown = paths.markdown_path.read_bytes()

        with mock.patch.object(
            self.store, "_commit_markdown", side_effect=ValueError("boom")
        ):
            with self.assertRaises(ArtifactRenderError) as raised:
                self.store.record(
                    paths,
                    "AR-001",
                    verdict=Verdict.VALID,
                    evidence="evidence",
                    reasoning="reasoning",
                    action="FIXED",
                    expected_generation=1,
                )

        self.assertEqual(raised.exception.json_path, paths.json_path)
        self.assertNotIn("evidence", str(raised.exception))
        self.assertEqual(json.loads(paths.json_path.read_text())["generation"], 2)
        self.assertEqual(paths.markdown_path.read_bytes(), old_markdown)

        repaired = self.store.load(paths.json_path)
        self.assertEqual(repaired.generation, 2)
        self.assertIn("State generation: 2", paths.markdown_path.read_text())

    def test_load_repairs_missing_and_wrong_generation_markdown(self) -> None:
        for replacement in (None, "State generation: 999\n"):
            with self.subTest(replacement=replacement):
                paths = self.create(basename=f"repair-{replacement is None}")
                if replacement is None:
                    paths.markdown_path.unlink()
                else:
                    paths.markdown_path.write_text(replacement, encoding="utf-8")

                state = self.store.load(paths.json_path)

                self.assertEqual(state.generation, 1)
                markdown = paths.markdown_path.read_text(encoding="utf-8")
                self.assertIn("State generation: 1", markdown)
                self.assertIn("Run ID: run-001", markdown)

    def test_load_repairs_body_corruption_even_when_metadata_matches(self) -> None:
        paths = self.create()
        original = paths.markdown_path.read_text(encoding="utf-8")
        paths.markdown_path.write_text(
            original.replace("Reviewer assessment:", "Corrupted assessment:"),
            encoding="utf-8",
        )

        self.store.load(paths.json_path)

        self.assertEqual(paths.markdown_path.read_text(encoding="utf-8"), original)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlink unavailable")
    def test_post_json_commit_markdown_symlink_is_wrapped_and_repairable(self) -> None:
        paths = self.create()
        state = self.store.load(paths.json_path)
        record_verification(
            state.run,
            "AR-001",
            verdict=Verdict.VALID,
            evidence="checked source",
            reasoning="confirmed defect",
            action="FIXED",
        )
        target = self.root / "outside-markdown"
        target.write_text("sentinel", encoding="utf-8")
        paths.markdown_path.unlink()
        paths.markdown_path.symlink_to(target)

        with self.assertRaises(ArtifactRenderError) as raised:
            self.store.save(paths, state, expected_generation=1)

        self.assertEqual(raised.exception.json_path, paths.json_path)
        self.assertIsInstance(raised.exception.__cause__, ArtifactSafetyError)
        self.assertEqual(json.loads(paths.json_path.read_text())["generation"], 2)
        self.assertEqual(target.read_text(encoding="utf-8"), "sentinel")
        with self.assertRaises(ArtifactRenderError):
            self.store.load(paths.json_path)

        paths.markdown_path.unlink()
        repaired = self.store.load(paths.json_path)
        self.assertEqual(repaired.generation, 2)
        self.assertIn("State generation: 2", paths.markdown_path.read_text())

    def test_load_does_not_return_state_if_markdown_repair_fails(self) -> None:
        paths = self.create()
        paths.markdown_path.write_text("stale", encoding="utf-8")

        with mock.patch.object(
            self.store, "_commit_markdown", side_effect=OSError("disk full")
        ):
            with self.assertRaises(ArtifactRenderError):
                self.store.load(paths.json_path)

        self.assertEqual(paths.markdown_path.read_text(), "stale")

    def test_finalize_pass_commits_complete(self) -> None:
        paths = self.create()
        generation = 1
        for record in make_run().findings:
            state = self.store.record(
                paths,
                record.finding.id,
                verdict=Verdict.VALID,
                evidence="evidence",
                reasoning="reasoning",
                action="FIXED",
                expected_generation=generation,
            )
            generation = state.generation

        state = self.store.finalize(
            paths,
            commands=["python3 -m unittest"],
            result="PASS",
            expected_generation=generation,
        )

        self.assertEqual(state.status, "COMPLETE")
        self.assertEqual(state.generation, 4)
        self.assertEqual(state.run.validation_result, "PASS")
        self.assertIn("Results: PASS", paths.markdown_path.read_text())

    def test_finalize_fail_commits_truth_then_raises(self) -> None:
        run = make_run(pending=1)
        paths = self.store.create(run, basename="fail")
        verified = self.store.record(
            paths,
            "AR-001",
            verdict=Verdict.VALID,
            evidence="evidence",
            reasoning="reasoning",
            action="FIXED",
            expected_generation=1,
        )

        with self.assertRaises(ValidationFailedError):
            self.store.finalize(
                paths,
                commands=["python3 -m unittest"],
                result="FAIL",
                expected_generation=verified.generation,
            )

        state = self.store.load(paths.json_path)
        self.assertEqual(state.status, "OPEN")
        self.assertEqual(state.generation, 3)
        self.assertEqual(state.run.validation_result, "FAIL")


class StrictLoadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = ArtifactStore(self.root)
        self.paths = self.store.create(make_run(pending=1), basename="strict")

    def payload(self) -> dict[str, object]:
        return json.loads(self.paths.json_path.read_text(encoding="utf-8"))

    def write(self, payload: object) -> None:
        self.paths.json_path.write_text(json.dumps(payload), encoding="utf-8")

    def test_unknown_schema_type_and_enum_are_rejected(self) -> None:
        cases = (
            ("schema_version", 99),
            ("artifact_type", "other"),
        )
        for field, value in cases:
            with self.subTest(field=field):
                payload = self.payload()
                payload[field] = value
                self.write(payload)
                with self.assertRaises(ArtifactFormatError):
                    self.store.load(self.paths.json_path)
                self.paths = self.store.create(
                    make_run(pending=1), basename=f"strict-{field}"
                )

        payload = self.payload()
        payload["run"]["mode"] = "unknown"  # type: ignore[index]
        self.write(payload)
        with self.assertRaises(ArtifactFormatError):
            self.store.load(self.paths.json_path)

    def test_finding_10_coverage_shape_paths_and_reasons_are_strict(self) -> None:
        mutations = (
            lambda coverage: coverage.update({"extra": True}),
            lambda coverage: coverage["dropped"][0].update({"reason": "other"}),
            lambda coverage: coverage.update({"reviewed_paths": ["../outside"]}),
            lambda coverage: coverage.update({"requested_paths": ["src/ar-001.py"]}),
        )
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                paths = self.store.create(
                    make_run(pending=1), basename=f"bad-coverage-{index}"
                )
                payload = json.loads(paths.json_path.read_text(encoding="utf-8"))
                mutate(payload["run"]["coverage"])
                paths.json_path.write_text(json.dumps(payload), encoding="utf-8")

                with self.assertRaises(ArtifactFormatError):
                    self.store.load(paths.json_path)

    def test_duplicate_json_key_is_rejected(self) -> None:
        self.paths.json_path.write_text(
            '{"artifact_type":"agent-review","artifact_type":"agent-review"}',
            encoding="utf-8",
        )

        with self.assertRaises(ArtifactFormatError):
            self.store.load(self.paths.json_path)

    def test_nonstandard_json_constant_is_rejected(self) -> None:
        data = self.paths.json_path.read_text(encoding="utf-8")
        self.paths.json_path.write_text(
            data.replace('"generation": 1', '"generation": NaN'),
            encoding="utf-8",
        )

        with self.assertRaises(ArtifactFormatError):
            self.store.load(self.paths.json_path)

    def test_corrupt_shape_and_duplicate_finding_id_are_rejected(self) -> None:
        payload = self.payload()
        payload["unexpected"] = True
        self.write(payload)
        with self.assertRaises(ArtifactFormatError):
            self.store.load(self.paths.json_path)

        self.paths = self.store.create(make_run(), basename="duplicates")
        payload = self.payload()
        payload["run"]["findings"][1]["finding"]["id"] = "AR-001"  # type: ignore[index]
        self.write(payload)
        with self.assertRaises(ArtifactFormatError):
            self.store.load(self.paths.json_path)

    def test_load_rejects_noncanonical_finding_id_without_disclosure(self) -> None:
        invalid_id = "AR-123\nprivate-review-content"
        payload = self.payload()
        payload["run"]["findings"][0]["finding"]["id"] = invalid_id  # type: ignore[index]
        self.write(payload)

        with self.assertRaises(ArtifactFormatError) as raised:
            self.store.load(self.paths.json_path)

        self.assertNotIn(invalid_id, exception_chain_text(raised.exception))

    def test_absolute_and_parent_finding_paths_are_rejected(self) -> None:
        for bad_path in ("/etc/passwd", "../secret", "src/../../secret"):
            with self.subTest(path=bad_path):
                paths = self.store.create(
                    make_run(pending=1),
                    basename=f"bad-{abs(hash(bad_path))}",
                )
                payload = json.loads(paths.json_path.read_text())
                payload["run"]["findings"][0]["finding"]["path"] = bad_path
                paths.json_path.write_text(json.dumps(payload))
                with self.assertRaises(ArtifactFormatError):
                    self.store.load(paths.json_path)

    def test_markdown_wrong_run_id_is_repaired(self) -> None:
        data = self.paths.markdown_path.read_text(encoding="utf-8")
        self.paths.markdown_path.write_text(
            data.replace("Run ID: run-001", "Run ID: other-run"),
            encoding="utf-8",
        )

        self.store.load(self.paths.json_path)

        self.assertIn("Run ID: run-001", self.paths.markdown_path.read_text())
        self.assertNotIn("Run ID: other-run", self.paths.markdown_path.read_text())

    def test_validation_result_rejects_pending_findings(self) -> None:
        payload = self.payload()
        payload["run"]["validation_commands"] = ["python3 -m unittest"]  # type: ignore[index]
        payload["run"]["validation_result"] = "FAIL"  # type: ignore[index]
        self.write(payload)

        with self.assertRaises(ArtifactFormatError):
            self.store.load(self.paths.json_path)


if __name__ == "__main__":
    unittest.main()
