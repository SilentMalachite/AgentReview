import unittest

from agent_review.models import Severity
from agent_review.reviewer_contract import (
    strict_json_loads,
    strict_utf8_decode,
    validate_findings,
)


class ContractError(RuntimeError):
    pass


def finding(**overrides: object) -> dict[str, object]:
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


class ValidateFindingsTests(unittest.TestCase):
    def test_accepts_zero_findings(self) -> None:
        self.assertEqual(validate_findings([], error=ContractError), ())

    def test_accepts_one_finding(self) -> None:
        findings = validate_findings([finding()], error=ContractError)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].id, "AR-001")
        self.assertIs(findings[0].severity, Severity.HIGH)

    def test_rejects_non_list(self) -> None:
        with self.assertRaises(ContractError):
            validate_findings({"findings": []}, error=ContractError)

    def test_rejects_duplicate_id(self) -> None:
        with self.assertRaises(ContractError):
            validate_findings([finding(), finding()], error=ContractError)

    def test_rejects_extra_key(self) -> None:
        broken = finding()
        broken["extra"] = "x"
        with self.assertRaises(ContractError):
            validate_findings([broken], error=ContractError)

    def test_rejects_missing_key(self) -> None:
        broken = finding()
        del broken["evidence"]
        with self.assertRaises(ContractError):
            validate_findings([broken], error=ContractError)

    def test_rejects_unknown_severity(self) -> None:
        with self.assertRaises(ContractError):
            validate_findings([finding(severity="BLOCKER")], error=ContractError)

    def test_rejects_unknown_category(self) -> None:
        with self.assertRaises(ContractError):
            validate_findings([finding(category="style")], error=ContractError)

    def test_rejects_absolute_path(self) -> None:
        with self.assertRaises(ContractError):
            validate_findings([finding(path="/etc/passwd")], error=ContractError)

    def test_rejects_traversal_path(self) -> None:
        with self.assertRaises(ContractError):
            validate_findings([finding(path="../secret.py")], error=ContractError)

    def test_rejects_invalid_id_shape(self) -> None:
        with self.assertRaises(ContractError):
            validate_findings([finding(id="AR-1")], error=ContractError)


class StrictJSONTests(unittest.TestCase):
    def test_rejects_duplicate_keys(self) -> None:
        valid, _ = strict_json_loads('{"a":1,"a":2}')
        self.assertFalse(valid)

    def test_rejects_nan(self) -> None:
        valid, _ = strict_json_loads('{"a":NaN}')
        self.assertFalse(valid)

    def test_rejects_infinity(self) -> None:
        valid, _ = strict_json_loads('{"a":Infinity}')
        self.assertFalse(valid)

    def test_rejects_trailing_prose(self) -> None:
        valid, _ = strict_json_loads('{"a":1} and here is why')
        self.assertFalse(valid)

    def test_rejects_invalid_utf8(self) -> None:
        valid, _ = strict_utf8_decode(b"\xff\xfe")
        self.assertFalse(valid)


if __name__ == "__main__":
    unittest.main()
