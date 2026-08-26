from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import errno
import inspect
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import stat
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - v0.1 is exercised on POSIX.
    fcntl = None  # type: ignore[assignment]

from .models import (
    CoverageReport,
    DroppedPath,
    Finding,
    FindingRecord,
    ReviewMode,
    ReviewRun,
    Severity,
    Verdict,
    Verification,
)
from .path_validation import is_canonical_finding_path


ARTIFACT_SCHEMA_VERSION = 2
_SUPPORTED_SCHEMA_VERSIONS = frozenset({1, ARTIFACT_SCHEMA_VERSION})
UNRECORDED_COVERAGE = CoverageReport(
    requested_paths=(), reviewed_paths=(), dropped=()
)
ARTIFACT_TYPE = "agent-review"
_VALID_STATUSES = frozenset({"OPEN", "COMPLETE"})
_VALID_VALIDATION_RESULTS = frozenset({"PENDING", "PASS", "FAIL"})
_VALID_CATEGORIES = frozenset(
    {
        "correctness",
        "security",
        "spec-compliance",
        "architecture",
        "regression",
        "edge-case",
        "testing",
        "maintainability",
    }
)
_VALID_DROP_REASONS = frozenset(
    {
        "sensitive",
        "rename-taint",
        "gitignored",
        "execution-config",
        "project-instruction",
        "unsupported",
        "excluded",
    }
)
_CREATE_RETRIES = 16
_FINDING_ID_PATTERN = re.compile(r"AR-[0-9]{3}", flags=re.ASCII)
_UNSUPPORTED_DIRECTORY_FSYNC_ERRNOS = frozenset(
    value
    for value in (
        errno.EINVAL,
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
    )
    if value is not None
)


class ArtifactError(RuntimeError):
    """Base class for artifact errors safe to show to a user."""


class ArtifactSafetyError(ArtifactError):
    """The selected artifact path cannot be accessed without following links."""


class ArtifactDurabilityError(ArtifactSafetyError):
    """An artifact write completed without a confirmed directory sync."""

    def __init__(self, message: str, *, json_path: Path | None = None) -> None:
        self.json_path = json_path
        super().__init__(message)


class ArtifactExistsError(ArtifactError):
    """An artifact file already exists."""


class ArtifactFormatError(ArtifactError):
    """The JSON source of truth is malformed or unsupported."""


class ArtifactRenderError(ArtifactError):
    """JSON was authoritative, but its derived Markdown could not be updated."""

    def __init__(self, json_path: Path) -> None:
        self.json_path = json_path
        super().__init__(f"Markdown artifact could not be synchronized with {json_path}")


class ArtifactConflictError(ArtifactError):
    """An update was based on a stale artifact generation."""


class ArtifactCompleteError(ArtifactError):
    """A completed artifact cannot be changed."""


class UnknownFindingError(ArtifactError):
    pass


class AlreadyVerifiedError(ArtifactError):
    pass


class VerificationIncompleteError(ArtifactError):
    pass


class InvalidVerdictError(ArtifactError):
    pass


class InvalidActionError(ArtifactError):
    pass


class PendingVerificationError(ArtifactError):
    pass


class InvalidValidationError(ArtifactError):
    pass


class ValidationFailedError(ArtifactError):
    """Validation failed and completion was intentionally withheld."""


@dataclass(frozen=True)
class ArtifactPaths:
    json_path: Path
    markdown_path: Path


@dataclass(frozen=True)
class ArtifactState:
    run: ReviewRun
    generation: int
    status: str


def _require_artifact_capabilities() -> None:
    unavailable = False
    if os.name != "posix":
        unavailable = True
    if (
        fcntl is None
        or not callable(getattr(fcntl, "flock", None))
        or type(getattr(fcntl, "LOCK_EX", None)) is not int
        or type(getattr(fcntl, "LOCK_UN", None)) is not int
    ):
        unavailable = True

    for name in ("O_RDONLY", "O_WRONLY", "O_CREAT", "O_EXCL"):
        if type(getattr(os, name, None)) is not int:
            unavailable = True
    for name in ("O_NOFOLLOW", "O_DIRECTORY"):
        value = getattr(os, name, None)
        if type(value) is not int or value == 0:
            unavailable = True

    primitives = (
        os.open,
        os.mkdir,
        os.unlink,
        os.stat,
        os.lstat,
        os.replace,
        os.fsync,
        os.fdopen,
        os.fstat,
        os.read,
        os.close,
    )
    if not all(callable(primitive) for primitive in primitives):
        unavailable = True

    supports_dir_fd = getattr(os, "supports_dir_fd", frozenset())
    if not isinstance(supports_dir_fd, (set, frozenset)) or not all(
        operation in supports_dir_fd
        for operation in (os.open, os.mkdir, os.unlink, os.stat)
    ):
        unavailable = True
    supports_follow_symlinks = getattr(
        os, "supports_follow_symlinks", frozenset()
    )
    if not isinstance(
        supports_follow_symlinks, (set, frozenset)
    ) or os.stat not in supports_follow_symlinks:
        unavailable = True

    replace_signature_unavailable = False
    try:
        replace_parameters = inspect.signature(os.replace).parameters
    except (TypeError, ValueError):
        replace_signature_unavailable = True
        replace_parameters = {}
    if replace_signature_unavailable or not {
        "src_dir_fd",
        "dst_dir_fd",
    }.issubset(replace_parameters):
        unavailable = True

    if unavailable:
        raise ArtifactSafetyError(
            "required artifact safety capabilities are unavailable"
        )


def _safe_inline(value: str | None) -> str:
    if value is None:
        return "N/A"
    escaped: list[str] = []
    controls = {"\n": r"\n", "\r": r"\r", "\t": r"\t"}
    markdown_punctuation = frozenset("\\`*[]<>")
    for character in value:
        if character in controls:
            escaped.append(controls[character])
        elif (
            0xD800 <= ord(character) <= 0xDFFF
            or ord(character) < 0x20
            or 0x7F <= ord(character) <= 0x9F
        ):
            escaped.append(f"\\u{ord(character):04x}")
        elif character in markdown_punctuation:
            escaped.append("\\" + character)
        else:
            escaped.append(character)
    return "".join(escaped)


def render_markdown(state: ArtifactState) -> str:
    """Derive deterministic, structurally injection-resistant Markdown."""

    run = state.run
    lines = [
        "# AgentReview Result",
        "",
        f"Artifact type: {ARTIFACT_TYPE}",
        f"Run ID: {_safe_inline(run.run_id)}",
        f"State generation: {state.generation}",
        f"Status: {state.status}",
        f"Mode: {_safe_inline(run.mode.value)}",
        f"Reviewer: {_safe_inline(run.reviewer)}",
        f"Review range: {_safe_inline(run.review_range)}",
        "Context: "
        + (
            ", ".join(_safe_inline(item) for item in run.context)
            if run.context
            else "(none)"
        ),
        "",
        "## Coverage",
    ]
    if run.coverage == UNRECORDED_COVERAGE:
        lines.append("Coverage was not recorded for this run.")
    else:
        lines.extend(
            (
                "Requested paths: "
                + (
                    ", ".join(
                        _safe_inline(item)
                        for item in run.coverage.requested_paths
                    )
                    if run.coverage.requested_paths
                    else "(none)"
                ),
                "Reviewed paths: "
                + (
                    ", ".join(
                        _safe_inline(item)
                        for item in run.coverage.reviewed_paths
                    )
                    if run.coverage.reviewed_paths
                    else "(none)"
                ),
            )
        )
        if run.coverage.dropped:
            lines.extend(
                "Dropped path: "
                + _safe_inline(item.path)
                + " ("
                + _safe_inline(item.reason)
                + ")"
                for item in run.coverage.dropped
            )
        else:
            lines.append("Dropped paths: (none)")

    for record in run.findings:
        finding = record.finding
        verification = record.verification
        lines.extend(
            [
                "",
                f"## Finding {_safe_inline(finding.id)}",
                f"Severity: {_safe_inline(finding.severity.value)}",
                f"Title: {_safe_inline(finding.title)}",
                f"Category: {_safe_inline(finding.category)}",
                f"Path: {_safe_inline(finding.path)}",
                f"Location: {_safe_inline(finding.location)}",
                f"Reviewer evidence: {_safe_inline(finding.evidence)}",
                f"Reviewer assessment: {_safe_inline(finding.explanation)}",
                "Suggested direction: "
                + _safe_inline(finding.suggested_direction),
                "",
                "### Primary-agent verification",
                "Verdict: "
                + _safe_inline(
                    verification.verdict.value
                    if verification.verdict is not None
                    else "PENDING"
                ),
                f"Evidence: {_safe_inline(verification.evidence)}",
                f"Reasoning: {_safe_inline(verification.reasoning)}",
                f"Action: {_safe_inline(verification.action)}",
            ]
        )

    lines.extend(["", "## Validation", "Commands:"])
    if run.validation_commands:
        lines.extend(f"- {_safe_inline(command)}" for command in run.validation_commands)
    else:
        lines.append("(none)")
    lines.extend([f"Results: {_safe_inline(run.validation_result)}", ""])
    return "\n".join(lines)


def render_cli_markdown(paths: ArtifactPaths, state: ArtifactState) -> str:
    """Render the success summary as Markdown, mirroring the JSON stdout keys."""

    lines = [
        "",
        "## Artifact",
        f"JSON path: {_safe_inline(str(paths.json_path))}",
        f"Markdown path: {_safe_inline(str(paths.markdown_path))}",
        "",
    ]
    return render_markdown(state) + "\n".join(lines)


def record_verification(
    run: ReviewRun,
    finding_id: str,
    *,
    verdict: Verdict,
    evidence: str,
    reasoning: str,
    action: str,
) -> None:
    """Validate a verdict completely before mutating the selected finding."""

    record = next(
        (item for item in run.findings if item.finding.id == finding_id), None
    )
    if record is None:
        raise UnknownFindingError(finding_id)
    if record.verification.verdict is not None:
        raise AlreadyVerifiedError(finding_id)
    if not isinstance(verdict, Verdict):
        raise InvalidVerdictError("verdict must be VALID, PARTIALLY_VALID, or INVALID")
    if not all(
        isinstance(value, str) and bool(value.strip())
        for value in (evidence, reasoning, action)
    ):
        raise VerificationIncompleteError(finding_id)
    if verdict is Verdict.INVALID and action != "NO_CHANGE":
        raise InvalidActionError("INVALID findings require NO_CHANGE")

    record.verification = Verification(verdict, evidence, reasoning, action)


def finalize_run(
    run: ReviewRun,
    *,
    commands: list[str],
    result: str,
) -> str:
    """Record validation, returning COMPLETE only for a verified PASS."""

    pending = next(
        (
            record.finding.id
            for record in run.findings
            if record.verification.verdict is None
        ),
        None,
    )
    if pending is not None:
        raise PendingVerificationError(pending)
    if (
        not isinstance(commands, list)
        or not commands
        or any(not isinstance(command, str) or not command.strip() for command in commands)
    ):
        raise InvalidValidationError("at least one non-blank command is required")
    if result not in {"PASS", "FAIL"}:
        raise InvalidValidationError("validation result must be PASS or FAIL")

    run.validation_commands = list(commands)
    run.validation_result = result
    if result == "FAIL":
        raise ValidationFailedError("validation failed; artifact remains incomplete")
    return "COMPLETE"


class _DuplicateKey(ValueError):
    pass


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey(key)
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ArtifactFormatError(f"nonstandard JSON constant is not allowed: {value}")


def _expect_object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ArtifactFormatError(f"{name} must be an object")
    return value


def _expect_exact_keys(
    value: dict[str, Any], expected: frozenset[str], name: str
) -> None:
    if frozenset(value) != expected:
        raise ArtifactFormatError(f"{name} has an invalid shape")


def _non_blank_string(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ArtifactFormatError(f"{name} must be a non-blank string")
    return value


def _nullable_non_blank_string(value: object, name: str) -> str | None:
    if value is None:
        return None
    return _non_blank_string(value, name)


def _finding_id(value: object, name: str) -> str:
    finding_id = _non_blank_string(value, name)
    if _FINDING_ID_PATTERN.fullmatch(finding_id) is None:
        raise ArtifactFormatError(f"{name} is invalid")
    return finding_id


def _relative_path(value: object, name: str) -> str:
    path = _non_blank_string(value, name)
    posix = PurePosixPath(path)
    windows = PureWindowsPath(path)
    if (
        posix.is_absolute()
        or windows.is_absolute()
        or windows.drive
        or ".." in posix.parts
        or ".." in windows.parts
        or path in {".", ".."}
    ):
        raise ArtifactFormatError(f"{name} must be a repository-relative path")
    return path


def _repository_path(value: object, name: str) -> str:
    """Validate a repository-relative path produced by scope resolution.

    Unlike :func:`_finding_path` this accepts every POSIX-legal filename Git can
    report (backslashes, drive-like prefixes) and only rejects absolute paths and
    traversal.
    """

    path = _non_blank_string(value, name)
    if path.startswith("/") or any(
        component in {"", ".", ".."} for component in path.split("/")
    ):
        raise ArtifactFormatError(f"{name} must be a repository-relative path")
    return path


def _finding_path(value: object, name: str) -> str:
    path = _non_blank_string(value, name)
    if not is_canonical_finding_path(path):
        raise ArtifactFormatError(f"{name} must be a repository-relative path")
    return path


def _parse_verification(value: object, name: str) -> Verification:
    item = _expect_object(value, name)
    _expect_exact_keys(
        item, frozenset({"verdict", "evidence", "reasoning", "action"}), name
    )
    verdict_value = item["verdict"]
    evidence = item["evidence"]
    reasoning = item["reasoning"]
    action = item["action"]
    if verdict_value is None:
        if (evidence, reasoning, action) != ("", "", ""):
            raise ArtifactFormatError(f"{name} pending fields must be empty")
        return Verification()
    if not isinstance(verdict_value, str):
        raise ArtifactFormatError(f"{name}.verdict is invalid")
    try:
        verdict = Verdict(verdict_value)
    except ValueError as error:
        raise ArtifactFormatError(f"{name}.verdict is invalid") from error
    checked = tuple(
        _non_blank_string(field, f"{name}.{field_name}")
        for field_name, field in (
            ("evidence", evidence),
            ("reasoning", reasoning),
            ("action", action),
        )
    )
    if verdict is Verdict.INVALID and checked[2] != "NO_CHANGE":
        raise ArtifactFormatError(f"{name}.action is invalid for INVALID")
    return Verification(verdict, checked[0], checked[1], checked[2])


def _parse_finding_record(value: object, index: int) -> FindingRecord:
    name = f"run.findings[{index}]"
    record = _expect_object(value, name)
    _expect_exact_keys(record, frozenset({"finding", "verification"}), name)
    finding_value = _expect_object(record["finding"], f"{name}.finding")
    _expect_exact_keys(
        finding_value,
        frozenset(
            {
                "id",
                "severity",
                "title",
                "path",
                "location",
                "category",
                "evidence",
                "explanation",
                "suggested_direction",
            }
        ),
        f"{name}.finding",
    )
    severity_value = finding_value["severity"]
    if not isinstance(severity_value, str):
        raise ArtifactFormatError(f"{name}.finding.severity is invalid")
    try:
        severity = Severity(severity_value)
    except ValueError as error:
        raise ArtifactFormatError(f"{name}.finding.severity is invalid") from error
    category = _non_blank_string(
        finding_value["category"], f"{name}.finding.category"
    )
    if category not in _VALID_CATEGORIES:
        raise ArtifactFormatError(f"{name}.finding.category is invalid")
    finding = Finding(
        id=_finding_id(finding_value["id"], f"{name}.finding.id"),
        severity=severity,
        title=_non_blank_string(
            finding_value["title"], f"{name}.finding.title"
        ),
        path=_finding_path(finding_value["path"], f"{name}.finding.path"),
        location=_nullable_non_blank_string(
            finding_value["location"], f"{name}.finding.location"
        ),
        category=category,
        evidence=_non_blank_string(
            finding_value["evidence"], f"{name}.finding.evidence"
        ),
        explanation=_non_blank_string(
            finding_value["explanation"], f"{name}.finding.explanation"
        ),
        suggested_direction=_nullable_non_blank_string(
            finding_value["suggested_direction"],
            f"{name}.finding.suggested_direction",
        ),
    )
    return FindingRecord(
        finding=finding,
        verification=_parse_verification(record["verification"], f"{name}.verification"),
    )


def _parse_coverage(value: object) -> CoverageReport:
    coverage = _expect_object(value, "run.coverage")
    _expect_exact_keys(
        coverage,
        frozenset({"requested_paths", "reviewed_paths", "dropped"}),
        "run.coverage",
    )

    def parse_paths(field: str) -> tuple[str, ...]:
        raw_paths = coverage[field]
        if not isinstance(raw_paths, list):
            raise ArtifactFormatError(f"run.coverage.{field} must be an array")
        paths = tuple(
            _repository_path(item, f"run.coverage.{field}[{index}]")
            for index, item in enumerate(raw_paths)
        )
        if len(paths) != len(set(paths)):
            raise ArtifactFormatError(f"run.coverage.{field} contains duplicates")
        return paths

    requested_paths = parse_paths("requested_paths")
    reviewed_paths = parse_paths("reviewed_paths")
    raw_dropped = coverage["dropped"]
    if not isinstance(raw_dropped, list):
        raise ArtifactFormatError("run.coverage.dropped must be an array")
    dropped: list[DroppedPath] = []
    for index, raw_item in enumerate(raw_dropped):
        name = f"run.coverage.dropped[{index}]"
        item = _expect_object(raw_item, name)
        _expect_exact_keys(item, frozenset({"path", "reason"}), name)
        reason = _non_blank_string(item["reason"], f"{name}.reason")
        if reason not in _VALID_DROP_REASONS:
            raise ArtifactFormatError(f"{name}.reason is invalid")
        dropped.append(
            DroppedPath(
                path=_repository_path(item["path"], f"{name}.path"),
                reason=reason,
            )
        )

    dropped_paths = tuple(item.path for item in dropped)
    requested = set(requested_paths)
    reviewed = set(reviewed_paths)
    dropped_set = set(dropped_paths)
    recorded = bool(requested_paths or reviewed_paths or dropped_paths)
    if (
        (recorded and (not requested_paths or not reviewed_paths))
        or len(dropped_paths) != len(dropped_set)
        or reviewed & dropped_set
        or reviewed | dropped_set != requested
    ):
        raise ArtifactFormatError("run.coverage does not partition requested paths")
    return CoverageReport(requested_paths, reviewed_paths, tuple(dropped))


_RUN_KEYS_WITHOUT_COVERAGE = frozenset(
    {
        "schema_version",
        "run_id",
        "mode",
        "reviewer",
        "review_range",
        "context",
        "findings",
        "validation_commands",
        "validation_result",
    }
)
_RUN_KEYS_BY_SCHEMA_VERSION = {
    1: _RUN_KEYS_WITHOUT_COVERAGE,
    2: _RUN_KEYS_WITHOUT_COVERAGE | {"coverage"},
}
def _parse_run(value: object, schema_version: int) -> ReviewRun:
    run = _expect_object(value, "run")
    _expect_exact_keys(
        run,
        _RUN_KEYS_BY_SCHEMA_VERSION[schema_version],
        "run",
    )
    if type(run["schema_version"]) is not int or run["schema_version"] != schema_version:
        raise ArtifactFormatError("run.schema_version is unsupported")
    mode_value = run["mode"]
    if not isinstance(mode_value, str):
        raise ArtifactFormatError("run.mode is invalid")
    try:
        mode = ReviewMode(mode_value)
    except ValueError as error:
        raise ArtifactFormatError("run.mode is invalid") from error
    context_value = run["context"]
    if not isinstance(context_value, list):
        raise ArtifactFormatError("run.context must be an array")
    context = tuple(
        _relative_path(item, f"run.context[{index}]")
        for index, item in enumerate(context_value)
    )
    findings_value = run["findings"]
    if not isinstance(findings_value, list):
        raise ArtifactFormatError("run.findings must be an array")
    findings = [
        _parse_finding_record(item, index)
        for index, item in enumerate(findings_value)
    ]
    ids = [record.finding.id for record in findings]
    if len(ids) != len(set(ids)):
        raise ArtifactFormatError("run.findings contains duplicate IDs")
    commands_value = run["validation_commands"]
    if not isinstance(commands_value, list):
        raise ArtifactFormatError("run.validation_commands must be an array")
    commands = [
        _non_blank_string(command, f"run.validation_commands[{index}]")
        for index, command in enumerate(commands_value)
    ]
    result = run["validation_result"]
    if not isinstance(result, str) or result not in _VALID_VALIDATION_RESULTS:
        raise ArtifactFormatError("run.validation_result is invalid")
    if result == "PENDING" and commands:
        raise ArtifactFormatError("pending validation cannot contain commands")
    if result in {"PASS", "FAIL"} and not commands:
        raise ArtifactFormatError("completed validation requires commands")
    coverage = (
        _parse_coverage(run["coverage"])
        if "coverage" in run
        else UNRECORDED_COVERAGE
    )
    return ReviewRun(
        schema_version=ARTIFACT_SCHEMA_VERSION,
        run_id=_non_blank_string(run["run_id"], "run.run_id"),
        mode=mode,
        reviewer=_non_blank_string(run["reviewer"], "run.reviewer"),
        review_range=_non_blank_string(run["review_range"], "run.review_range"),
        context=context,
        coverage=coverage,
        findings=findings,
        validation_commands=commands,
        validation_result=result,
    )


def _state_from_payload(value: object) -> ArtifactState:
    payload = _expect_object(value, "artifact")
    _expect_exact_keys(
        payload,
        frozenset(
            {
                "artifact_type",
                "schema_version",
                "generation",
                "status",
                "run",
            }
        ),
        "artifact",
    )
    if payload["artifact_type"] != ARTIFACT_TYPE:
        raise ArtifactFormatError("artifact type is unsupported")
    schema_version = payload["schema_version"]
    if (
        type(schema_version) is not int
        or schema_version not in _SUPPORTED_SCHEMA_VERSIONS
    ):
        raise ArtifactFormatError("artifact schema version is unsupported")
    generation = payload["generation"]
    if type(generation) is not int or generation < 1:
        raise ArtifactFormatError("artifact generation is invalid")
    status = payload["status"]
    if not isinstance(status, str) or status not in _VALID_STATUSES:
        raise ArtifactFormatError("artifact status is invalid")
    run = _parse_run(payload["run"], schema_version)
    all_verified = all(
        record.verification.verdict is not None for record in run.findings
    )
    if status == "COMPLETE" and (
        run.validation_result != "PASS" or not all_verified
    ):
        raise ArtifactFormatError("complete artifact has unfinished gates")
    if run.validation_result in {"PASS", "FAIL"} and not all_verified:
        raise ArtifactFormatError("validation cannot precede finding verification")
    if status == "OPEN" and run.validation_result == "PASS":
        raise ArtifactFormatError("passing artifact must be complete")
    return ArtifactState(run=run, generation=generation, status=status)


def _state_payload(state: ArtifactState) -> dict[str, object]:
    return {
        "artifact_type": ARTIFACT_TYPE,
        "schema_version": ARTIFACT_SCHEMA_VERSION,
        "generation": state.generation,
        "status": state.status,
        "run": state.run.to_dict(),
    }


def _serialize_state(state: ArtifactState) -> bytes:
    # Round-trip through the strict loader before committing any caller-built model.
    payload = _state_payload(state)
    _state_from_payload(json.loads(json.dumps(payload)))
    return (
        json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _parse_state(data: bytes) -> ArtifactState:
    try:
        text = data.decode("utf-8")
        payload = json.loads(
            text,
            object_pairs_hook=_object_without_duplicates,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, _DuplicateKey) as error:
        raise ArtifactFormatError("artifact JSON is malformed") from error
    return _state_from_payload(payload)


def _markdown_matches(markdown: str, state: ArtifactState) -> bool:
    return markdown == render_markdown(state)


class ArtifactStore:
    """Persist JSON state and keep its human-readable Markdown projection current."""

    def __init__(self, repository_root: Path, output_dir: Path | None = None) -> None:
        _require_artifact_capabilities()
        self._root = Path(os.path.abspath(repository_root))
        if output_dir is None:
            self._output = self._root / ".agent-review" / "reviews"
        elif output_dir.is_absolute():
            self._output = Path(os.path.abspath(output_dir))
        else:
            self._output = Path(os.path.abspath(self._root / output_dir))
        try:
            self._output.relative_to(self._root)
        except ValueError as error:
            raise ArtifactSafetyError("artifact output must remain inside the repository") from error

    def create(self, run: ReviewRun, *, basename: str | None = None) -> ArtifactPaths:
        self._ensure_output_directory()
        explicit = basename is not None
        attempts = 1 if explicit else _CREATE_RETRIES
        for _ in range(attempts):
            selected = basename if basename is not None else self._default_basename(run)
            self._validate_basename(selected)
            paths = self._paths_for_basename(selected)
            state = ArtifactState(run=run, generation=1, status="OPEN")
            json_data = _serialize_state(state)
            try:
                self._create_pair(paths, json_data, state)
            except ArtifactExistsError:
                if explicit:
                    raise
                continue
            except ArtifactDurabilityError as error:
                error.json_path = paths.json_path
                raise
            return paths
        raise ArtifactExistsError("could not allocate a unique artifact name")

    def load(self, json_path: Path | ArtifactPaths) -> ArtifactState:
        paths = self._coerce_paths(json_path)
        with self._exclusive_output_lock():
            state = self._read_state(paths)
            try:
                markdown = self._read_optional(paths.markdown_path)
                if markdown is None or not _markdown_matches(markdown, state):
                    self._commit_markdown(paths, state)
            except ArtifactRenderError:
                raise
            except Exception as error:
                raise ArtifactRenderError(paths.json_path) from error
            return state

    def save(
        self,
        paths: Path | ArtifactPaths,
        state: ArtifactState,
        *,
        expected_generation: int,
    ) -> ArtifactState:
        if state.generation != expected_generation:
            raise ArtifactConflictError("state generation does not match update base")
        return self._commit_update(
            self._coerce_paths(paths),
            state.run,
            status=state.status,
            expected_generation=expected_generation,
        )

    def record(
        self,
        paths: Path | ArtifactPaths,
        finding_id: str,
        *,
        verdict: Verdict,
        evidence: str,
        reasoning: str,
        action: str,
        expected_generation: int | None = None,
    ) -> ArtifactState:
        selected = self._coerce_paths(paths)
        state = self.load(selected)
        if state.status == "COMPLETE":
            raise ArtifactCompleteError("completed artifacts cannot be changed")
        self._check_expected(state, expected_generation)
        run = _clone_run(state.run)
        record_verification(
            run,
            finding_id,
            verdict=verdict,
            evidence=evidence,
            reasoning=reasoning,
            action=action,
        )
        return self._commit_update(
            selected,
            run,
            status="OPEN",
            expected_generation=state.generation,
        )

    def finalize(
        self,
        paths: Path | ArtifactPaths,
        *,
        commands: list[str],
        result: str,
        expected_generation: int | None = None,
    ) -> ArtifactState:
        selected = self._coerce_paths(paths)
        state = self.load(selected)
        if state.status == "COMPLETE":
            raise ArtifactCompleteError("artifact is already complete")
        self._check_expected(state, expected_generation)
        run = _clone_run(state.run)
        validation_failed = False
        try:
            status = finalize_run(run, commands=commands, result=result)
        except ValidationFailedError:
            validation_failed = True
            status = "OPEN"
        committed = self._commit_update(
            selected,
            run,
            status=status,
            expected_generation=state.generation,
        )
        if validation_failed:
            raise ValidationFailedError(
                "validation failed; failure was recorded and artifact remains incomplete"
            )
        return committed

    @staticmethod
    def _check_expected(state: ArtifactState, expected: int | None) -> None:
        if expected is not None and state.generation != expected:
            raise ArtifactConflictError("artifact was updated by another operation")

    def _default_basename(self, run: ReviewRun) -> str:
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        return f"{timestamp}-{run.mode.value}-{secrets.token_hex(4)}"

    @staticmethod
    def _validate_basename(basename: str) -> None:
        if (
            not isinstance(basename, str)
            or not basename
            or basename in {".", ".."}
            or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for character in basename)
            or basename.endswith((".json", ".md"))
        ):
            raise ArtifactSafetyError("artifact basename is invalid")

    def _paths_for_basename(self, basename: str) -> ArtifactPaths:
        return ArtifactPaths(
            json_path=self._output / f"{basename}.json",
            markdown_path=self._output / f"{basename}.md",
        )

    def _ensure_output_directory(self) -> None:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            descriptor = os.open(self._root, flags)
        except OSError as error:
            raise ArtifactSafetyError("repository root must be a real directory") from error
        try:
            for component in self._output.relative_to(self._root).parts:
                child: int | None = None
                try:
                    child = os.open(component, flags, dir_fd=descriptor)
                except FileNotFoundError:
                    try:
                        os.mkdir(component, 0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                except OSError as error:
                    raise ArtifactSafetyError(
                        "artifact output path must not contain links"
                    ) from error
                if child is None:
                    try:
                        child = os.open(component, flags, dir_fd=descriptor)
                    except OSError as error:
                        raise ArtifactSafetyError(
                            "artifact output path must not contain links"
                        ) from error
                try:
                    self._fsync_directory(descriptor)
                except BaseException:
                    os.close(child)
                    raise
                os.close(descriptor)
                descriptor = child
        finally:
            os.close(descriptor)

    def _open_output_directory(self) -> int:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            descriptor = os.open(self._root, flags)
        except OSError as error:
            raise ArtifactSafetyError("repository root must be a real directory") from error
        try:
            for component in self._output.relative_to(self._root).parts:
                child = os.open(component, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            return descriptor
        except OSError as error:
            os.close(descriptor)
            raise ArtifactSafetyError("artifact output directory is unsafe") from error

    def _create_pair(
        self, paths: ArtifactPaths, json_data: bytes, state: ArtifactState
    ) -> None:
        with self._exclusive_output_lock():
            self._create_pair_locked(paths, json_data, state)

    def _create_pair_locked(
        self, paths: ArtifactPaths, json_data: bytes, state: ArtifactState
    ) -> None:
        directory = self._open_output_directory()
        try:
            self._write_exclusive(directory, paths.json_path.name, json_data)
            markdown_failed = False
            try:
                markdown_data = render_markdown(state).encode("utf-8")
            except Exception:
                markdown_failed = True
            else:
                try:
                    self._write_exclusive(
                        directory, paths.markdown_path.name, markdown_data
                    )
                except ArtifactExistsError:
                    try:
                        os.unlink(paths.json_path.name, dir_fd=directory)
                    except OSError as error:
                        raise ArtifactSafetyError(
                            "artifact collision cleanup failed safely"
                        ) from error
                    self._fsync_directory(directory)
                    raise
                except Exception:
                    markdown_failed = True

            if markdown_failed:
                durability_failure: ArtifactDurabilityError | None = None
                try:
                    self._fsync_directory(directory)
                except ArtifactDurabilityError as error:
                    error.json_path = paths.json_path
                    durability_failure = error
                if durability_failure is not None:
                    raise ArtifactRenderError(paths.json_path) from durability_failure
                raise ArtifactRenderError(paths.json_path)

            self._fsync_directory(directory)
        finally:
            os.close(directory)

    @staticmethod
    def _write_exclusive(directory: int, name: str, data: bytes) -> None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        try:
            descriptor = os.open(name, flags, 0o600, dir_fd=directory)
        except FileExistsError as error:
            raise ArtifactExistsError(f"artifact already exists: {name}") from error
        try:
            with os.fdopen(descriptor, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        except BaseException:
            os.close(descriptor)
            try:
                os.unlink(name, dir_fd=directory)
            except OSError:
                pass
            raise
        else:
            os.close(descriptor)

    def _coerce_paths(self, value: Path | ArtifactPaths) -> ArtifactPaths:
        if isinstance(value, ArtifactPaths):
            json_path = value.json_path
            markdown_path = value.markdown_path
        else:
            json_path = Path(value)
            if json_path.suffix != ".json":
                raise ArtifactSafetyError("artifact source must use a .json suffix")
            markdown_path = json_path.with_suffix(".md")
        if not json_path.is_absolute():
            json_path = self._root / json_path
        if not markdown_path.is_absolute():
            markdown_path = self._root / markdown_path
        json_path = Path(os.path.abspath(json_path))
        markdown_path = Path(os.path.abspath(markdown_path))
        if (
            json_path.parent != self._output
            or markdown_path.parent != self._output
            or json_path.stem != markdown_path.stem
            or json_path.suffix != ".json"
            or markdown_path.suffix != ".md"
        ):
            raise ArtifactSafetyError("artifact paths do not identify one safe pair")
        self._ensure_output_directory()
        return ArtifactPaths(json_path, markdown_path)

    def _read_state(self, paths: ArtifactPaths) -> ArtifactState:
        return _parse_state(self._read_required(paths.json_path))

    def _read_required(self, path: Path) -> bytes:
        directory = self._open_output_directory()
        flags = os.O_RDONLY | os.O_NOFOLLOW
        try:
            descriptor = os.open(path.name, flags, dir_fd=directory)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode):
                    raise ArtifactSafetyError("artifact source must be a regular file")
                chunks: list[bytes] = []
                while True:
                    chunk = os.read(descriptor, 65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                return b"".join(chunks)
            finally:
                os.close(descriptor)
        except OSError as error:
            raise ArtifactSafetyError("artifact source cannot be read safely") from error
        finally:
            os.close(directory)

    def _read_optional(self, path: Path) -> str | None:
        try:
            return self._read_required(path).decode("utf-8")
        except ArtifactSafetyError as error:
            if not path.exists() and not path.is_symlink():
                return None
            raise error
        except UnicodeDecodeError:
            return ""

    def _commit_update(
        self,
        paths: ArtifactPaths,
        run: ReviewRun,
        *,
        status: str,
        expected_generation: int,
    ) -> ArtifactState:
        with self._exclusive_output_lock():
            current = self._read_state(paths)
            if current.generation != expected_generation:
                raise ArtifactConflictError("artifact was updated by another operation")
            next_state = ArtifactState(
                run=run,
                generation=expected_generation + 1,
                status=status,
            )
            data = _serialize_state(next_state)
            self._write_atomic(paths.json_path, data)
            try:
                self._commit_markdown(paths, next_state)
            except ArtifactRenderError:
                raise
            except Exception as error:
                raise ArtifactRenderError(paths.json_path) from error
            return next_state

    def _commit_markdown(self, paths: ArtifactPaths, state: ArtifactState) -> None:
        try:
            data = render_markdown(state).encode("utf-8")
            self._write_atomic(paths.markdown_path, data)
        except ArtifactSafetyError:
            raise
        except Exception as error:
            raise ArtifactRenderError(paths.json_path) from error

    def _write_atomic(self, target: Path, data: bytes) -> None:
        directory = self._open_output_directory()
        temporary_name = f".{target.name}.{secrets.token_hex(8)}.tmp"
        created = False
        try:
            try:
                info = os.stat(target.name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                info = None
            if info is not None and not stat.S_ISREG(info.st_mode):
                raise ArtifactSafetyError("artifact target must be a regular file")
            self._write_exclusive(directory, temporary_name, data)
            created = True
            os.replace(
                temporary_name,
                target.name,
                src_dir_fd=directory,
                dst_dir_fd=directory,
            )
            created = False
            self._fsync_directory(directory)
        finally:
            if created:
                try:
                    os.unlink(temporary_name, dir_fd=directory)
                except OSError:
                    pass
            os.close(directory)

    @staticmethod
    def _fsync_directory(descriptor: int) -> None:
        durability_failed = False
        try:
            os.fsync(descriptor)
        except OSError as error:
            if error.errno in _UNSUPPORTED_DIRECTORY_FSYNC_ERRNOS:
                return
            durability_failed = True
        if durability_failed:
            raise ArtifactDurabilityError(
                "artifact directory durability could not be confirmed"
            )

    @contextmanager
    def _exclusive_output_lock(self) -> Iterator[None]:
        descriptor = self._open_output_directory()
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)  # type: ignore[union-attr]
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)  # type: ignore[union-attr]
            os.close(descriptor)


def _clone_run(run: ReviewRun) -> ReviewRun:
    state = ArtifactState(run=run, generation=1, status="OPEN")
    payload = json.loads(json.dumps(_state_payload(state)))
    return _state_from_payload(payload).run
