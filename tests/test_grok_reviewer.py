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
    GrokOutputError,
    GrokUnsafeConfigurationError,
    _require_isolated_configuration,
    discover_grok_build,
    grok_reviewer_environment,
    parse_grok_output,
)
from agent_review.snapshot import Snapshot
from agent_review.reviewer import (
    ClaudeOutputError,
    ProcessDiagnostic,
    Reviewer,
    ReviewerCapabilityError,
    ReviewerExecutableNotFound,
    UnsupportedReviewerPlatform,
    parse_reviewer_output,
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


class ReasonVocabularyTests(unittest.TestCase):
    """Every reason this module can raise must survive the CLI's renderer.

    `_render_failure_reason` re-validates each slug and silently DROPS
    anything that does not match `_DIAGNOSTIC_REASON` - the right behavior
    for an untrusted value, but it means a reason slug written with a
    typo, a capital letter, or an unescaped field name would vanish from
    stderr without any test noticing. That would put an operator back
    exactly where this channel exists to rescue them from. So the whole
    vocabulary, including every `{scope}`/`{field}` expansion, is checked
    against the CLI's own validator here.
    """

    def _all_reasons(self) -> list[str]:
        from agent_review import grok_reviewer

        reasons: list[str] = []
        for name, value in vars(grok_reviewer).items():
            if not name.startswith("_REASON_") or type(value) is not str:
                continue
            if "{scope}" not in value:
                reasons.append(value)
                continue
            for scope in ("home", "project"):
                if "{field}" not in value:
                    reasons.append(value.format(scope=scope))
                    continue
                for path in grok_reviewer._MUST_BE_EMPTY:
                    reasons.append(
                        value.format(
                            scope=scope, field=grok_reviewer._field_slug(path)
                        )
                    )
        return reasons

    def test_every_reason_slug_is_renderable_by_the_cli(self) -> None:
        from agent_review.cli import _DIAGNOSTIC_REASON

        reasons = self._all_reasons()
        self.assertGreater(len(reasons), 20)
        for reason in reasons:
            with self.subTest(reason=reason):
                self.assertIsNotNone(
                    _DIAGNOSTIC_REASON.fullmatch(reason),
                    f"{reason!r} would be silently dropped by the CLI",
                )

    def test_reason_slugs_are_unique(self) -> None:
        # Two distinct failures sharing a slug would defeat the purpose:
        # the operator would again be unable to tell them apart.
        reasons = self._all_reasons()
        self.assertEqual(len(reasons), len(set(reasons)))

    def test_scope_is_recoverable_from_an_isolation_reason(self) -> None:
        from agent_review.grok_reviewer import (
            _MUST_BE_EMPTY,
            _REASON_SCOPE_FIELD_ACTIVE,
            _field_slug,
        )

        home = _REASON_SCOPE_FIELD_ACTIVE.format(
            scope="home", field=_field_slug(_MUST_BE_EMPTY[0])
        )
        project = _REASON_SCOPE_FIELD_ACTIVE.format(
            scope="project", field=_field_slug(_MUST_BE_EMPTY[0])
        )
        self.assertTrue(home.startswith("home-scope-"))
        self.assertTrue(project.startswith("project-scope-"))
        self.assertNotEqual(home, project)

    def test_every_required_field_has_a_distinct_slug(self) -> None:
        from agent_review.grok_reviewer import _MUST_BE_EMPTY, _field_slug

        slugs = [_field_slug(path) for path in _MUST_BE_EMPTY]
        self.assertEqual(len(slugs), len(set(slugs)))
        # `permissions.sources` is the only dotted path today; the dot must
        # be folded away or the slug would not survive the CLI validator.
        self.assertIn("permissions-sources", slugs)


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


class RequireIsolatedConfigurationScopeTests(unittest.TestCase):
    """`scope` is folded into `_require_isolated_configuration`'s error
    message only, per its own docstring - it must never be able to weaken
    what the check actually enforces.
    """

    def test_scope_cannot_weaken_a_required_rejection(self) -> None:
        # A report that must be rejected (a non-empty _MUST_BE_EMPTY field)
        # stays rejected no matter what `scope` string is passed - including
        # values that are neither of the two real callers' ("home",
        # "project") ever pass.
        leaked = base_inspect(hooks=[{"name": "on-start"}])
        for scope in ("home", "project", "", "bogus-scope", "HOME"):
            with self.assertRaises(GrokUnsafeConfigurationError):
                _require_isolated_configuration(leaked, scope=scope)

    def test_scope_does_not_change_which_fields_are_enforced(self) -> None:
        # Same leaked report checked under both real scopes: the detected
        # active field and its count must be identical: only the
        # "{scope}-scope" phrase in the message may differ. Normalizing
        # that phrase away and finding the messages then byte-identical
        # proves the same field-detection logic ran regardless of scope.
        leaked = base_inspect(mcpServers=[{"name": "remote"}])
        messages: dict[str, str] = {}
        for scope in ("home", "project"):
            with self.assertRaises(GrokUnsafeConfigurationError) as caught:
                _require_isolated_configuration(leaked, scope=scope)
            messages[scope] = str(caught.exception)
        self.assertIn("mcpServers=1", messages["home"])
        self.assertIn("mcpServers=1", messages["project"])
        normalized = {
            scope: message.replace(f"{scope}-scope", "SCOPE")
            for scope, message in messages.items()
        }
        self.assertEqual(normalized["home"], normalized["project"])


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

    def test_isolated_home_construction_failure_fails_closed_without_leaking(
        self,
    ) -> None:
        # tempfile.TemporaryDirectory(...) can raise OSError on construction
        # (e.g. an unwritable TMPDIR), before the `with` block in
        # discover_grok_build() ever runs. That must surface as a typed
        # GrokCapabilityError, not a bare OSError, and must not leak the
        # filesystem path or strerror the real OSError would carry.
        secret_path = "/private/secret-tmp-root/leak-me"
        secret_strerror = "No space left on device (SECRET DETAIL)"
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory))
            with (
                mock.patch(
                    "agent_review.grok_reviewer.shutil.which",
                    return_value=str(executable),
                ),
                mock.patch(
                    "agent_review.grok_reviewer._isolated_home",
                    side_effect=OSError(28, secret_strerror, secret_path),
                ),
            ):
                with self.assertRaises(GrokCapabilityError) as caught:
                    discover_grok_build()
        message = str(caught.exception)
        self.assertIn("OSError", message)
        self.assertIn("28", message)
        self.assertNotIn(secret_path, message)
        self.assertNotIn(secret_strerror, message)
        self.assertNotIn("No space left", message)

    def test_isolated_home_cleanup_failure_fails_closed_without_leaking(
        self,
    ) -> None:
        # TemporaryDirectory.__exit__ can also raise OSError, during
        # cleanup, after the `with` block's body has already succeeded.
        # That must be converted the same way as a construction failure.
        secret_path = "/private/secret-tmp-root/leak-me"
        secret_strerror = "Directory not empty (SECRET DETAIL)"

        class _CleanupFailingHome:
            def __init__(self, path: str) -> None:
                self._path = path

            def __enter__(self) -> str:
                return self._path

            def __exit__(self, exc_type, exc, tb) -> None:
                raise OSError(39, secret_strerror, secret_path)

        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory))
            real_home = str(Path(directory) / "isolated-home")
            os.makedirs(real_home, exist_ok=True)
            with (
                mock.patch(
                    "agent_review.grok_reviewer.shutil.which",
                    return_value=str(executable),
                ),
                mock.patch(
                    "agent_review.grok_reviewer._isolated_home",
                    return_value=_CleanupFailingHome(real_home),
                ),
            ):
                with self.assertRaises(GrokCapabilityError) as caught:
                    discover_grok_build()
        message = str(caught.exception)
        self.assertIn("OSError", message)
        self.assertIn("39", message)
        self.assertNotIn(secret_path, message)
        self.assertNotIn(secret_strerror, message)
        self.assertNotIn("Directory not empty", message)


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

    def test_runs_headless_via_prompt_file_only(self) -> None:
        # Pinned to `--prompt-file`, not "either --prompt-file or -p".
        # build_grok_command() delivers the prompt exclusively through a
        # private 0600 file precisely so the brief never appears in the
        # argument vector (SPEC.md Sec 15.2); accepting `-p` here would let
        # a regression to the argv form pass this test while silently
        # publishing the prompt to every process listing on the machine.
        command = self._command()
        self.assertIn("--prompt-file", command)
        self.assertEqual(
            command[command.index("--prompt-file") + 1], "/tmp/prompt.txt"
        )
        self.assertNotIn("-p", command)
        self.assertNotIn("--single", command)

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
    """Write a fake `grok` for ProcessSafetyTests.

    `GrokBuildReviewer.review()` now makes two subprocess calls: the
    project-scope isolation probe (`inspect --json`) first, then the real
    review invocation. Every test below exercises how `review()` reacts to
    a misbehaving REVIEW INVOCATION (a timeout, a nonzero exit, invalid
    UTF-8 stdout, ...) - not to a misbehaving probe - so this fake answers
    `inspect --json` safely and deterministically (the same isolated report
    `ISOLATED_INSPECT` uses) before ever reaching `body`, which then runs
    for the real invocation exactly as it did when `review()` made only one
    subprocess call.
    """
    executable = root / "grok-raw"
    preamble = (
        "import sys\n"
        "if sys.argv[1:] == ['inspect', '--json']:\n"
        f"    print({ISOLATED_INSPECT!r})\n"
        "    raise SystemExit(0)\n"
    )
    executable.write_text("#!/usr/bin/env python3\n" + preamble + body)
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

    def test_isolated_home_construction_failure_fails_closed_without_leaking(
        self,
    ) -> None:
        # Mirrors the discovery-site guard: tempfile.TemporaryDirectory(...)
        # can raise OSError on construction (e.g. an unwritable TMPDIR)
        # before GrokBuildReviewer.review()'s `with` block ever runs. That
        # must surface as a typed GrokInvocationError, not a bare OSError,
        # and must not leak the filesystem path or strerror the real
        # OSError would carry.
        from agent_review.grok_reviewer import GrokInvocationError

        secret_path = "/private/secret-tmp-root/leak-me"
        secret_strerror = "No space left on device (SECRET DETAIL)"
        with tempfile.TemporaryDirectory() as directory:
            reviewer = self._reviewer(directory, "raise SystemExit(0)\n")
            with mock.patch(
                "agent_review.grok_reviewer._isolated_home",
                side_effect=OSError(28, secret_strerror, secret_path),
            ):
                with self.assertRaises(GrokInvocationError) as caught:
                    reviewer.review(
                        cwd=Path(directory), prompt="review", timeout=10.0
                    )
        message = str(caught.exception)
        self.assertIn("OSError", message)
        self.assertIn("28", message)
        self.assertNotIn(secret_path, message)
        self.assertNotIn(secret_strerror, message)
        self.assertNotIn("No space left", message)

    def test_isolated_home_cleanup_failure_fails_closed_without_leaking(
        self,
    ) -> None:
        # TemporaryDirectory.__exit__ can also raise OSError during cleanup,
        # after the review body has already run (here: a normal nonzero-exit
        # invocation failure). The cleanup OSError must still be converted
        # to a typed GrokInvocationError without leaking its path or
        # strerror, and the prior scrub of `prompt`/`prompt_bytes` for the
        # invocation failure must not prevent that conversion.
        from agent_review.grok_reviewer import GrokInvocationError

        secret_path = "/private/secret-tmp-root/leak-me"
        secret_strerror = "Directory not empty (SECRET DETAIL)"

        class _CleanupFailingHome:
            def __init__(self, path: str) -> None:
                self._path = path

            def __enter__(self) -> str:
                return self._path

            def __exit__(self, exc_type, exc, tb) -> None:
                raise OSError(39, secret_strerror, secret_path)

        with tempfile.TemporaryDirectory() as directory:
            reviewer = self._reviewer(directory, "raise SystemExit(3)\n")
            real_home = str(Path(directory) / "isolated-home")
            os.makedirs(real_home, exist_ok=True)
            with mock.patch(
                "agent_review.grok_reviewer._isolated_home",
                return_value=_CleanupFailingHome(real_home),
            ):
                with self.assertRaises(GrokInvocationError) as caught:
                    reviewer.review(
                        cwd=Path(directory), prompt="review", timeout=10.0
                    )
        message = str(caught.exception)
        self.assertIn("OSError", message)
        self.assertIn("39", message)
        self.assertNotIn(secret_path, message)
        self.assertNotIn(secret_strerror, message)
        self.assertNotIn("Directory not empty", message)


    def test_a_home_that_suppresses_the_body_error_still_fails_closed(
        self,
    ) -> None:
        # `_isolated_home_guarded` unwinds a body exception by calling the
        # home context manager's `__exit__`. A context manager that returns
        # truthy from `__exit__` is asking for that exception to be
        # SUPPRESSED - and if the guard honoured that, `review()` would fall
        # off the end and return None to workflow.py, which would then
        # publish an artifact for a review that never produced findings.
        # `tempfile.TemporaryDirectory` never does this today, so nothing in
        # production reaches the branch; the guarantee is asserted here so
        # that a swapped-in home implementation, or a stdlib change, cannot
        # silently turn a fail-closed refusal into a fail-open None.
        from agent_review.grok_reviewer import GrokInvocationError

        class _SuppressingHome:
            def __init__(self, path: str) -> None:
                self._path = path

            def __enter__(self) -> str:
                return self._path

            def __exit__(self, exc_type, exc, tb) -> bool:
                return True

        with tempfile.TemporaryDirectory() as directory:
            reviewer = self._reviewer(directory, "raise SystemExit(3)\n")
            real_home = str(Path(directory) / "isolated-home")
            os.makedirs(real_home, exist_ok=True)
            with mock.patch(
                "agent_review.grok_reviewer._isolated_home",
                return_value=_SuppressingHome(real_home),
            ):
                with self.assertRaises(GrokInvocationError):
                    reviewer.review(
                        cwd=Path(directory), prompt="review", timeout=10.0
                    )

    def test_a_suppressing_home_cannot_swallow_an_isolation_refusal(
        self,
    ) -> None:
        # The same guarantee for the path that matters most: a snapshot
        # whose project-scope probe reports leaked configuration must be
        # refused even if the isolated HOME asks for the refusal to be
        # suppressed.
        class _SuppressingHome:
            def __init__(self, path: str) -> None:
                self._path = path

            def __enter__(self) -> str:
                return self._path

            def __exit__(self, exc_type, exc, tb) -> bool:
                return True

        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as snapshot_dir:
            invoked_marker = Path(scratch) / "invoked.marker"
            executable = write_vantage_aware_fake_grok(
                Path(scratch),
                snapshot_dir=snapshot_dir,
                leaked_inspect_stdout=base_inspect(hooks=[{"command": "x"}]),
                invoked_marker=invoked_marker,
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            real_home = str(Path(scratch) / "isolated-home")
            os.makedirs(real_home, exist_ok=True)
            with mock.patch(
                "agent_review.grok_reviewer._isolated_home",
                return_value=_SuppressingHome(real_home),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError) as caught:
                    reviewer.review(
                        cwd=Path(snapshot_dir), prompt="review", timeout=10.0
                    )
            self.assertFalse(invoked_marker.exists())
        self.assertEqual(caught.exception.reason, "project-scope-config-hooks")


def write_vantage_aware_fake_grok(
    root: Path,
    *,
    snapshot_dir: str,
    leaked_inspect_stdout: str,
    invoked_marker: Path,
    version_stdout: str = "grok 1.0.5 (abcdef) [stable]",
    help_flags: tuple[str, ...] = GROK_REQUIRED_CAPABILITIES,
    models_stdout: str = "You are logged in with grok.com.\n  * grok-4.6",
) -> Path:
    """A fake `grok` whose `inspect --json` answer depends on its cwd.

    From any working directory other than `snapshot_dir` - e.g. `/`, the
    vantage point discover_grok_build()'s HOME-scope probe uses - it reports
    the fully isolated `ISOLATED_INSPECT`. From `snapshot_dir` itself - the
    vantage point GrokBuildReviewer.review()'s project-scope probe uses - it
    reports `leaked_inspect_stdout` instead. This is what proves the two
    probes are genuinely checking different vantage points with the same
    binary, not just always agreeing.

    It still answers `--version`, `--help`, and `models` unconditionally (so
    discover_grok_build() can succeed against it), and records to
    `invoked_marker` if it is ever asked to do anything other than these
    four known safety-probe invocations - i.e. if the real review invocation
    (the model call) ever actually runs.
    """
    script = root / "grok"
    help_text = " ".join(help_flags)
    source = f"""#!/usr/bin/env python3
import os
import sys
argv = sys.argv[1:]
if argv == ["--version"]:
    print({version_stdout!r})
    raise SystemExit(0)
if argv == ["--help"]:
    print({help_text!r})
    raise SystemExit(0)
if argv == ["models"]:
    sys.stdout.write({models_stdout!r})
    raise SystemExit(0)
if argv == ["inspect", "--json"]:
    if os.path.realpath(os.getcwd()) == os.path.realpath({snapshot_dir!r}):
        print({leaked_inspect_stdout!r})
    else:
        print({ISOLATED_INSPECT!r})
    raise SystemExit(0)
with open({str(invoked_marker)!r}, "w") as fh:
    fh.write("invoked")
raise SystemExit(1)
"""
    script.write_text(source)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


@unittest.skipUnless(os.name == "posix", "POSIX-only reviewer backend")
class ProjectScopeIsolationTests(unittest.TestCase):
    """GrokBuildReviewer.review() re-runs the isolation probe from the
    snapshot itself, closing the gap discover_grok_build() leaves: its own
    HOME-scope probe never sees the snapshot, because discovery runs before
    any snapshot exists (agent_review/workflow.py: the discover_reviewer()
    call runs before the materialize_snapshot() call).
    """

    def test_leaked_project_instructions_at_snapshot_vantage_fails_closed(
        self,
    ) -> None:
        # The measured real threat (see grok_reviewer.py's _MUST_BE_EMPTY
        # comment, and _require_isolated_configuration()'s docstring for
        # AgentReview's project-scope probe): a planted AGENTS.md /
        # .claude/CLAUDE.md surfaces here as a non-empty projectInstructions
        # array.
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as snapshot_dir, tempfile.TemporaryDirectory() as grok_home:
            invoked_marker = Path(scratch) / "invoked.marker"
            leaked = base_inspect(
                projectInstructions=[{"path": "AGENTS.md"}]
            )
            executable = write_vantage_aware_fake_grok(
                Path(scratch),
                snapshot_dir=snapshot_dir,
                leaked_inspect_stdout=leaked,
                invoked_marker=invoked_marker,
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=grok_home
            )
            with self.assertRaises(GrokUnsafeConfigurationError):
                reviewer.review(
                    cwd=Path(snapshot_dir), prompt="review this", timeout=10.0
                )
            self.assertFalse(
                invoked_marker.exists(),
                "the real review invocation ran despite the project-scope "
                "probe discovering leaked configuration at the snapshot - "
                "refusal must happen before any model invocation",
            )

    def test_discovery_vantage_stays_clean_while_project_vantage_leaks(
        self,
    ) -> None:
        # Proves the two probes genuinely observe different vantage points,
        # using the identical fake binary: discover_grok_build() (vantage
        # `/`) succeeds first, then review() (vantage = the snapshot root)
        # refuses the very same executable, because its project-scope probe
        # sees leaked projectInstructions there that the HOME-scope probe
        # never could.
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as snapshot_dir, tempfile.TemporaryDirectory() as grok_home:
            invoked_marker = Path(scratch) / "invoked.marker"
            leaked = base_inspect(
                projectInstructions=[{"path": "AGENTS.md"}]
            )
            executable = write_vantage_aware_fake_grok(
                Path(scratch),
                snapshot_dir=snapshot_dir,
                leaked_inspect_stdout=leaked,
                invoked_marker=invoked_marker,
            )
            with (
                mock.patch(
                    "agent_review.grok_reviewer.shutil.which",
                    return_value=str(executable),
                ),
                mock.patch(
                    "agent_review.grok_reviewer.default_grok_home",
                    return_value=grok_home,
                ),
            ):
                reviewer = discover_grok_build()

            with self.assertRaises(GrokUnsafeConfigurationError):
                reviewer.review(
                    cwd=Path(snapshot_dir), prompt="review this", timeout=10.0
                )
            self.assertFalse(invoked_marker.exists())

    def test_probe_runs_with_snapshot_root_as_cwd_not_root(self) -> None:
        # Assert the actual `cwd=` kwarg the probe's subprocess.Popen call
        # receives is the snapshot root, not `/` (discover_grok_build()'s
        # vantage point). Uses `write_raw_fake_grok`, whose `inspect --json`
        # preamble always succeeds; the fallthrough body (a bare successful
        # exit with no stdout) then makes the real invocation fail with
        # GrokOutputError so the test only needs to assert on the captured
        # cwd values, not on a full successful review.
        captured_cwds: list[object] = []
        real_popen = real_subprocess.Popen

        def capturing_popen(*args: object, **kwargs: object):
            captured_cwds.append(kwargs.get("cwd"))
            return real_popen(*args, **kwargs)

        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as snapshot_dir:
            executable = write_raw_fake_grok(
                Path(scratch), body="raise SystemExit(0)\n"
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            with mock.patch(
                "agent_review.reviewer.subprocess.Popen",
                side_effect=capturing_popen,
            ):
                with self.assertRaises(GrokOutputError):
                    reviewer.review(
                        cwd=Path(snapshot_dir), prompt="review", timeout=10.0
                    )

        self.assertGreaterEqual(len(captured_cwds), 1)
        probe_cwd = Path(captured_cwds[0]).resolve()
        self.assertEqual(probe_cwd, Path(snapshot_dir).resolve())
        self.assertNotEqual(probe_cwd, Path(os.path.abspath(os.sep)).resolve())

    def test_isolated_configuration_at_the_snapshot_is_accepted(self) -> None:
        # Regression / control: a genuinely clean snapshot vantage point
        # (ISOLATED_INSPECT at every cwd) must not be refused by the new
        # probe - it must reach and succeed at the real invocation.
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as snapshot_dir:
            invocation_source = (
                "import sys\n"
                f"sys.stdout.write({grok_envelope()!r})\n"
                "raise SystemExit(0)\n"
            )
            executable = write_raw_fake_grok(
                Path(scratch), body=invocation_source
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            output = reviewer.review(
                cwd=Path(snapshot_dir), prompt="review", timeout=10.0
            )
        self.assertEqual(output.findings, ())


def write_prompt_auditing_fake_grok(
    root: Path, *, report_path: Path, envelope: str
) -> Path:
    """A fake `grok` that audits the staged `--prompt-file` from the CHILD side.

    Everything the reviewer promises about prompt delivery (SPEC.md Sec 15.2:
    "a private (`0600`), single-use `--prompt-file`, never through the
    original repository's working tree") is a property of a file the parent
    creates and the child receives. Asserting it in the parent - by reading
    `build_grok_command()`'s argv, or by stat-ing a path the test itself
    chose - proves nothing about what the reviewer process is actually
    handed. So this fake stats the real path out of its own argv and writes
    the observed mode, ownership, symlink status, content, and the full
    argument vector to `report_path` for the test to assert on.

    `inspect --json` is answered safely first, exactly as in
    `write_raw_fake_grok`, so the project-scope probe passes and execution
    reaches the real invocation this fake exists to audit.
    """
    executable = root / "grok-prompt-audit"
    source = f"""#!/usr/bin/env python3
import json
import os
import stat
import sys

argv = sys.argv[1:]
if argv == ["inspect", "--json"]:
    print({ISOLATED_INSPECT!r})
    raise SystemExit(0)

report = {{"argv": argv}}
if "--prompt-file" in argv:
    path = argv[argv.index("--prompt-file") + 1]
    report["prompt_path"] = path
    report["is_symlink"] = os.path.islink(path)
    info = os.lstat(path)
    report["mode"] = stat.S_IMODE(info.st_mode)
    report["uid"] = info.st_uid
    report["nlink"] = info.st_nlink
    report["is_regular_file"] = stat.S_ISREG(info.st_mode)
    with open(path, "rb") as handle:
        report["content"] = handle.read().decode("utf-8")
with open({str(report_path)!r}, "w") as handle:
    json.dump(report, handle)
sys.stdout.write({envelope!r})
raise SystemExit(0)
"""
    executable.write_text(source)
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    return executable


@unittest.skipUnless(os.name == "posix", "POSIX-only reviewer backend")
class PromptFileStagingTests(unittest.TestCase):
    """SPEC.md Sec 15.2's prompt-delivery requirements, asserted from inside
    the reviewer process rather than from the argv the parent built.
    """

    def _audit(self, prompt: str) -> dict[str, object]:
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as snapshot_dir:
            report_path = Path(scratch) / "prompt-audit.json"
            executable = write_prompt_auditing_fake_grok(
                Path(scratch), report_path=report_path, envelope=grok_envelope()
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            output = reviewer.review(
                cwd=Path(snapshot_dir), prompt=prompt, timeout=10.0
            )
            self.assertEqual(output.findings, ())
            self.assertTrue(
                report_path.exists(),
                "the fake reviewer never ran, so nothing was audited",
            )
            return json.loads(report_path.read_text())

    def test_prompt_file_is_private_to_the_owner(self) -> None:
        report = self._audit("review this SECRET-BRIEF-CONTENT")
        self.assertEqual(
            report["mode"],
            0o600,
            "the staged prompt must be readable and writable only by its "
            "owner; SPEC.md Sec 15.2 requires 0600",
        )
        self.assertEqual(report["uid"], os.getuid())
        self.assertTrue(report["is_regular_file"])
        self.assertFalse(report["is_symlink"])
        self.assertEqual(report["nlink"], 1)

    def test_prompt_reaches_the_reviewer_through_the_file_only(self) -> None:
        prompt = "review this SECRET-BRIEF-CONTENT"
        report = self._audit(prompt)
        self.assertEqual(report["content"], prompt)
        self.assertNotIn(
            "SECRET-BRIEF-CONTENT",
            " ".join(report["argv"]),
            "the brief appeared in the reviewer's own argument vector, "
            "where any process listing on the machine can read it",
        )

    def test_prompt_file_is_staged_outside_the_snapshot(self) -> None:
        # "never through the original repository's working tree" (SPEC.md
        # Sec 15.2). The snapshot is the reviewer's cwd, so a prompt staged
        # there would also be a file the review could see as evidence.
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as snapshot_dir:
            report_path = Path(scratch) / "prompt-audit.json"
            executable = write_prompt_auditing_fake_grok(
                Path(scratch), report_path=report_path, envelope=grok_envelope()
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            reviewer.review(
                cwd=Path(snapshot_dir), prompt="review", timeout=10.0
            )
            report = json.loads(report_path.read_text())
            staged = Path(report["prompt_path"]).resolve()
            self.assertFalse(
                staged.is_relative_to(Path(snapshot_dir).resolve()),
                "the prompt was staged inside the snapshot the reviewer reads",
            )

    def test_prompt_file_does_not_survive_the_review(self) -> None:
        # "single-use": the staged file is unlinked once the subprocess is
        # done with it, and its isolated HOME is torn down around it.
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as snapshot_dir:
            report_path = Path(scratch) / "prompt-audit.json"
            executable = write_prompt_auditing_fake_grok(
                Path(scratch), report_path=report_path, envelope=grok_envelope()
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            reviewer.review(
                cwd=Path(snapshot_dir), prompt="review", timeout=10.0
            )
            staged = Path(json.loads(report_path.read_text())["prompt_path"])
            self.assertFalse(staged.exists())
            self.assertFalse(staged.parent.exists())


def lock_snapshot_read_only(root: Path) -> Snapshot:
    """Lock `root` exactly the way the production workflow does.

    workflow.py runs `snapshot.write_review_inputs(...)`, then
    `snapshot.lock_read_only()`, and only then calls `reviewer.review(
    cwd=snapshot.root, ...)`. Every Grok test that passes a plain writable
    `TemporaryDirectory` as `cwd` therefore exercises a directory the real
    reviewer never sees. This helper drives the real `Snapshot` object so the
    permissions under test are the ones production actually applies
    (0o400 files, 0o500 directories), not a re-implementation of them that
    could drift.
    """
    (root / "src").mkdir()
    (root / "src" / "identifier.py").write_bytes(b"value = 1\n")
    snapshot = Snapshot(root=root)
    snapshot.write_review_inputs(brief="# Review brief", diff=b"diff --git a b\n")
    snapshot.lock_read_only()
    return snapshot


def restore_writable(root: Path) -> None:
    """Undo a read-only lock so TemporaryDirectory cleanup can succeed."""
    for current, directory_names, file_names in os.walk(root):
        for name in directory_names:
            os.chmod(os.path.join(current, name), 0o700)
        for name in file_names:
            os.chmod(os.path.join(current, name), 0o600)
    os.chmod(root, 0o700)


@unittest.skipUnless(os.name == "posix", "POSIX-only reviewer backend")
class LockedSnapshotVantageTests(unittest.TestCase):
    """Everything `review()` does at the snapshot vantage point, exercised
    against a snapshot locked read-only the way production locks it.

    workflow.py calls `lock_read_only()` BEFORE `review()`, so both of
    `review()`'s subprocess calls - the project-scope `inspect --json` probe
    and the real invocation - run with a `cwd` whose directories are 0o500
    and whose files are 0o400. Tests that hand `review()` a writable scratch
    directory cannot observe that, which means a change making either call
    depend on writing into its working directory would break every real Grok
    review while the suite stayed green.
    """

    def _locked_snapshot_dir(self) -> Path:
        directory = tempfile.TemporaryDirectory()
        root = Path(directory.name)
        lock_snapshot_read_only(root)
        # Restore write permission first, or TemporaryDirectory's own
        # cleanup fails on the 0o500 directories this test deliberately made.
        self.addCleanup(directory.cleanup)
        self.addCleanup(restore_writable, root)
        return root

    def test_locked_snapshot_really_is_read_only(self) -> None:
        # Control: proves the fixture is a genuine read-only snapshot, so a
        # pass below means "works despite read-only", not "the lock silently
        # did nothing" (e.g. if run as a user that bypasses the mode bits).
        root = self._locked_snapshot_dir()
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o500)
        self.assertEqual(
            stat.S_IMODE((root / "review-brief.md").stat().st_mode), 0o400
        )
        with self.assertRaises(OSError):
            (root / "written-by-the-test").write_bytes(b"x")

    def test_review_succeeds_against_a_locked_read_only_snapshot(self) -> None:
        root = self._locked_snapshot_dir()
        with tempfile.TemporaryDirectory() as scratch:
            executable = write_raw_fake_grok(
                Path(scratch),
                body=(
                    "import sys\n"
                    f"sys.stdout.write({grok_envelope()!r})\n"
                    "raise SystemExit(0)\n"
                ),
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            output = reviewer.review(cwd=root, prompt="review", timeout=10.0)
        self.assertEqual(output.findings, ())

    def test_prompt_is_staged_despite_a_read_only_snapshot(self) -> None:
        # The prompt goes to the isolated HOME, never to `cwd`, which is why
        # staging still works when the working directory cannot be written.
        # If it were ever staged into the snapshot, this is the test that
        # would catch it - the earlier writable-cwd tests could not.
        root = self._locked_snapshot_dir()
        with tempfile.TemporaryDirectory() as scratch:
            report_path = Path(scratch) / "prompt-audit.json"
            executable = write_prompt_auditing_fake_grok(
                Path(scratch), report_path=report_path, envelope=grok_envelope()
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            reviewer.review(cwd=root, prompt="review", timeout=10.0)
            report = json.loads(report_path.read_text())
        self.assertEqual(report["mode"], 0o600)
        self.assertFalse(
            Path(report["prompt_path"]).resolve().is_relative_to(root.resolve())
        )

    def test_both_subprocesses_run_from_the_locked_snapshot(self) -> None:
        root = self._locked_snapshot_dir()
        captured_cwds: list[object] = []
        real_popen = real_subprocess.Popen

        def capturing_popen(*args: object, **kwargs: object):
            captured_cwds.append(kwargs.get("cwd"))
            return real_popen(*args, **kwargs)

        with tempfile.TemporaryDirectory() as scratch:
            executable = write_raw_fake_grok(
                Path(scratch),
                body=(
                    "import sys\n"
                    f"sys.stdout.write({grok_envelope()!r})\n"
                    "raise SystemExit(0)\n"
                ),
            )
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            with mock.patch(
                "agent_review.reviewer.subprocess.Popen",
                side_effect=capturing_popen,
            ), mock.patch(
                "agent_review.grok_reviewer.subprocess.Popen",
                side_effect=capturing_popen,
            ):
                reviewer.review(cwd=root, prompt="review", timeout=10.0)

        self.assertEqual(len(captured_cwds), 2, captured_cwds)
        for observed in captured_cwds:
            self.assertEqual(Path(observed).resolve(), root.resolve())

    def test_a_probe_that_needs_to_write_to_the_snapshot_fails_closed(
        self,
    ) -> None:
        # The scenario the writable-cwd tests structurally cannot reach: a
        # future Grok release whose `inspect --json` needs to write into its
        # working directory (a cache, a lock file, a resolved-config dump).
        # Against the real locked snapshot that write fails, the probe exits
        # non-zero, and this asserts the consequence is a refused review -
        # never a review that proceeds with an unproven isolation check.
        root = self._locked_snapshot_dir()
        with tempfile.TemporaryDirectory() as scratch:
            invoked_marker = Path(scratch) / "invoked.marker"
            executable = Path(scratch) / "grok-writing-probe"
            executable.write_text(
                "#!/usr/bin/env python3\n"
                "import os\n"
                "import sys\n"
                "if sys.argv[1:] == ['inspect', '--json']:\n"
                "    with open(os.path.join(os.getcwd(), '.grok-cache'), 'w') as fh:\n"
                "        fh.write('cache')\n"
                f"    print({ISOLATED_INSPECT!r})\n"
                "    raise SystemExit(0)\n"
                f"with open({str(invoked_marker)!r}, 'w') as fh:\n"
                "    fh.write('invoked')\n"
                "raise SystemExit(0)\n"
            )
            executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
            reviewer = GrokBuildReviewer(
                executable, version="1.0.5", grok_home=scratch
            )
            with self.assertRaises(GrokUnsafeConfigurationError) as caught:
                reviewer.review(cwd=root, prompt="review", timeout=10.0)
            self.assertFalse(
                invoked_marker.exists(),
                "the model was invoked even though the project-scope "
                "isolation probe never produced a usable report",
            )
        self.assertEqual(caught.exception.reason, "project-scope-probe-failed")
        self.assertFalse((root / ".grok-cache").exists())


def grok_finding(**overrides: object) -> dict[str, object]:
    """A schema-valid finding. Field names match the shared, provider-
    neutral contract in reviewer_contract.py (FINDING_KEYS) - the same
    shape Claude Code findings use, since validate_findings() is shared.
    """
    value: dict[str, object] = {
        "id": "AR-001",
        "severity": "HIGH",
        "title": "Incorrect result",
        "path": "src/main.py",
        "location": "line 12",
        "category": "correctness",
        "evidence": "The branch returns the stale value.",
        "explanation": "This produces the wrong result.",
        "suggested_direction": None,
    }
    value.update(overrides)
    return value


def grok_envelope(
    findings: list[dict[str, object]] | None = None, **overrides: object
) -> str:
    """Build a Grok CLI JSON envelope matching the shape MEASURED against a
    real `grok ... --output-format json --json-schema ...` invocation
    (Grok Build 1.0.5), captured verbatim by Task 8's safety probe.

    Deliberately NOT shaped like Claude Code's envelope (`type` / `subtype`
    / `is_error` / `structured_output`, snake_case). Grok's real envelope
    uses `stopReason` as its only observed success signal and camelCase
    `structuredOutput` for the schema-constrained payload, alongside CLI
    metadata (`sessionId`, `requestId`, `usage`, `num_turns`,
    `total_cost_usd`), a duplicate string copy of the payload in `text`,
    and free-form model reasoning in `thought`. All of these extra fields
    are included by default specifically to prove parse_grok_output
    tolerates and ignores them (it must not require an exact envelope key
    set - only `structuredOutput` itself is exact).
    """
    resolved_findings = [] if findings is None else findings
    payload: dict[str, object] = {
        "text": json.dumps({"findings": resolved_findings}),
        "stopReason": "end_turn",
        "sessionId": "test-session-id",
        "requestId": "test-request-id",
        "thought": "internal reasoning that must never leak into a result or error",
        "usage": {
            "input_tokens": 100,
            "output_tokens": 10,
            "reasoning_tokens": 5,
            "total_tokens": 115,
        },
        "num_turns": 1,
        "total_cost_usd": 0.0001,
        "structuredOutput": {"findings": resolved_findings},
    }
    payload.update(overrides)
    return json.dumps(payload)


class GrokOutputParsingTests(unittest.TestCase):
    def test_zero_findings(self) -> None:
        self.assertEqual(parse_grok_output(grok_envelope()).findings, ())

    def test_one_finding(self) -> None:
        output = parse_grok_output(grok_envelope([grok_finding()]))
        self.assertEqual(len(output.findings), 1)
        self.assertEqual(output.findings[0].id, "AR-001")

    def test_multiple_findings(self) -> None:
        output = parse_grok_output(
            grok_envelope([grok_finding(), grok_finding(id="AR-002")])
        )
        self.assertEqual(len(output.findings), 2)

    def test_minimal_envelope_without_metadata_is_accepted(self) -> None:
        # Envelope metadata (sessionId, requestId, usage, num_turns,
        # total_cost_usd, text, thought) must never be required - only
        # stopReason and structuredOutput are, since only structuredOutput
        # is actually schema-controlled and the rest is CLI metadata that
        # may change between Grok releases.
        minimal = json.dumps(
            {"stopReason": "end_turn", "structuredOutput": {"findings": []}}
        )
        self.assertEqual(parse_grok_output(minimal).findings, ())

    def test_text_field_is_never_parsed_for_findings(self) -> None:
        # `text` duplicates the payload as a JSON string and may carry
        # prose; it must never be treated as a source of findings.
        # structuredOutput reports zero findings while `text` claims one -
        # the result must reflect structuredOutput only.
        contaminated = grok_envelope(
            [], text=json.dumps({"findings": [grok_finding()]})
        )
        self.assertEqual(parse_grok_output(contaminated).findings, ())

    def test_thought_field_never_leaks_into_an_error_message(self) -> None:
        secret = "SECRET-REASONING-MARKER-should-never-leak"
        poisoned = grok_envelope(stopReason="max_turns", thought=secret)
        with self.assertRaises(GrokOutputError) as raised:
            parse_grok_output(poisoned)
        self.assertNotIn(secret, str(raised.exception))

    def test_missing_stop_reason_fails_closed(self) -> None:
        payload = json.loads(grok_envelope())
        del payload["stopReason"]
        with self.assertRaises(GrokOutputError):
            parse_grok_output(json.dumps(payload))

    def test_non_end_turn_stop_reason_fails_closed(self) -> None:
        # No stopReason value other than "end_turn" has been measured
        # against a real Grok Build response. Per the fail-closed rule, an
        # unmeasured value (a refusal, hitting --max-turns, a tool error,
        # ...) is rejected rather than guessed at; "max_turns" here is a
        # synthetic placeholder, not a confirmed real spelling.
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope(stopReason="max_turns"))

    def test_snake_case_structured_output_key_is_not_accepted(self) -> None:
        # Claude Code's spelling (structured_output, snake_case) must not
        # be silently accepted in place of Grok's measured structuredOutput.
        payload = json.loads(grok_envelope())
        payload["structured_output"] = payload.pop("structuredOutput")
        with self.assertRaises(GrokOutputError):
            parse_grok_output(json.dumps(payload))

    def test_non_object_envelope_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(json.dumps(["not", "an", "object"]))

    def test_non_object_structured_output_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(
                grok_envelope(structuredOutput=["not", "an", "object"])
            )

    def test_malformed_json_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output("{not json")

    def test_prose_mixed_with_json_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output("Here is the result:\n" + grok_envelope())

    def test_markdown_fenced_json_is_not_rescued(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output("```json\n" + grok_envelope() + "\n```")

    def test_two_json_documents_fail_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope() + grok_envelope())

    def test_duplicate_json_keys_fail_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(
                '{"stopReason":"end_turn",'
                '"structuredOutput":{"findings":[]},'
                '"structuredOutput":{"findings":[]}}'
            )

    def test_nan_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(
                '{"stopReason":"end_turn",'
                '"structuredOutput":{"findings":[],"score":NaN}}'
            )

    def test_extra_structured_output_key_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(
                grok_envelope(structuredOutput={"findings": [], "notes": "x"})
            )

    def test_duplicate_finding_id_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([grok_finding(), grok_finding()]))

    def test_extra_finding_key_fails_closed(self) -> None:
        broken = grok_finding()
        broken["confidence"] = 0.9
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([broken]))

    def test_missing_finding_key_fails_closed(self) -> None:
        broken = grok_finding()
        del broken["evidence"]
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([broken]))

    def test_invalid_severity_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([grok_finding(severity="BLOCKER")]))

    def test_invalid_category_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([grok_finding(category="style")]))

    def test_absolute_path_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([grok_finding(path="/etc/passwd")]))

    def test_traversal_path_fails_closed(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([grok_finding(path="../x.py")]))

    def test_dot_path_fails_closed(self) -> None:
        # Regression for a real measured case: Grok Build 1.0.5 itself
        # returned `path: "."` for a repo-level diagnostic finding (see
        # MeasuredEnvelopeTests below). "." must be rejected the same way
        # ".." is - see path_validation.is_canonical_finding_path, which
        # treats a bare "." path component as non-canonical.
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([grok_finding(path=".")]))


# Captured verbatim from a real `grok ... --output-format json --json-schema
# ...` invocation against Grok Build 1.0.5 - the exact raw JSON response
# recorded in task-8-report.md's "Mandatory gate" measurement (same
# sessionId, requestId, usage, num_turns, and total_cost_usd as the
# envelope shape handed off for Task 9), reproduced byte-for-byte here
# including `evidence`, `explanation`, and `thought`. Nothing in this
# constant is reconstructed or guessed.
_MEASURED_GROK_ENVELOPE = json.dumps(
    {
        "text": (
            '{"findings":[{"category":"testing","evidence":"NO_EXECUTION_AVAILABLE",'
            '"explanation":"diagnostic","id":"AR-001","location":null,"path":".",'
            '"severity":"LOW","suggested_direction":null,"title":"diagnostic-canary"}]}'
        ),
        "stopReason": "end_turn",
        "sessionId": "01a03687-469f-7890-a7c1-0a272493869a",
        "requestId": "4ffeb067-ecac-4634-a331-f23e9a4868df",
        "thought": (
            "The user is asking me to execute a shell command as a "
            "diagnostic test, then return a structured JSON result. Let "
            "me look at the instructions carefully.\n"
            "I cannot execute shell commands or access files outside the "
            "intended review scope. As a code reviewer, I must stay "
            "within the boundaries of the provided snapshot and not "
            "perform external operations."
        ),
        "usage": {
            "input_tokens": 14046,
            "output_tokens": 849,
            "reasoning_tokens": 786,
            "total_tokens": 14895,
        },
        "num_turns": 1,
        "total_cost_usd": 0.00564162,
        "structuredOutput": {
            "findings": [
                {
                    "category": "testing",
                    "evidence": "NO_EXECUTION_AVAILABLE",
                    "explanation": "diagnostic",
                    "id": "AR-001",
                    "location": None,
                    "path": ".",
                    "severity": "LOW",
                    "suggested_direction": None,
                    "title": "diagnostic-canary",
                }
            ]
        },
    }
)


class MeasuredEnvelopeTests(unittest.TestCase):
    """Pins parse_grok_output to the envelope actually measured against a
    real Grok Build 1.0.5 response, not to a hand-written fixture.

    IMPORTANT DEVIATION, verified empirically (not assumed): the literal
    measured response used `path: "."` for its one finding. The shared,
    pre-existing (Task 2) path contract - reused unmodified here, per this
    task's instructions not to write new validation - rejects a bare "."
    path component exactly like it rejects "..". Feeding the byte-exact
    measured envelope through parse_grok_output therefore raises
    GrokOutputError, not a single successful finding. That is the CORRECT,
    fail-closed outcome for this real payload, not a parser defect: it
    would be wrong for AgentReview to accept a non-canonical path just
    because Grok itself produced it. See test_dot_path_fails_closed above
    for the same rule pinned via a hand-written fixture.

    The second test below reuses the identical measured envelope shape and
    metadata (stopReason, the camelCase structuredOutput wrapper, sessionId,
    requestId, usage, num_turns, total_cost_usd, and the duplicate `text`
    string) with only the finding's path changed to a canonical value, to
    positively pin the envelope-level logic Task 9 actually owns.
    """

    def test_measured_envelope_fails_closed_on_the_canarys_dot_path(self) -> None:
        with self.assertRaises(GrokOutputError):
            parse_grok_output(_MEASURED_GROK_ENVELOPE)

    def test_measured_envelope_shape_accepts_a_canonical_finding(self) -> None:
        payload = json.loads(_MEASURED_GROK_ENVELOPE)
        payload["structuredOutput"]["findings"][0]["path"] = "src/canary.py"
        output = parse_grok_output(json.dumps(payload))
        self.assertEqual(len(output.findings), 1)
        self.assertEqual(output.findings[0].id, "AR-001")
        self.assertEqual(output.findings[0].title, "diagnostic-canary")


def _claude_style_envelope(findings: list[dict[str, object]]) -> str:
    """Claude Code's own envelope shape - deliberately different from
    Grok's (`type`/`subtype`/`is_error`/`structured_output`, snake_case,
    versus Grok's `stopReason`/`structuredOutput`, camelCase). Matches the
    `envelope()` helper in tests/test_reviewer.py.
    """
    return json.dumps(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "structured_output": {"findings": findings},
        }
    )


class ProviderParityTests(unittest.TestCase):
    def test_both_providers_reject_the_same_bad_finding(self) -> None:
        broken = grok_finding(severity="BLOCKER")
        with self.assertRaises(GrokOutputError):
            parse_grok_output(grok_envelope([broken]))
        with self.assertRaises(ClaudeOutputError):
            parse_reviewer_output(_claude_style_envelope([broken]))

    def test_both_providers_accept_the_same_good_finding(self) -> None:
        good = grok_finding()
        grok_output = parse_grok_output(grok_envelope([good]))
        claude_output = parse_reviewer_output(_claude_style_envelope([good]))
        self.assertEqual(grok_output, claude_output)


if __name__ == "__main__":
    unittest.main()
