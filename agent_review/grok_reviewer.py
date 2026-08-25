"""Fail-closed Grok Build reviewer invocation and output validation."""

from __future__ import annotations

from agent_review.reviewer import ReviewerCapabilityError


def discover_grok_build(executable: str = "grok", *, timeout: float = 10.0):
    """Resolve Grok Build and verify version, capabilities, and isolation."""
    raise ReviewerCapabilityError(
        "Grok Build reviewer is not implemented yet"
    )
