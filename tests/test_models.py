import unittest
from typing import get_type_hints

import agent_review.models as models

from agent_review.models import (
    Finding,
    FindingRecord,
    ReviewMode,
    ReviewRun,
    ReviewerOutput,
    Severity,
    Verdict,
    Verification,
)


class EnumContractTests(unittest.TestCase):
    def test_review_mode_values(self) -> None:
        self.assertEqual(
            [mode.value for mode in ReviewMode],
            ["quick", "milestone", "deep"],
        )

    def test_severity_values(self) -> None:
        self.assertEqual(
            [severity.value for severity in Severity],
            ["CRITICAL", "HIGH", "MEDIUM", "LOW"],
        )

    def test_verdict_values(self) -> None:
        self.assertEqual(
            [verdict.value for verdict in Verdict],
            ["VALID", "PARTIALLY_VALID", "INVALID"],
        )


def make_finding() -> Finding:
    return Finding(
        id="AR-001",
        severity=Severity.HIGH,
        title="Unsafe behavior",
        path="agent_review/cli.py",
        location=None,
        category="correctness",
        evidence="The command reports success without running a review.",
        explanation="A caller cannot distinguish an unimplemented workflow.",
    )


class DomainModelContractTests(unittest.TestCase):
    def test_finding_10_coverage_report_is_frozen_and_keeps_drop_reasons(self) -> None:
        self.assertTrue(hasattr(models, "DroppedPath"))
        self.assertTrue(hasattr(models, "CoverageReport"))
        dropped = models.DroppedPath("production.env", "sensitive")
        coverage = models.CoverageReport(
            requested_paths=("src/app.py", "production.env"),
            reviewed_paths=("src/app.py",),
            dropped=(dropped,),
        )

        self.assertEqual(coverage.dropped, (dropped,))
        with self.assertRaises((AttributeError, TypeError)):
            coverage.reviewed_paths = ()

    def test_finding_nullable_fields_have_exact_types_and_defaults(self) -> None:
        type_hints = get_type_hints(Finding)

        self.assertEqual(type_hints["location"], str | None)
        self.assertEqual(type_hints["suggested_direction"], str | None)
        finding = make_finding()
        self.assertIsNone(finding.location)
        self.assertIsNone(finding.suggested_direction)

    def test_reviewer_output_uses_finding_tuple(self) -> None:
        self.assertEqual(
            get_type_hints(ReviewerOutput)["findings"], tuple[Finding, ...]
        )
        output = ReviewerOutput(findings=(make_finding(),))

        self.assertIsInstance(output.findings, tuple)

    def test_verification_has_mutable_empty_defaults(self) -> None:
        self.assertEqual(
            get_type_hints(Verification)["verdict"], Verdict | None
        )
        verification = Verification()

        self.assertIsNone(verification.verdict)
        self.assertEqual(verification.evidence, "")
        self.assertEqual(verification.reasoning, "")
        self.assertEqual(verification.action, "")
        verification.verdict = Verdict.VALID
        verification.evidence = "Verified from source."
        self.assertEqual(verification.verdict, Verdict.VALID)
        self.assertEqual(verification.evidence, "Verified from source.")

    def test_finding_records_have_independent_mutable_verifications(self) -> None:
        first = FindingRecord(finding=make_finding())
        second = FindingRecord(finding=make_finding())

        self.assertIsNot(first.verification, second.verification)
        first.verification.verdict = Verdict.INVALID
        self.assertIsNone(second.verification.verdict)
        first.verification = Verification(verdict=Verdict.PARTIALLY_VALID)
        self.assertEqual(first.verification.verdict, Verdict.PARTIALLY_VALID)

    def test_review_run_has_exact_schema_and_context_types_and_is_mutable(self) -> None:
        type_hints = get_type_hints(ReviewRun)
        self.assertEqual(type_hints["schema_version"], int)
        self.assertEqual(type_hints["context"], tuple[str, ...])
        self.assertEqual(type_hints["coverage"], models.CoverageReport)
        run = ReviewRun(
            schema_version=2,
            run_id="run-001",
            mode=ReviewMode.QUICK,
            reviewer="claude-code",
            review_range="working-tree",
            context=("SPEC.md",),
            coverage=models.CoverageReport(
                requested_paths=("agent_review/cli.py",),
                reviewed_paths=("agent_review/cli.py",),
                dropped=(),
            ),
            findings=[],
        )

        run.validation_commands.append("python3 -m unittest")
        run.validation_result = "PASS"
        self.assertEqual(run.validation_commands, ["python3 -m unittest"])
        self.assertEqual(run.validation_result, "PASS")


class ReviewRunSerializationTests(unittest.TestCase):
    def test_to_dict_preserves_none_and_validation_defaults(self) -> None:
        run = ReviewRun(
            schema_version=2,
            run_id="run-001",
            mode=ReviewMode.QUICK,
            reviewer="claude-code",
            review_range="working-tree",
            context=("SPEC.md",),
            coverage=models.CoverageReport(
                requested_paths=("agent_review/cli.py", "production.env"),
                reviewed_paths=("agent_review/cli.py",),
                dropped=(models.DroppedPath("production.env", "sensitive"),),
            ),
            findings=[FindingRecord(finding=make_finding())],
        )

        self.assertEqual(
            run.to_dict(),
            {
                "schema_version": 2,
                "run_id": "run-001",
                "mode": "quick",
                "reviewer": "claude-code",
                "review_range": "working-tree",
                "context": ("SPEC.md",),
                "coverage": {
                    "requested_paths": (
                        "agent_review/cli.py",
                        "production.env",
                    ),
                    "reviewed_paths": ("agent_review/cli.py",),
                    "dropped": (
                        {"path": "production.env", "reason": "sensitive"},
                    ),
                },
                "findings": [
                    {
                        "finding": {
                            "id": "AR-001",
                            "severity": "HIGH",
                            "title": "Unsafe behavior",
                            "path": "agent_review/cli.py",
                            "location": None,
                            "category": "correctness",
                            "evidence": (
                                "The command reports success without running a review."
                            ),
                            "explanation": (
                                "A caller cannot distinguish an unimplemented workflow."
                            ),
                            "suggested_direction": None,
                        },
                        "verification": {
                            "verdict": None,
                            "evidence": "",
                            "reasoning": "",
                            "action": "",
                        },
                    }
                ],
                "validation_commands": [],
                "validation_result": "PENDING",
            },
        )


if __name__ == "__main__":
    unittest.main()
