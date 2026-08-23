import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
AGENT_REVIEW = PROJECT_ROOT / "scripts" / "agent-review"
GIT = shutil.which("git")
SUPPORTED = os.name == "posix" and GIT is not None

FINDING = {
    "id": "AR-001",
    "severity": "HIGH",
    "title": "Incorrect return value",
    "path": "src/calculate.py",
    "location": "line 2",
    "category": "correctness",
    "evidence": "The function returns 0 instead of the specified value.",
    "explanation": "Callers would receive an incorrect result.",
    "suggested_direction": "Return the value required by the specification.",
}


def run_git(repo: Path, *args: str) -> bytes:
    assert GIT is not None
    return subprocess.run(
        [GIT, "-C", repo, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    ).stdout


def write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def initialize_repository(parent: Path) -> Path:
    repo = parent / "repo"
    repo.mkdir()
    run_git(repo, "init", "-q")
    run_git(repo, "config", "--local", "user.name", "AgentReview E2E")
    run_git(
        repo,
        "config",
        "--local",
        "user.email",
        "agent-review-e2e@example.invalid",
    )

    write(repo / ".gitignore", "artifacts/\n")
    write(repo / "src" / "calculate.py", "def calculate():\n    return 42\n")
    write(
        repo / "tests" / "test_calculate.py",
        "from src.calculate import calculate\n\nassert calculate() == 42\n",
    )
    write(repo / "SPEC.md", "The calculate function returns 42.\n")
    write(repo / "PLAN.md", "Implement calculate and its regression test.\n")
    write(
        repo / "docs" / "architecture.md",
        "The calculation module is pure and has no I/O boundary.\n",
    )
    write(
        repo / "docs" / "security.md",
        "No untrusted input enters the calculation module.\n",
    )
    write(repo / "credentials.json", "TRACKED_SECRET_MARKER\n")
    run_git(repo, "add", ".gitignore", "src", "tests", "SPEC.md", "PLAN.md", "docs")
    run_git(repo, "add", "-f", "credentials.json")
    run_git(repo, "commit", "-q", "-m", "initial fixture")

    write(repo / "src" / "calculate.py", "def calculate():\n    return 43\n")
    run_git(repo, "add", "src/calculate.py")
    write(
        repo / "src" / "calculate.py",
        "def calculate():\n    return 42\n\n# local unstaged note\n",
    )
    write(repo / "staged.txt", "staged bytes\n")
    run_git(repo, "add", "staged.txt")
    write(repo / "notes.bin", b"untracked\x00bytes\xff")
    return repo


def install_fake_bin(parent: Path, *, with_claude: bool = True) -> Path:
    assert GIT is not None
    bin_dir = parent / "fake-bin"
    bin_dir.mkdir()
    (bin_dir / "git").symlink_to(GIT)
    if not with_claude:
        return bin_dir

    required_flags = (
        "--print --safe-mode --disable-slash-commands --setting-sources --settings "
        "--strict-mcp-config --mcp-config --json-schema --tools "
        "--disallowedTools --permission-mode --append-system-prompt "
        "--output-format --no-chrome "
        "--no-session-persistence"
    )
    envelope = json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "structured_output": {"findings": [FINDING]},
        },
        separators=(",", ":"),
    )
    zero_envelope = json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "structured_output": {"findings": []},
        },
        separators=(",", ":"),
    )
    fake = bin_dir / "claude"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json\n"
        "import os\n"
        "from pathlib import Path\n"
        "import sys\n"
        "import time\n"
        "\n"
        "args = sys.argv[1:]\n"
        "control = json.loads(\n"
        "    (Path(os.environ['TMPDIR']) / 'agent-review-fake-control.json')\n"
        "    .read_text(encoding='utf-8')\n"
        ")\n"
        "behavior = control['behavior']\n"
        "if args == ['--version']:\n"
        "    print('2.4.1-fake')\n"
        "elif args == ['--help']:\n"
        f"    print({required_flags!r})\n"
        "elif args == ['auth', 'status', '--json']:\n"
        "    if behavior == 'auth-failure':\n"
        "        print('PRIVATE_AUTH_DETAIL', file=sys.stderr)\n"
        "        raise SystemExit(17)\n"
        "    print('{\"loggedIn\":true,\"account\":\"private@example.invalid\"}')\n"
        "else:\n"
        "    prompt = sys.stdin.read()\n"
        "    root = Path.cwd()\n"
        "    files = {}\n"
        "    entries = []\n"
        "    for path in sorted(root.rglob('*')):\n"
        "        relative = path.relative_to(root).as_posix()\n"
        "        entries.append(relative)\n"
        "        if path.is_file():\n"
        "            files[relative] = path.read_bytes().decode('utf-8', 'replace')\n"
        "    capture = {\n"
        "        'argv': args,\n"
        "        'cwd': str(root),\n"
        "        'entries': entries,\n"
        "        'files': files,\n"
        "        'prompt': prompt,\n"
        "    }\n"
        "    Path(control['capture']).write_text(\n"
        "        json.dumps(capture, sort_keys=True), encoding='utf-8'\n"
        "    )\n"
        "    if behavior == 'timeout':\n"
        "        time.sleep(60)\n"
        "    elif behavior == 'malformed':\n"
        "        print('not-json')\n"
        "    elif behavior == 'zero':\n"
        f"        print({zero_envelope!r})\n"
        "    else:\n"
        f"        print({envelope!r})\n",
        encoding="utf-8",
    )
    fake.chmod(0o700)
    return bin_dir


def repository_state(repo: Path, paths: tuple[str, ...] = ()) -> dict[str, object]:
    return {
        "status": run_git(repo, "status", "--porcelain=v2", "-z"),
        "staged_diff": run_git(repo, "diff", "--binary", "--cached"),
        "unstaged_diff": run_git(repo, "diff", "--binary"),
        "index_calculate": run_git(repo, "show", ":src/calculate.py"),
        "files": {relative: (repo / relative).read_bytes() for relative in paths},
    }


def cli_environment(bin_dir: Path, capture: Path, behavior: str = "finding") -> dict[str, str]:
    (capture.parent / "agent-review-fake-control.json").write_text(
        json.dumps({"behavior": behavior, "capture": str(capture)}),
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment.update(
        {
            "PATH": str(bin_dir),
            "TMPDIR": str(capture.parent),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return environment


def invoke(
    bin_dir: Path,
    capture: Path,
    *args: str,
    behavior: str = "finding",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, AGENT_REVIEW, *args],
        cwd=PROJECT_ROOT,
        env=cli_environment(bin_dir, capture, behavior),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
        timeout=15,
    )


def review(
    repo: Path,
    bin_dir: Path,
    capture: Path,
    mode: str = "quick",
    *extra: str,
    behavior: str = "finding",
    timeout: str = "2",
) -> subprocess.CompletedProcess[str]:
    return invoke(
        bin_dir,
        capture,
        mode,
        "--repo",
        str(repo),
        "--output-dir",
        "artifacts",
        "--timeout",
        timeout,
        *extra,
        behavior=behavior,
    )


def success_paths(result: subprocess.CompletedProcess[str]) -> tuple[Path, Path]:
    payload = json.loads(result.stdout)
    return Path(payload["json_path"]), Path(payload["markdown_path"])


def review_brief(prompt: str) -> str:
    opening = "<untrusted-review-brief-json>\n"
    closing = "\n</untrusted-review-brief-json>"
    encoded = prompt.split(opening, 1)[1].split(closing, 1)[0]
    return json.loads(encoded)["markdown"]


@unittest.skipUnless(SUPPORTED, "POSIX and Git are required for safe end-to-end tests")
class AgentReviewEndToEndTests(unittest.TestCase):
    preserved_paths = (
        "src/calculate.py",
        "staged.txt",
        "notes.bin",
        "credentials.json",
    )

    def test_quick_dirty_finding_is_verified_finalized_and_preserves_every_tree_layer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            bin_dir = install_fake_bin(parent)
            capture_path = parent / "quick-capture.json"
            before = repository_state(repo, self.preserved_paths)

            result = review(
                repo,
                bin_dir,
                capture_path,
                "quick",
                "--path",
                "src",
                "--tests-run",
                "python -m unittest tests.test_calculate",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(repository_state(repo, self.preserved_paths), before)
            json_path, markdown_path = success_paths(result)
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            finding = payload["run"]["findings"][0]
            self.assertEqual(payload["status"], "OPEN")
            self.assertEqual(payload["run"]["mode"], "quick")
            self.assertEqual(payload["run"]["review_range"], "working-tree:HEAD")
            self.assertEqual(finding["finding"], FINDING)
            self.assertIsNone(finding["verification"]["verdict"])
            markdown = markdown_path.read_text(encoding="utf-8")
            self.assertIn("Severity: HIGH", markdown)
            self.assertIn("Location: line 2", markdown)
            self.assertIn(FINDING["evidence"], markdown)
            self.assertIn(FINDING["explanation"], markdown)

            capture = json.loads(capture_path.read_text(encoding="utf-8"))
            self.assertNotEqual(Path(capture["cwd"]), repo)
            self.assertIn("Review mode: quick", capture["prompt"])
            self.assertIn("Avoid broad repository exploration", capture["prompt"])
            brief = review_brief(capture["prompt"])
            self.assertIn('"src/calculate.py"', brief)
            self.assertNotIn('"staged.txt"', brief)
            self.assertNotIn('"notes.bin"', brief)
            self.assertIn("=== AgentReview staged changes", capture["files"]["review.diff"])
            self.assertIn("=== AgentReview unstaged changes", capture["files"]["review.diff"])
            self.assertEqual(capture["argv"][0], "-p")
            self.assertIn("--safe-mode", capture["argv"])
            self.assertEqual(
                capture["argv"][capture["argv"].index("--tools") + 1],
                "Read,Glob,Grep",
            )

            verification = invoke(
                bin_dir,
                capture_path,
                "verify",
                str(json_path),
                "AR-001",
                "--verdict",
                "INVALID",
                "--evidence",
                "Inspected src/calculate.py and SPEC.md; the function returns 42.",
                "--reasoning",
                "The reported return value is absent from the reviewed source.",
                "--action",
                "NO_CHANGE",
            )
            self.assertEqual(verification.returncode, 0, verification.stderr)
            finalized = invoke(
                bin_dir,
                capture_path,
                "finalize",
                str(json_path),
                "--validation-command",
                "python -m unittest tests.test_calculate",
                "--validation-result",
                "PASS",
            )
            self.assertEqual(finalized.returncode, 0, finalized.stderr)
            completed = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(completed["status"], "COMPLETE")
            self.assertEqual(
                completed["run"]["findings"][0]["verification"]["verdict"],
                "INVALID",
            )
            self.assertEqual(completed["run"]["validation_result"], "PASS")
            self.assertEqual(repository_state(repo, self.preserved_paths), before)

    def test_milestone_receives_spec_plan_implementation_and_test_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            bin_dir = install_fake_bin(parent)
            capture_path = parent / "milestone-capture.json"

            result = review(
                repo,
                bin_dir,
                capture_path,
                "milestone",
                "--path",
                "src",
                "--path",
                "tests",
                "--spec",
                "SPEC.md",
                "--plan",
                "PLAN.md",
                "--acceptance",
                "calculate returns 42",
                "--tests-run",
                "python -m unittest tests.test_calculate",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            capture = json.loads(capture_path.read_text(encoding="utf-8"))
            self.assertIn("Review mode: milestone", capture["prompt"])
            self.assertIn("specifications, implementation plans", capture["prompt"])
            for path in ("SPEC.md", "PLAN.md", "src/calculate.py", "tests/test_calculate.py"):
                self.assertIn(path, capture["entries"])
            self.assertIn("calculate returns 42", capture["prompt"])
            self.assertIn("python -m unittest tests.test_calculate", capture["prompt"])
            json_path, _ = success_paths(result)
            run = json.loads(json_path.read_text(encoding="utf-8"))["run"]
            self.assertEqual(run["mode"], "milestone")
            self.assertEqual(set(run["context"]), {"SPEC.md", "PLAN.md"})

    def test_deep_receives_broader_architecture_and_security_context(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            bin_dir = install_fake_bin(parent)
            capture_path = parent / "deep-capture.json"

            result = review(
                repo,
                bin_dir,
                capture_path,
                "deep",
                "--spec",
                "SPEC.md",
                "--plan",
                "PLAN.md",
                "--context",
                "docs/architecture.md",
                "--context",
                "docs/security.md",
                "--concern",
                "Confirm the security boundary remains pure.",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            capture = json.loads(capture_path.read_text(encoding="utf-8"))
            self.assertIn("Review mode: deep", capture["prompt"])
            self.assertIn("Broader relevant exploration is permitted", capture["prompt"])
            self.assertIn("security-sensitive paths", capture["prompt"])
            for path in (
                "SPEC.md",
                "PLAN.md",
                "docs/architecture.md",
                "docs/security.md",
            ):
                self.assertIn(path, capture["entries"])
                self.assertIn(path, capture["prompt"])
            json_path, _ = success_paths(result)
            run = json.loads(json_path.read_text(encoding="utf-8"))["run"]
            self.assertEqual(run["mode"], "deep")
            self.assertEqual(
                set(run["context"]),
                {"SPEC.md", "PLAN.md", "docs/architecture.md", "docs/security.md"},
            )

    def test_zero_findings_can_be_validated_and_completed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            bin_dir = install_fake_bin(parent)
            capture_path = parent / "zero-capture.json"

            result = review(
                repo,
                bin_dir,
                capture_path,
                behavior="zero",
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            json_path, _ = success_paths(result)
            opened = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(opened["run"]["findings"], [])
            finalized = invoke(
                bin_dir,
                capture_path,
                "finalize",
                str(json_path),
                "--validation-command",
                "python -m unittest",
                "--validation-result",
                "PASS",
            )
            self.assertEqual(finalized.returncode, 0, finalized.stderr)
            completed = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(completed["status"], "COMPLETE")
            self.assertEqual(completed["run"]["validation_result"], "PASS")

    def _assert_provider_failure_is_safe(
        self,
        *,
        behavior: str,
        expected_exit: int,
        expected_error: str,
        with_claude: bool = True,
        timeout: str = "2",
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            bin_dir = install_fake_bin(parent, with_claude=with_claude)
            capture_path = parent / "failure-capture.json"
            before = repository_state(repo, self.preserved_paths)

            result = review(
                repo,
                bin_dir,
                capture_path,
                behavior=behavior,
                timeout=timeout,
            )

            self.assertEqual(result.returncode, expected_exit, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(result.stderr, f"agent-review: {expected_error}\n")
            self.assertFalse((repo / "artifacts").exists())
            self.assertEqual(repository_state(repo, self.preserved_paths), before)
            self.assertNotIn("PRIVATE_AUTH_DETAIL", result.stderr)

    def test_missing_claude_fails_safely_without_artifact_or_tree_change(self) -> None:
        self._assert_provider_failure_is_safe(
            behavior="finding",
            expected_exit=4,
            expected_error="Claude Code executable was not found",
            with_claude=False,
        )

    def test_claude_auth_failure_is_sanitized_and_preserves_the_tree(self) -> None:
        self._assert_provider_failure_is_safe(
            behavior="auth-failure",
            expected_exit=4,
            expected_error=(
                "Claude Code authentication failed; exit_code=17, "
                "stdout_bytes=0, stderr_bytes=20"
            ),
        )

    def test_claude_timeout_is_nonzero_and_preserves_the_tree(self) -> None:
        self._assert_provider_failure_is_safe(
            behavior="timeout",
            expected_exit=4,
            expected_error="reviewer invocation failed",
            timeout="0.05",
        )

    def test_malformed_claude_output_is_nonzero_and_preserves_the_tree(self) -> None:
        self._assert_provider_failure_is_safe(
            behavior="malformed",
            expected_exit=5,
            expected_error="reviewer output was invalid",
        )

    def test_tracked_and_untracked_secret_paths_and_contents_are_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            write(repo / "local.key", "UNTRACKED_SECRET_MARKER\n")
            bin_dir = install_fake_bin(parent)
            capture_path = parent / "secret-capture.json"
            before = repository_state(
                repo,
                self.preserved_paths + ("local.key",),
            )

            result = review(repo, bin_dir, capture_path)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                repository_state(repo, self.preserved_paths + ("local.key",)),
                before,
            )
            capture_text = capture_path.read_text(encoding="utf-8")
            capture = json.loads(capture_text)
            self.assertNotIn("credentials.json", capture["entries"])
            self.assertNotIn("local.key", capture["entries"])
            self.assertNotIn("credentials.json", capture["prompt"])
            self.assertNotIn("local.key", capture["prompt"])
            self.assertNotIn("TRACKED_SECRET_MARKER", capture_text)
            self.assertNotIn("UNTRACKED_SECRET_MARKER", capture_text)
            self.assertIn("Dropped paths by reason", capture["prompt"])
            self.assertIn("sensitive: 1", capture["prompt"])

    def test_invalid_finding_rejects_non_no_change_without_mutating_artifact_or_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            bin_dir = install_fake_bin(parent)
            capture_path = parent / "invalid-action-capture.json"
            result = review(repo, bin_dir, capture_path)
            self.assertEqual(result.returncode, 0, result.stderr)
            json_path, markdown_path = success_paths(result)
            json_before = json_path.read_bytes()
            markdown_before = markdown_path.read_bytes()
            source_before = repository_state(repo, self.preserved_paths)

            rejected = invoke(
                bin_dir,
                capture_path,
                "verify",
                str(json_path),
                "AR-001",
                "--verdict",
                "INVALID",
                "--evidence",
                "Inspected the referenced source.",
                "--reasoning",
                "The reviewer claim is not present.",
                "--action",
                "EDIT_SOURCE",
            )

            self.assertEqual(rejected.returncode, 7)
            self.assertEqual(rejected.stdout, "")
            self.assertEqual(
                rejected.stderr,
                "agent-review: artifact gate failed; reason=InvalidActionError\n",
            )
            self.assertEqual(json_path.read_bytes(), json_before)
            self.assertEqual(markdown_path.read_bytes(), markdown_before)
            self.assertEqual(repository_state(repo, self.preserved_paths), source_before)

    def test_finalize_rejects_an_unverified_finding_without_mutating_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            bin_dir = install_fake_bin(parent)
            capture_path = parent / "pending-capture.json"
            result = review(repo, bin_dir, capture_path)
            self.assertEqual(result.returncode, 0, result.stderr)
            json_path, markdown_path = success_paths(result)
            json_before = json_path.read_bytes()
            markdown_before = markdown_path.read_bytes()

            rejected = invoke(
                bin_dir,
                capture_path,
                "finalize",
                str(json_path),
                "--validation-command",
                "python -m unittest",
                "--validation-result",
                "PASS",
            )

            self.assertEqual(rejected.returncode, 7)
            self.assertEqual(rejected.stdout, "")
            self.assertEqual(
                rejected.stderr,
                "agent-review: artifact gate failed; "
                "reason=PendingVerificationError\n",
            )
            self.assertEqual(json_path.read_bytes(), json_before)
            self.assertEqual(markdown_path.read_bytes(), markdown_before)

    def test_validation_failure_is_recorded_honestly_and_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            repo = initialize_repository(parent)
            bin_dir = install_fake_bin(parent)
            capture_path = parent / "validation-capture.json"
            result = review(repo, bin_dir, capture_path)
            self.assertEqual(result.returncode, 0, result.stderr)
            json_path, markdown_path = success_paths(result)
            verified = invoke(
                bin_dir,
                capture_path,
                "verify",
                str(json_path),
                "AR-001",
                "--verdict",
                "INVALID",
                "--evidence",
                "Source and specification were inspected.",
                "--reasoning",
                "The alleged incorrect return value is absent.",
                "--action",
                "NO_CHANGE",
            )
            self.assertEqual(verified.returncode, 0, verified.stderr)

            failed = invoke(
                bin_dir,
                capture_path,
                "finalize",
                str(json_path),
                "--validation-command",
                "python -m unittest tests.test_calculate",
                "--validation-result",
                "FAIL",
            )

            self.assertEqual(failed.returncode, 8)
            self.assertEqual(failed.stdout, "")
            self.assertEqual(failed.stderr, "agent-review: validation failed\n")
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["generation"], 3)
            self.assertEqual(payload["status"], "OPEN")
            self.assertEqual(
                payload["run"]["validation_commands"],
                ["python -m unittest tests.test_calculate"],
            )
            self.assertEqual(payload["run"]["validation_result"], "FAIL")
            markdown = markdown_path.read_text(encoding="utf-8")
            self.assertIn("Results: FAIL", markdown)
            self.assertNotIn("Status: COMPLETE", markdown)


if __name__ == "__main__":
    unittest.main()
