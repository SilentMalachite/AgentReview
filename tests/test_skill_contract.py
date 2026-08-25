import re
import sys
import tomllib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from urllib.parse import unquote, urlsplit

import agent_review


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_PATH = REPO_ROOT / "SKILL.md"
VERIFICATION_REFERENCE = REPO_ROOT / "references" / "verification.md"
CLI_PATH = REPO_ROOT / "scripts" / "agent-review"
PACKAGE_INIT_PATH = REPO_ROOT / "agent_review" / "__init__.py"
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"
EXPECTED_PROJECT = {
    "name": "agent-review",
    "version": "0.3.0",
    "description": "Independent local code review by Claude Code or Grok Build for agent-driven development",
    "requires-python": ">=3.11",
    "dependencies": [],
}


class FakeVersionInfo(tuple):
    def __new__(cls, major: int, minor: int, micro: int) -> "FakeVersionInfo":
        return super().__new__(cls, (major, minor, micro))

    @property
    def major(self) -> int:
        return self[0]

    @property
    def minor(self) -> int:
        return self[1]

    @property
    def micro(self) -> int:
        return self[2]


def _parse_frontmatter(document: str) -> tuple[dict[str, str], str]:
    lines = document.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("SKILL.md must begin with YAML frontmatter")

    try:
        closing_index = lines.index("---", 1)
    except ValueError as error:
        raise ValueError("SKILL.md frontmatter must be closed") from error

    values: dict[str, str] = {}
    for line in lines[1:closing_index]:
        if not line.strip():
            continue
        key, separator, raw_value = line.partition(":")
        if not separator or not key.strip() or key != key.strip():
            raise ValueError("frontmatter entries must be simple key-value pairs")
        if key in values:
            raise ValueError(f"duplicate frontmatter key: {key}")

        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value

    return values, "\n".join(lines[closing_index + 1 :])


def _markdown_link_targets(document: str) -> list[str]:
    targets: list[str] = []
    for match in re.finditer(r"\[[^\]]*\]\(([^)]*)\)", document):
        destination = match.group(1).strip()
        if destination.startswith("<"):
            closing = destination.find(">")
            destination = destination[1:closing] if closing >= 0 else destination
        else:
            destination = destination.split(maxsplit=1)[0] if destination else ""
        if destination:
            targets.append(destination)
    return targets


class SkillContractTests(unittest.TestCase):
    def _read_skill(self) -> str:
        self.assertTrue(SKILL_PATH.is_file(), "SKILL.md must exist at repository root")
        return SKILL_PATH.read_text(encoding="utf-8")

    def _local_markdown_paths(self, skill: str) -> list[Path]:
        paths: list[Path] = []
        for target in _markdown_link_targets(skill):
            parsed = urlsplit(target)
            if parsed.scheme.casefold() == "file":
                self.fail(f"file URI is not an allowed Markdown reference: {target}")
            if parsed.scheme or parsed.netloc or not parsed.path:
                continue

            resolved = (SKILL_PATH.parent / unquote(parsed.path)).resolve()
            try:
                resolved.relative_to(REPO_ROOT.resolve())
            except ValueError:
                self.fail(f"local Markdown reference escapes repository: {target}")

            self.assertTrue(
                resolved.is_file(),
                f"local Markdown reference does not exist: {target}",
            )
            paths.append(resolved)
        return paths

    def test_python_project_metadata_is_exact(self) -> None:
        self.assertTrue(
            PYPROJECT_PATH.is_file(), "pyproject.toml must exist at repository root"
        )
        document = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))

        self.assertEqual(document, {"project": EXPECTED_PROJECT})

    def test_legacy_python_dependency_files_do_not_exist(self) -> None:
        for name in ("setup.py", "setup.cfg", "requirements.txt"):
            with self.subTest(name=name):
                self.assertFalse((REPO_ROOT / name).exists())

    def test_declared_and_runtime_python_minimums_match(self) -> None:
        minimum = getattr(agent_review, "MINIMUM_PYTHON", None)
        self.assertEqual(minimum, (3, 11))
        self.assertIn("MINIMUM_PYTHON", agent_review.__all__)
        self.assertTrue(
            PYPROJECT_PATH.is_file(), "pyproject.toml must exist at repository root"
        )
        project = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))["project"]
        match = re.fullmatch(r">=(\d+)\.(\d+)", project["requires-python"])
        self.assertIsNotNone(match)
        assert match is not None
        declared = tuple(int(value) for value in match.groups())

        self.assertEqual(declared, minimum)

    def test_runtime_python_guard_precedes_models_import(self) -> None:
        lines = PACKAGE_INIT_PATH.read_text(encoding="utf-8").splitlines()
        guard = "if sys.version_info < MINIMUM_PYTHON:"
        models_import = "from .models import ReviewMode, Severity, Verdict"
        self.assertIn(guard, lines)
        self.assertIn(models_import, lines)

        self.assertLess(lines.index(guard), lines.index(models_import))

    def test_runtime_python_guard_rejects_older_interpreter(self) -> None:
        source = PACKAGE_INIT_PATH.read_text(encoding="utf-8")
        fake = FakeVersionInfo(3, 10, 14)
        self.assertLess(fake, (3, 11))
        self.assertEqual((fake.major, fake.minor, fake.micro), (3, 10, 14))
        namespace = {
            "__name__": "agent_review.__python_guard_probe__",
            "__package__": "agent_review",
        }

        with mock.patch.object(sys, "version_info", fake):
            with self.assertRaises(RuntimeError) as caught:
                exec(
                    compile(source, str(PACKAGE_INIT_PATH), "exec"),
                    namespace,
                )

        self.assertEqual(
            str(caught.exception),
            "agent-review requires Python 3.11 or later (found 3.10.14)",
        )

    def test_skill_entrypoint_exists(self) -> None:
        self.assertTrue(SKILL_PATH.is_file(), "SKILL.md must exist at repository root")

    @unittest.skipUnless(SKILL_PATH.is_file(), "requires SKILL.md")
    def test_frontmatter_has_exact_identity_fields(self) -> None:
        frontmatter, _body = _parse_frontmatter(self._read_skill())

        self.assertEqual(set(frontmatter), {"name", "description"})
        self.assertEqual(frontmatter["name"], "agent-review")
        description = frontmatter["description"].strip()
        self.assertGreaterEqual(len(description), 40)
        self.assertLessEqual(len(description), 500)
        self.assertNotEqual(description.casefold(), frontmatter["name"].casefold())
        self.assertGreaterEqual(len(set(description.casefold().split())), 6)

    @unittest.skipUnless(SKILL_PATH.is_file(), "requires SKILL.md")
    def test_all_local_markdown_references_are_safe_and_present(self) -> None:
        skill = self._read_skill()
        local_paths = self._local_markdown_paths(skill)

        self.assertIn(VERIFICATION_REFERENCE.resolve(), local_paths)

    def test_file_uri_markdown_references_are_rejected(self) -> None:
        for target in ("file:///etc/passwd", "file://host/etc/passwd"):
            with self.subTest(target=target):
                with self.assertRaises(AssertionError):
                    self._local_markdown_paths(f"[unsafe]({target})")

    def test_external_network_references_are_not_local_paths(self) -> None:
        document = "[http](http://example.com) [https](https://example.com)"

        self.assertEqual(self._local_markdown_paths(document), [])

    def test_agent_review_cli_help_succeeds(self) -> None:
        self.assertTrue(CLI_PATH.is_file(), "scripts/agent-review must exist")

        with tempfile.TemporaryDirectory() as directory:
            completed = subprocess.run(
                [str(CLI_PATH), "--help"],
                cwd=directory,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
            )

        self.assertEqual(
            completed.returncode,
            0,
            f"CLI help failed with stderr: {completed.stderr!r}",
        )

    @unittest.skipUnless(SKILL_PATH.is_file(), "requires SKILL.md")
    def test_skill_documents_have_no_scaffold_or_machine_specific_paths(self) -> None:
        skill = self._read_skill()
        documents = [SKILL_PATH, *self._local_markdown_paths(skill)]
        scaffold_markers = (
            "[TODO:",
            "Replace this placeholder",
            "Replace with actual",
            "This is a placeholder",
            "{skill_name}",
            "{skill_title}",
            "{{",
            "}}",
        )
        development_path = re.compile(
            r"(?:/(?:Users|home)/[^/\s]+/|[A-Za-z]:\\Users\\[^\\\s]+\\)"
        )

        for path in documents:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.relative_to(REPO_ROOT)):
                for marker in scaffold_markers:
                    self.assertNotIn(marker, text)
                self.assertIsNone(development_path.search(text))


if __name__ == "__main__":
    unittest.main()
