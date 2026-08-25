"""Fail-closed Grok Build reviewer invocation and output validation."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

from agent_review.reviewer import (
    ProcessDiagnostic,
    ReviewerAuthenticationError,
    ReviewerCapabilityError,
    ReviewerError,
    ReviewerExecutableNotFound,
    ReviewerInterruptedError,
    ReviewerInvocationError,
    ReviewerOutputError,
    UnsupportedReviewerPlatform,
    _HELP_OPTION,
    _positive_timeout,
    _run_probe,
)
from agent_review.reviewer_contract import strict_json_loads
from agent_review.models import ReviewerOutput


PROVIDER = "Grok Build"

# Measured against Grok Build 1.0.5 (5115b46bc909). Discovery fails closed when
# the installed CLI cannot prove every one of these.
GROK_REQUIRED_CAPABILITIES = (
    "--single",
    "--prompt-file",
    "--sandbox",
    "--permission-mode",
    "--output-format",
    "--json-schema",
    "--tools",
    "--disallowed-tools",
    "--no-subagents",
    "--disable-web-search",
    "--max-turns",
    "--rules",
    "--cwd",
)

# Never constructed by AgentReview. Asserted by tests over the built command.
GROK_FORBIDDEN_FLAGS = frozenset(
    {
        "--always-approve",
        "--yolo",
        "--no-plan",
        "--plugin-dir",
        "--worktree",
        "--worktree-ref",
        "--continue",
        "--resume",
        "--fork-session",
        "--restore-code",
        "--system-prompt-override",
        "--agent",
        "--agents",
        "--allow",
        "--allowedTools",
    }
)

# Grok has no --setting-sources equivalent. Isolation is proven, not assumed:
# these `grok inspect --json` fields must be empty under the isolated HOME.
#
# Measured against the real `grok inspect --json` (Grok Build 1.0.5) output,
# not the human-readable `grok inspect` text the brief's key names were
# guessed from:
#   - top-level keys are camelCase: "mcpServers", not "mcp_servers".
#   - there is no top-level "sources" key. The human-readable output's
#     "Permissions -> Source: (none)" line is the nested JSON field
#     `permissions.sources`, which stays empty in the isolated environment.
#     (`configSources.layers` was considered and rejected: it always contains
#     the GROK_HOME-pinned `~/.grok/config.toml` user layer, so requiring it
#     empty would make the preflight fail on every genuinely isolated run.)
# Dotted entries are resolved as a nested-dict path; a missing intermediate
# key or dict is treated the same as an absent field (skipped, not an error).
_MUST_BE_EMPTY = (
    "hooks",
    "plugins",
    "marketplaces",
    "mcpServers",
    "permissions.sources",
)

# Only these variables reach the Grok reviewer process. HOME and GROK_HOME are
# always set explicitly by grok_reviewer_environment().
_GROK_ENVIRONMENT_KEYS = frozenset(
    {
        "PATH",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "TERM",
        "TZ",
        "LANG",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "NODE_EXTRA_CA_CERTS",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
)


class GrokExecutableNotFound(ReviewerExecutableNotFound):
    """Grok Build could not be found on PATH."""


class GrokCapabilityError(ReviewerCapabilityError):
    """The installed Grok CLI cannot prove the required safety contract."""


class GrokUnsafeConfigurationError(GrokCapabilityError):
    """Grok discovered external configuration that AgentReview cannot neutralize."""


class GrokAuthenticationError(ReviewerAuthenticationError):
    """Grok Build authentication could not be established safely."""


class GrokInvocationError(ReviewerInvocationError):
    """Grok Build failed during reviewer invocation."""


class GrokInterruptedError(ReviewerInterruptedError, GrokInvocationError):
    """Grok Build was interrupted after its process group was cleaned up."""


class GrokOutputError(ReviewerOutputError):
    """Grok Build returned malformed or contract-invalid structured output."""


def default_grok_home() -> str:
    """Return the real Grok home that holds credentials."""
    override = os.environ.get("GROK_HOME")
    if override:
        return override
    return str(Path(os.path.expanduser("~")) / ".grok")


def grok_reviewer_environment(*, home: str, grok_home: str) -> dict[str, str]:
    """Build the minimal, credential-preserving, config-isolated environment.

    Measured on Grok Build 1.0.5: redirecting HOME alone drops every project
    instruction, skill, plugin, MCP server, and hook, but also drops
    authentication. Pinning GROK_HOME back to the real Grok home restores
    authentication while keeping the isolation.
    """

    environment = {
        key: value
        for key, value in os.environ.items()
        if key in _GROK_ENVIRONMENT_KEYS or key.startswith("LC_")
    }
    environment["HOME"] = home
    environment["GROK_HOME"] = grok_home
    return environment


def _isolated_home() -> tempfile.TemporaryDirectory[str]:
    """Create a private, empty HOME so Grok discovers no external config."""
    return tempfile.TemporaryDirectory(prefix="agent-review-grok-home-")


def _probe(
    executable: Path,
    arguments: list[str],
    *,
    timeout: float,
    stage: str,
    error_type: type[ReviewerError],
    home: str,
    grok_home: str,
) -> str:
    """Run one Grok probe under the isolated environment, failing closed."""
    result = _run_probe(
        [str(executable), *arguments],
        timeout=timeout,
        stage=stage,
        error_type=error_type,
        provider=PROVIDER,
        env=grok_reviewer_environment(home=home, grok_home=grok_home),
        interrupt_type=GrokInterruptedError,
    )
    return result.stdout


def discover_grok_build(
    executable: str = "grok", *, timeout: float = 10.0
) -> GrokBuildReviewer:
    """Resolve Grok Build and prove version, capabilities, and config isolation."""
    if os.name != "posix":
        raise UnsupportedReviewerPlatform(
            "Grok Build review requires POSIX process-group isolation"
        )
    probe_timeout = _positive_timeout(timeout)
    resolved = shutil.which(executable)
    if resolved is None:
        raise GrokExecutableNotFound("Grok Build executable was not found on PATH")
    executable_path = Path(resolved)
    grok_home = default_grok_home()

    with _isolated_home() as home:
        version = _probe(
            executable_path,
            ["--version"],
            timeout=probe_timeout,
            stage="version check",
            error_type=GrokCapabilityError,
            home=home,
            grok_home=grok_home,
        ).strip()
        if not version:
            raise GrokCapabilityError("Grok Build version check returned no version")

        help_text = _probe(
            executable_path,
            ["--help"],
            timeout=probe_timeout,
            stage="help check",
            error_type=GrokCapabilityError,
            home=home,
            grok_home=grok_home,
        )
        help_options = frozenset(_HELP_OPTION.findall(help_text))
        missing = [
            flag for flag in GROK_REQUIRED_CAPABILITIES if flag not in help_options
        ]
        if missing:
            raise GrokCapabilityError(
                "Grok Build cannot prove required safe capabilities: "
                + ", ".join(missing)
            )

        inspect_text = _probe(
            executable_path,
            ["inspect", "--json"],
            timeout=probe_timeout,
            stage="configuration isolation check",
            error_type=GrokUnsafeConfigurationError,
            home=home,
            grok_home=grok_home,
        )
        _require_isolated_configuration(inspect_text)

        # Usability probe. Measured on Grok Build 1.0.5: `grok models` exits 0
        # whether or not the user is authenticated, and there is no machine
        # readable equivalent of `claude auth status --json`. This probe can
        # therefore only prove that the CLI runs and lists at least one model
        # under the isolated environment. It does NOT verify token validity;
        # an expired or revoked credential surfaces at invocation time as a
        # fail-closed GrokInvocationError.
        models_text = _probe(
            executable_path,
            ["models"],
            timeout=probe_timeout,
            stage="usability check",
            error_type=GrokAuthenticationError,
            home=home,
            grok_home=grok_home,
        )
        if not models_text.strip():
            raise GrokAuthenticationError(
                "Grok Build usability check returned no model listing"
            )

    return GrokBuildReviewer(executable_path, version=version, grok_home=grok_home)


def _resolve_path(report: dict[str, object], path: str) -> object:
    """Resolve a possibly dotted key path in a JSON object.

    A missing key, or a non-dict encountered where a dict was expected, both
    resolve to None (treated the same as an absent field by the caller).
    """
    value: object = report
    for part in path.split("."):
        if type(value) is not dict:
            return None
        value = value.get(part)
    return value


def _require_isolated_configuration(inspect_text: str) -> None:
    """Prove, content-free, that no external config survived HOME isolation."""
    json_valid, report = strict_json_loads(inspect_text)
    if not json_valid or type(report) is not dict:
        raise GrokUnsafeConfigurationError(
            "Grok Build configuration report was not valid unambiguous JSON"
        )
    active: list[str] = []
    for path in _MUST_BE_EMPTY:
        value = _resolve_path(report, path)
        if value is None:
            continue
        if type(value) is not list:
            raise GrokUnsafeConfigurationError(
                f"Grok Build configuration report field {path} was not an array"
            )
        if value:
            active.append(f"{path}={len(value)}")
    if active:
        raise GrokUnsafeConfigurationError(
            "Grok Build discovered external configuration that cannot be "
            "neutralized: " + ", ".join(sorted(active))
        )


class GrokBuildReviewer:
    name = "Grok Build"

    def __init__(
        self,
        executable: Path,
        *,
        version: str = "unknown",
        grok_home: str | None = None,
    ) -> None:
        self._executable = Path(executable)
        self._version = version
        self._grok_home = grok_home if grok_home is not None else default_grok_home()

    @property
    def version(self) -> str:
        return self._version

    def review(self, *, cwd: Path, prompt: str, timeout: float) -> ReviewerOutput:
        raise NotImplementedError  # Task 8
