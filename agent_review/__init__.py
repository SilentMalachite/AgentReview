import sys

MINIMUM_PYTHON = (3, 11)

if sys.version_info < MINIMUM_PYTHON:
    raise RuntimeError(
        "agent-review requires Python "
        f"{MINIMUM_PYTHON[0]}.{MINIMUM_PYTHON[1]} or later "
        f"(found {sys.version_info.major}."
        f"{sys.version_info.minor}."
        f"{sys.version_info.micro})"
    )

from .models import ReviewMode, Severity, Verdict

__all__ = ["MINIMUM_PYTHON", "ReviewMode", "Severity", "Verdict"]
