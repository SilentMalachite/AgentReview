import json
import os
from pathlib import Path
import shlex
import stat
import subprocess as real_subprocess
import tempfile
import time
import unittest
from unittest import mock

from agent_review.grok_reviewer import (
    GROK_FORBIDDEN_FLAGS,
    GROK_REQUIRED_CAPABILITIES,
    GrokAuthenticationError,
    GrokBuildReviewer,
    GrokCapabilityError,
    GrokExecutableNotFound,
    GrokUnsafeConfigurationError,
    discover_grok_build,
    grok_reviewer_environment,
)
from agent_review.reviewer import (
    ProcessDiagnostic,
    Reviewer,
    ReviewerCapabilityError,
    ReviewerExecutableNotFound,
    UnsupportedReviewerPlatform,
)


def base_inspect(**overrides: object) -> str:
    """A `grok inspect --json` report with every `_MUST_BE_EMPTY` field
    present and empty, plus vendor-bundled skills/agents that are allowed to
    be non-empty. Measured against the real, correctly isolated CLI
    (Grok Build 1.0.5); see the `_MUST_BE_EMPTY` comment in grok_reviewer.py.
    """
    payload: dict[str, object] = {
        "hooks": [],
        "plugins": [],
        "marketplaces": [],
        "mcpServers": [],
        "lspServers": [],
        "projectInstructions": [],
        "permissions": {"sources": []},
        "skills": [{"name": "pdf", "source": "bundled"}],
        "agents": [{"name": "general", "source": "bundled"}],
    }
    payload.update(overrides)
    return json.dumps(payload)


ISOLATED_INSPECT = base_inspect()


def write_fake_grok(
    root: Path,
    *,
    version_stdout: str = "grok 1.0.5 (abcdef) [stable]",
    help_flags: tuple[str, ...] = GROK_REQUIRED_CAPABILITIES,
    inspect_stdout: str = ISOLATED_INSPECT,
    models_stdout: str = "You are logged in with grok.com.\n  * grok-4.6",
    version_exit: int = 0,
    help_exit: int = 0,
    inspect_exit: int = 0,
    models_exit: int = 0,
) -> Path:
    script = root / "grok"
    source = f"""#!/usr/bin/env python3
import sys
argv = sys.argv[1:]
if argv == ["--version"]:
    print({version_stdout!r})
    raise SystemExit({version_exit})
if argv == ["--help"]:
    print({repr(" ".join(help_flags))})
    raise SystemExit({help_exit})
if argv == ["inspect", "--json"]:
    print({inspect_stdout!r})
    raise SystemExit({inspect_exit})
if argv == ["models"]:
    sys.stdout.write({models_stdout!r})
    raise SystemExit({models_exit})
raise SystemExit(99)
"""
    script.write_text(source)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


class ProtocolTests(unittest.TestCase):
    def test_reviewer_protocol_is_satisfied(self) -> None:
        reviewer = GrokBuildReviewer(Path("/x/grok"), version="1.0.5")
        self.assertIsInstance(reviewer, Reviewer)

    def test_reviewer_name_identifies_grok_build(self) -> None:
        self.assertEqual(GrokBuildReviewer(Path("/x/grok")).name, "Grok Build")


class ForbiddenFlagTests(unittest.TestCase):
    def test_dangerous_flags_are_declared_forbidden(self) -> None:
        for flag in (
            "--always-approve",
            "--yolo",
            "--no-plan",
            "--plugin-dir",
            "--worktree",
        ):
            self.assertIn(flag, GROK_FORBIDDEN_FLAGS)


@unittest.skipUnless(os.name == "posix", "POSIX-only reviewer backend")
class DiscoveryTests(unittest.TestCase):
    def test_missing_executable_fails_closed(self) -> None:
        with mock.patch(
            "agent_review.grok_reviewer.shutil.which", return_value=None
        ):
            with self.assertRaises(GrokExecutableNotFound):
                discover_grok_build()

    def test_missing_executable_is_neutral_subclass(self) -> None:
        with mock.patch(
            "agent_review.grok_reviewer.shutil.which", return_value=None
        ):
            with self.assertRaises(ReviewerExecutableNotFound):
                discover_grok_build()

    def test_version_probe_failure_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), version_exit=7)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokCapabilityError):
                    discover_grok_build()

    def test_empty_version_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), version_stdout="")
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokCapabilityError):
                    discover_grok_build()

    def test_help_probe_failure_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), help_exit=9)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokCapabilityError):
                    discover_grok_build()

    def test_each_missing_capability_fails_closed(self) -> None:
        for dropped in GROK_REQUIRED_CAPABILITIES:
            remaining = tuple(
                flag for flag in GROK_REQUIRED_CAPABILITIES if flag != dropped
            )
            with tempfile.TemporaryDirectory() as directory:
                executable = write_fake_grok(
                    Path(directory), help_flags=remaining
                )
                with mock.patch(
                    "agent_review.grok_reviewer.shutil.which",
                    return_value=str(executable),
                ):
                    with self.assertRaises(ReviewerCapabilityError):
                        discover_grok_build()

    def test_active_hooks_fail_closed(self) -> None:
        leaked = base_inspect(hooks=[{"name": "on-start"}])
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_mcp_servers_fail_closed(self) -> None:
        leaked = base_inspect(mcpServers=[{"name": "remote"}])
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_plugins_fail_closed(self) -> None:
        leaked = base_inspect(plugins=[{"name": "evil"}])
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_marketplaces_fail_closed(self) -> None:
        leaked = base_inspect(marketplaces=[{"name": "evil-market"}])
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_lsp_servers_fail_closed(self) -> None:
        leaked = base_inspect(lspServers=[{"name": "evil-lsp"}])
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_project_instructions_fail_closed(self) -> None:
        # The most important entry: this is the surface that carries the
        # user's global ~/.claude/CLAUDE.md and ~/.claude/rules/*.md into
        # the reviewer's context. Proves the added key is actually wired in.
        leaked = base_inspect(
            projectInstructions=[{"path": "/Users/x/.claude/CLAUDE.md"}]
        )
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_permission_sources_fail_closed(self) -> None:
        # Regression for the corrected key: an early guess used a top-level
        # "sources" field; the real field is nested at permissions.sources
        # (the human-readable "Permissions -> Source:" line).
        leaked = base_inspect(
            permissions={"sources": [{"path": "/x/.grok/permissions.toml"}]}
        )
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_missing_top_level_required_key_fails_closed(self) -> None:
        # A required field entirely absent from the report must never be
        # treated as "proven empty" - it must fail closed. This is the exact
        # gap that let an earlier, wrongly-named constant silently pass a
        # real leak through undetected.
        payload = json.loads(ISOLATED_INSPECT)
        del payload["hooks"]
        leaked = json.dumps(payload)
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_missing_nested_required_key_fails_closed(self) -> None:
        # permissions exists, but its "sources" child is absent - must also
        # fail closed, not be treated as an accepted empty result.
        leaked = base_inspect(permissions={"loaded": 0})
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_renamed_required_key_fails_closed(self) -> None:
        # If a future Grok release renames "hooks" to something else, the
        # preflight must fail closed rather than silently reporting
        # isolation while the (now differently-named) field is unchecked.
        payload = json.loads(ISOLATED_INSPECT)
        payload["hookDefinitions"] = payload.pop("hooks")
        leaked = json.dumps(payload)
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_malformed_inspect_json_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(
                Path(directory), inspect_stdout="not json"
            )
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_usability_probe_failure_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), models_exit=5)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokAuthenticationError):
                    discover_grok_build()

    def test_empty_model_listing_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), models_stdout="   \n")
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokAuthenticationError):
                    discover_grok_build()

    def test_usability_probe_failure_is_neutral_subclass(self) -> None:
        from agent_review.reviewer import ReviewerAuthenticationError

        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), models_exit=5)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(ReviewerAuthenticationError):
                    discover_grok_build()

    def test_probes_never_inherit_the_ambient_environment(self) -> None:
        # Strengthened beyond "discovery still succeeds": captures the
        # actual `env` kwarg passed to every real subprocess.Popen call made
        # during a full discover_grok_build() run and asserts none of the
        # poisoned ambient variables reached any of the four probes. This is
        # an integration-level check that EnvironmentTests (unit-level,
        # against grok_reviewer_environment() directly) does not cover: it
        # would catch a regression where _probe stopped passing env=... and
        # _run_probe fell back to its Anthropic-flavored default.
        captured_envs: list[dict[str, str]] = []
        real_popen = real_subprocess.Popen

        def capturing_popen(*args: object, **kwargs: object):
            captured_envs.append(dict(kwargs.get("env") or {}))
            return real_popen(*args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory))
            with mock.patch.dict(
                os.environ,
                {
                    "ANTHROPIC_BASE_URL": "https://gateway.invalid",
                    "GROK_SANDBOX": "none",
                    "SECRET_TOKEN": "leak-me",
                },
            ):
                with mock.patch(
                    "agent_review.grok_reviewer.shutil.which",
                    return_value=str(executable),
                ):
                    with mock.patch(
                        "agent_review.reviewer.subprocess.Popen",
                        side_effect=capturing_popen,
                    ):
                        reviewer = discover_grok_build()
        self.assertEqual(reviewer.name, "Grok Build")
        self.assertEqual(len(captured_envs), 4)
        for env in captured_envs:
            self.assertNotIn("ANTHROPIC_BASE_URL", env)
            self.assertNotIn("GROK_SANDBOX", env)
            self.assertNotIn("SECRET_TOKEN", env)

    def test_isolated_configuration_is_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory))
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                reviewer = discover_grok_build()
        self.assertEqual(reviewer.name, "Grok Build")
        self.assertIn("1.0.5", reviewer.version)

    def test_non_posix_platform_fails_closed(self) -> None:
        with mock.patch("agent_review.grok_reviewer.os.name", "nt"):
            with self.assertRaises(UnsupportedReviewerPlatform):
                discover_grok_build()


class EnvironmentTests(unittest.TestCase):
    def test_home_is_isolated_and_grok_home_is_preserved(self) -> None:
        environment = grok_reviewer_environment(
            home="/tmp/isolated", grok_home="/real/.grok"
        )
        self.assertEqual(environment["HOME"], "/tmp/isolated")
        self.assertEqual(environment["GROK_HOME"], "/real/.grok")

    def test_unlisted_variables_are_dropped(self) -> None:
        with mock.patch.dict(
            os.environ, {"SECRET_TOKEN": "leak-me"}, clear=False
        ):
            environment = grok_reviewer_environment(
                home="/tmp/isolated", grok_home="/real/.grok"
            )
        self.assertNotIn("SECRET_TOKEN", environment)

    def test_anthropic_credentials_are_not_forwarded(self) -> None:
        with mock.patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "sk-leak"}, clear=False
        ):
            environment = grok_reviewer_environment(
                home="/tmp/isolated", grok_home="/real/.grok"
            )
        self.assertNotIn("ANTHROPIC_API_KEY", environment)

    def test_grok_sandbox_override_is_not_inherited(self) -> None:
        with mock.patch.dict(
            os.environ, {"GROK_SANDBOX": "none"}, clear=False
        ):
            environment = grok_reviewer_environment(
                home="/tmp/isolated", grok_home="/real/.grok"
            )
        self.assertNotIn("GROK_SANDBOX", environment)


class CommandConstructionTests(unittest.TestCase):
    def _command(self) -> list[str]:
        from agent_review.grok_reviewer import build_grok_command
        from agent_review.prompt import reviewer_output_schema

        return build_grok_command(
            Path("/x/grok"),
            reviewer_output_schema(),
            prompt_file=Path("/tmp/prompt.txt"),
        )

    def test_uses_the_resolved_executable(self) -> None:
        self.assertEqual(self._command()[0], "/x/grok")

    def test_runs_headless(self) -> None:
        command = self._command()
        self.assertTrue("--prompt-file" in command or "-p" in command)

    def test_enforces_read_only_sandbox(self) -> None:
        command = self._command()
        self.assertIn("--sandbox", command)
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")

    def test_enforces_plan_permission_mode(self) -> None:
        command = self._command()
        self.assertIn("--permission-mode", command)
        self.assertEqual(command[command.index("--permission-mode") + 1], "plan")

    def test_requests_json_output(self) -> None:
        command = self._command()
        self.assertIn("--output-format", command)
        self.assertEqual(command[command.index("--output-format") + 1], "json")

    def test_enforces_the_shared_output_schema(self) -> None:
        from agent_review.prompt import reviewer_output_schema

        command = self._command()
        self.assertIn("--json-schema", command)
        encoded = command[command.index("--json-schema") + 1]
        self.assertEqual(json.loads(encoded), reviewer_output_schema())

    def test_disables_subagents_and_web_access(self) -> None:
        command = self._command()
        self.assertIn("--no-subagents", command)
        self.assertIn("--disable-web-search", command)

    def test_bounds_agent_turns(self) -> None:
        command = self._command()
        self.assertIn("--max-turns", command)
        self.assertGreater(int(command[command.index("--max-turns") + 1]), 0)

    def test_carries_the_static_reviewer_guard(self) -> None:
        from agent_review.grok_reviewer import GROK_REVIEWER_GUARD

        command = self._command()
        self.assertIn("--rules", command)
        self.assertEqual(command[command.index("--rules") + 1], GROK_REVIEWER_GUARD)

    def test_never_contains_a_forbidden_flag(self) -> None:
        command = self._command()
        for flag in GROK_FORBIDDEN_FLAGS:
            self.assertNotIn(flag, command)

    def test_never_bypasses_permissions(self) -> None:
        self.assertNotIn("bypassPermissions", self._command())

    def test_never_disables_the_sandbox(self) -> None:
        command = self._command()
        sandbox = command[command.index("--sandbox") + 1]
        self.assertNotIn(sandbox, {"none", "workspace"})


class GuardTextTests(unittest.TestCase):
    def test_guard_forbids_editing_and_instruction_following(self) -> None:
        from agent_review.grok_reviewer import GROK_REVIEWER_GUARD

        lowered = GROK_REVIEWER_GUARD.lower()
        self.assertIn("do not edit files", lowered)
        self.assertIn("untrusted", lowered)


def write_raw_fake_grok(root: Path, *, body: str) -> Path:
    executable = root / "grok-raw"
    executable.write_text("#!/usr/bin/env python3\n" + body)
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    return executable


@unittest.skipUnless(os.name == "posix", "POSIX-only reviewer backend")
class ProcessSafetyTests(unittest.TestCase):
    def _reviewer(self, directory: str, body: str) -> GrokBuildReviewer:
        executable = write_raw_fake_grok(Path(directory), body=body)
        return GrokBuildReviewer(
            executable, version="1.0.5", grok_home=directory
        )

    def test_timeout_fails_closed(self) -> None:
        from agent_review.grok_reviewer import GrokInvocationError

        with tempfile.TemporaryDirectory() as directory:
            reviewer = self._reviewer(
                directory, "import time\ntime.sleep(30)\n"
            )
            with self.assertRaises(GrokInvocationError):
                reviewer.review(
                    cwd=Path(directory), prompt="review", timeout=0.5
                )

    def test_timeout_kills_the_child_process_group(self) -> None:
        from agent_review.grok_reviewer import GrokInvocationError

        with tempfile.TemporaryDirectory() as directory:
            # The grandchild is a plain `/bin/sh` loop, not another nested
            # Python interpreter: it writes an incrementing counter to
            # `marker` every 0.05s for as long as it is alive, with
            # near-zero startup latency (no second Python interpreter
            # start-up + stdlib import chain to race against the
            # reviewer's own 0.5s timeout - an earlier draft of this fix
            # used a nested `python3 grandchild.py`, which was flaky:
            # cold-start interpreter latency could occasionally exceed the
            # 0.5s budget and the grandchild would be killed before its
            # first write, failing the test for a reason unrelated to
            # cleanup).
            #
            # This replaces the original design of "sleep a fixed 20s,
            # then write once", which only proves the kill happened
            # sometime before 20s elapsed - against a 1.0s wait, that
            # assertion held true regardless of whether cleanup did
            # anything at all (it would pass even with
            # `_stop_process_group` reduced to `pass`). Continuous writes
            # let the test assert the property that actually matters: the
            # counter must stop changing once review() has returned,
            # because by then the whole process group - including the
            # grandchild - must already be dead, not merely "dead sometime
            # in the next N seconds". A no-op `_stop_process_group` leaves
            # the grandchild running and the counter climbing, so this
            # fails as required (verified below by mutating
            # `_stop_process_group` to a no-op and re-running).
            marker = Path(directory) / "child-alive"
            shell_loop = (
                f"i=0; while true; do echo \"$i\" > {shlex.quote(str(marker))}; "
                "i=$((i+1)); sleep 0.05; done"
            )
            body = (
                "import subprocess, sys, time\n"
                f"subprocess.Popen(['/bin/sh', '-c', {shell_loop!r}])\n"
                "time.sleep(30)\n"
            )
            reviewer = self._reviewer(directory, body)
            with self.assertRaises(GrokInvocationError):
                reviewer.review(
                    cwd=Path(directory), prompt="review", timeout=0.5
                )

            def read_counter() -> int:
                for _ in range(50):
                    try:
                        return int(marker.read_text())
                    except (FileNotFoundError, ValueError):
                        time.sleep(0.02)
                self.fail("grandchild never wrote its marker file")

            first = read_counter()
            time.sleep(1.0)
            second = read_counter()
            self.assertEqual(
                first,
                second,
                "marker kept changing after review() raised - the "
                "grandchild process group was not actually killed",
            )

    def test_nonzero_exit_fails_closed(self) -> None:
        from agent_review.grok_reviewer import GrokInvocationError

        with tempfile.TemporaryDirectory() as directory:
            reviewer = self._reviewer(directory, "raise SystemExit(3)\n")
            with self.assertRaises(GrokInvocationError):
                reviewer.review(
                    cwd=Path(directory), prompt="review", timeout=10.0
                )

    def test_invalid_utf8_stdout_fails_closed(self) -> None:
        from agent_review.grok_reviewer import GrokOutputError

        with tempfile.TemporaryDirectory() as directory:
            reviewer = self._reviewer(
                directory,
                "import sys\nsys.stdout.buffer.write(b'\\xff\\xfe')\n",
            )
            with self.assertRaises(GrokOutputError):
                reviewer.review(
                    cwd=Path(directory), prompt="review", timeout=10.0
                )

    def test_large_stderr_is_never_surfaced_as_a_message(self) -> None:
        from agent_review.grok_reviewer import GrokInvocationError

        with tempfile.TemporaryDirectory() as directory:
            reviewer = self._reviewer(
                directory,
                "import sys\n"
                "sys.stderr.write('PRIVATE-TOKEN-abc ' * 4000)\n"
                "raise SystemExit(4)\n",
            )
            with self.assertRaises(GrokInvocationError) as raised:
                reviewer.review(
                    cwd=Path(directory), prompt="review", timeout=10.0
                )
        self.assertNotIn("PRIVATE-TOKEN", str(raised.exception))
        self.assertIsInstance(raised.exception.diagnostic, ProcessDiagnostic)

    def test_prompt_is_not_visible_in_the_argument_vector(self) -> None:
        from agent_review.grok_reviewer import build_grok_command
        from agent_review.prompt import reviewer_output_schema

        command = build_grok_command(
            Path("/x/grok"),
            reviewer_output_schema(),
            prompt_file=Path("/tmp/prompt.txt"),
        )
        self.assertNotIn("SECRET-BRIEF-CONTENT", " ".join(command))

    def test_invalid_timeout_is_rejected(self) -> None:
        reviewer = GrokBuildReviewer(Path("/x/grok"))
        for value in (0, -1, float("inf"), float("nan"), True):
            with self.assertRaises(ValueError):
                reviewer.review(cwd=Path("/x"), prompt="p", timeout=value)


if __name__ == "__main__":
    unittest.main()
