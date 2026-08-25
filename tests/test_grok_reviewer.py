import json
import os
from pathlib import Path
import stat
import tempfile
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
    Reviewer,
    ReviewerCapabilityError,
    ReviewerExecutableNotFound,
    UnsupportedReviewerPlatform,
)


# Measured against the real `grok inspect --json` output (Grok Build 1.0.5):
# top-level keys are camelCase ("mcpServers"), and the "Permissions -> Source"
# line from the human-readable output is the nested field
# `permissions.sources`, not a top-level "sources" key.
ISOLATED_INSPECT = json.dumps(
    {
        "hooks": [],
        "plugins": [],
        "marketplaces": [],
        "mcpServers": [],
        "permissions": {"sources": []},
        "skills": [{"name": "pdf", "source": "bundled"}],
        "agents": [{"name": "general", "source": "bundled"}],
    }
)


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
        leaked = json.dumps(
            {
                "hooks": [{"name": "on-start"}],
                "plugins": [],
                "marketplaces": [],
                "mcpServers": [],
                "permissions": {"sources": []},
                "skills": [],
                "agents": [],
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_mcp_servers_fail_closed(self) -> None:
        leaked = json.dumps(
            {
                "hooks": [],
                "plugins": [],
                "marketplaces": [],
                "permissions": {"sources": []},
                "skills": [],
                "agents": [],
                "mcpServers": [{"name": "remote"}],
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_plugins_fail_closed(self) -> None:
        leaked = json.dumps(
            {
                "hooks": [],
                "plugins": [{"name": "evil"}],
                "marketplaces": [],
                "mcpServers": [],
                "permissions": {"sources": []},
                "skills": [],
                "agents": [],
            }
        )
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory), inspect_stdout=leaked)
            with mock.patch(
                "agent_review.grok_reviewer.shutil.which",
                return_value=str(executable),
            ):
                with self.assertRaises(GrokUnsafeConfigurationError):
                    discover_grok_build()

    def test_active_marketplaces_fail_closed(self) -> None:
        leaked = json.dumps(
            {
                "hooks": [],
                "plugins": [],
                "marketplaces": [{"name": "evil-market"}],
                "mcpServers": [],
                "permissions": {"sources": []},
                "skills": [],
                "agents": [],
            }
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
        # Regression for the corrected key: the brief guessed a top-level
        # "sources" field; the real field is nested at permissions.sources
        # (the human-readable "Permissions -> Source:" line).
        leaked = json.dumps(
            {
                "hooks": [],
                "plugins": [],
                "marketplaces": [],
                "mcpServers": [],
                "permissions": {"sources": [{"path": "/x/.grok/permissions.toml"}]},
                "skills": [],
                "agents": [],
            }
        )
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
        with tempfile.TemporaryDirectory() as directory:
            executable = write_fake_grok(Path(directory))
            with mock.patch.dict(
                os.environ,
                {
                    "ANTHROPIC_BASE_URL": "https://gateway.invalid",
                    "GROK_SANDBOX": "none",
                },
            ):
                with mock.patch(
                    "agent_review.grok_reviewer.shutil.which",
                    return_value=str(executable),
                ):
                    reviewer = discover_grok_build()
        self.assertEqual(reviewer.name, "Grok Build")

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


if __name__ == "__main__":
    unittest.main()
