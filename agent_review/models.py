from dataclasses import asdict, dataclass, field
from enum import StrEnum


class ReviewMode(StrEnum):
    QUICK = "quick"
    MILESTONE = "milestone"
    DEEP = "deep"


class ReviewerBackend(StrEnum):
    CLAUDE = "claude"
    GROK = "grok"


class Severity(StrEnum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class Verdict(StrEnum):
    VALID = "VALID"
    PARTIALLY_VALID = "PARTIALLY_VALID"
    INVALID = "INVALID"


@dataclass(frozen=True)
class Finding:
    id: str
    severity: Severity
    title: str
    path: str
    location: str | None
    category: str
    evidence: str
    explanation: str
    suggested_direction: str | None = None


@dataclass(frozen=True)
class ReviewerOutput:
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class DroppedPath:
    path: str
    reason: str


@dataclass(frozen=True)
class CoverageReport:
    requested_paths: tuple[str, ...]
    reviewed_paths: tuple[str, ...]
    dropped: tuple[DroppedPath, ...]


@dataclass
class Verification:
    verdict: Verdict | None = None
    evidence: str = ""
    reasoning: str = ""
    action: str = ""


@dataclass
class FindingRecord:
    finding: Finding
    verification: Verification = field(default_factory=Verification)


@dataclass
class ReviewRun:
    schema_version: int
    run_id: str
    mode: ReviewMode
    reviewer: str
    review_range: str
    context: tuple[str, ...]
    coverage: CoverageReport
    findings: list[FindingRecord]
    validation_commands: list[str] = field(default_factory=list)
    validation_result: str = "PENDING"

    def to_dict(self) -> dict[str, object]:
        return asdict(self)
