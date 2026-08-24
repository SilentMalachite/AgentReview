"""Provider-neutral reviewer finding contract shared by all backends."""

from __future__ import annotations

from collections.abc import Callable
import json
import re

from agent_review.models import Finding, Severity
from agent_review.path_validation import is_canonical_finding_path


CATEGORIES = frozenset(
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
SEVERITIES = frozenset(severity.value for severity in Severity)
FINDING_KEYS = frozenset(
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
)
FINDING_ID = re.compile(r"AR-[0-9]{3}\Z")
_WINDOWS_DRIVE = re.compile(r"[A-Za-z]:")


class _DuplicateJSONKey(ValueError):
    pass


class _InvalidJSONConstant(ValueError):
    pass


def _reject_json_constant(value: str) -> object:
    raise _InvalidJSONConstant(value)


def strict_json_loads(value: str) -> tuple[bool, object]:
    """Parse JSON, rejecting duplicate keys and non-standard constants."""

    def reject_duplicate_keys(
        pairs: list[tuple[str, object]],
    ) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in pairs:
            if key in result:
                raise _DuplicateJSONKey(key)
            result[key] = item
        return result

    try:
        parsed = json.loads(
            value,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except ValueError:
        # Malformed, duplicate, non-finite, and oversized-integer JSON is invalid.
        return False, None
    except RecursionError:
        # Excessively deep JSON nesting is invalid.
        return False, None
    return True, parsed


def strict_utf8_encode(value: str) -> tuple[bool, bytes]:
    try:
        encoded = value.encode("utf-8", errors="strict")
    except (UnicodeEncodeError, AttributeError):
        return False, b""
    return True, encoded


def strict_utf8_decode(value: bytes) -> tuple[bool, str]:
    try:
        decoded = value.decode("utf-8", errors="strict")
    except (UnicodeDecodeError, AttributeError):
        return False, ""
    return True, decoded


def validate_findings(
    raw_findings: object, *, error: Callable[[str], Exception]
) -> tuple[Finding, ...]:
    """Validate provider-neutral findings, raising error(message) on any defect."""

    if type(raw_findings) is not list:
        raise error("findings must be an array")

    seen_ids: set[str] = set()
    findings: list[Finding] = []
    for index, raw_finding in enumerate(raw_findings):
        if type(raw_finding) is not dict:
            raise error(f"finding {index} must be an object")
        if set(raw_finding) != FINDING_KEYS:
            raise error(f"finding {index} has missing or extra fields")

        identifier = _required_string(raw_finding, "id", index, error)
        if FINDING_ID.fullmatch(identifier) is None:
            raise error(f"finding {index} has an invalid id")
        if identifier in seen_ids:
            raise error(f"finding {index} duplicates id {identifier}")
        seen_ids.add(identifier)

        severity_text = _required_string(raw_finding, "severity", index, error)
        if severity_text not in SEVERITIES:
            raise error(f"finding {index} has an unknown severity")
        severity = Severity(severity_text)
        category = _required_string(raw_finding, "category", index, error)
        if category not in CATEGORIES:
            raise error(f"finding {index} has an unknown category")
        path = _required_string(raw_finding, "path", index, error)
        _validate_relative_path(path, index, error)

        findings.append(
            Finding(
                id=identifier,
                severity=severity,
                title=_required_string(raw_finding, "title", index, error),
                path=path,
                location=_nullable_nonempty_string(
                    raw_finding, "location", index, error
                ),
                category=category,
                evidence=_required_string(raw_finding, "evidence", index, error),
                explanation=_required_string(
                    raw_finding, "explanation", index, error
                ),
                suggested_direction=_nullable_nonempty_string(
                    raw_finding, "suggested_direction", index, error
                ),
            )
        )
    return tuple(findings)


def _required_string(
    value: dict[str, object],
    key: str,
    index: int,
    error: Callable[[str], Exception],
) -> str:
    candidate = value[key]
    if type(candidate) is not str or not candidate.strip():
        raise error(f"finding {index} field {key} must be a non-empty string")
    return candidate


def _nullable_nonempty_string(
    value: dict[str, object],
    key: str,
    index: int,
    error: Callable[[str], Exception],
) -> str | None:
    candidate = value[key]
    if candidate is None:
        return None
    if type(candidate) is not str or not candidate.strip():
        raise error(
            f"finding {index} field {key} must be null or a non-empty string"
        )
    return candidate


def _validate_relative_path(
    value: str, index: int, error: Callable[[str], Exception]
) -> None:
    if is_canonical_finding_path(value):
        return
    if (
        "\\" in value
        or "\x00" in value
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
        or value.startswith("/")
        or _WINDOWS_DRIVE.match(value)
    ):
        raise error(f"finding {index} path must be relative POSIX")
    raise error(f"finding {index} path must be canonical and cannot traverse")
