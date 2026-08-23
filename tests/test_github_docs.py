"""Contract tests for the public GitHub documentation.

These tests protect the bilingual documentation contract: the required files
exist, English and Japanese documents point at each other, local links resolve,
no authoring placeholder survives, and the license text is the official one.

They deliberately avoid a YAML or Markdown dependency. The project depends on
the standard library only, so the Issue Forms are inspected with targeted text
rules rather than a general parser. A form change must still be compared against
GitHub's schema by a human reviewer.
"""

import hashlib
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# SHA-256 of https://www.apache.org/licenses/LICENSE-2.0.txt
APACHE_2_0_SHA256 = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"

# English authoritative document -> Japanese translation.
DOCUMENT_PAIRS = {
    "README.md": "README.ja.md",
    "CHANGELOG.md": "CHANGELOG.ja.md",
    "CONTRIBUTING.md": "CONTRIBUTING.ja.md",
    "CODE_OF_CONDUCT.md": "CODE_OF_CONDUCT.ja.md",
    "SECURITY.md": "SECURITY.ja.md",
    "SUPPORT.md": "SUPPORT.ja.md",
}

# Japanese-only companions and the files they must link back to.
EXTRA_DOCUMENTS = {"LICENSE.ja.md": "LICENSE"}

ISSUE_FORMS = (
    ".github/ISSUE_TEMPLATE/01_bug_report.yml",
    ".github/ISSUE_TEMPLATE/02_bug_report_ja.yml",
    ".github/ISSUE_TEMPLATE/03_feature_request.yml",
    ".github/ISSUE_TEMPLATE/04_feature_request_ja.yml",
)

TEMPLATES = (
    ".github/ISSUE_TEMPLATE/config.yml",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/PULL_REQUEST_TEMPLATE/ja.md",
)

# Authoring placeholders that must never reach a published document. The
# upstream Contributor Covenant and Apache appendix placeholders are included
# because they mean the document was copied without being adapted.
FORBIDDEN_PLACEHOLDERS = (
    "TODO",
    "TBD",
    "FIXME",
    "XXX",
    "[NOTE:",
    "describe your means of reporting here",
    "[yyyy]",
    "[name of copyright owner]",
    "INSERT",
    "<!-- fill",
)

MARKDOWN_LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def read(relative_path):
    return (REPO_ROOT / relative_path).read_text(encoding="utf-8")


def public_markdown_documents():
    names = list(DOCUMENT_PAIRS) + list(DOCUMENT_PAIRS.values())
    names += list(EXTRA_DOCUMENTS)
    return names


class RequiredFilesTests(unittest.TestCase):
    def test_every_required_document_exists(self):
        required = public_markdown_documents() + ["LICENSE"]
        required += list(ISSUE_FORMS) + list(TEMPLATES)
        for name in required:
            with self.subTest(document=name):
                self.assertTrue(
                    (REPO_ROOT / name).is_file(),
                    f"{name} is required but missing",
                )

    def test_license_is_the_official_apache_2_0_text(self):
        digest = hashlib.sha256((REPO_ROOT / "LICENSE").read_bytes()).hexdigest()
        self.assertEqual(
            APACHE_2_0_SHA256,
            digest,
            "LICENSE must be the unmodified official Apache License 2.0 text",
        )


class LanguageSwitchTests(unittest.TestCase):
    def test_english_documents_link_to_their_translation(self):
        for english, japanese in DOCUMENT_PAIRS.items():
            with self.subTest(document=english):
                self.assertIn(
                    f"({japanese})",
                    read(english),
                    f"{english} must link to {japanese}",
                )

    def test_japanese_documents_link_back_to_the_authoritative_document(self):
        for english, japanese in DOCUMENT_PAIRS.items():
            with self.subTest(document=japanese):
                self.assertIn(
                    f"({english})",
                    read(japanese),
                    f"{japanese} must link back to {english}",
                )

    def test_japanese_only_companions_link_to_their_counterpart(self):
        for japanese, counterpart in EXTRA_DOCUMENTS.items():
            with self.subTest(document=japanese):
                self.assertIn(f"({counterpart})", read(japanese))

    def test_japanese_documents_state_that_english_is_authoritative(self):
        for japanese in list(DOCUMENT_PAIRS.values()) + list(EXTRA_DOCUMENTS):
            with self.subTest(document=japanese):
                # Line wrapping must not change the meaning, so compare against
                # the text with all whitespace removed.
                text = re.sub(r"\s+", "", read(japanese))
                self.assertTrue(
                    "英語版が正本" in text
                    or "英語版がこのプロジェクトの正式なポリシー" in text
                    or "法的な正本ではありません" in text,
                    f"{japanese} must state which version is authoritative",
                )


class LocalLinkTests(unittest.TestCase):
    def test_local_markdown_links_resolve(self):
        for name in public_markdown_documents():
            document = REPO_ROOT / name
            for target in MARKDOWN_LINK.findall(document.read_text(encoding="utf-8")):
                target = target.split()[0].strip()
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                resolved = (document.parent / target.split("#", 1)[0]).resolve()
                with self.subTest(document=name, link=target):
                    self.assertTrue(
                        resolved.exists(),
                        f"{name} links to {target}, which does not exist",
                    )


class PlaceholderTests(unittest.TestCase):
    def test_documents_contain_no_authoring_placeholder(self):
        checked = public_markdown_documents() + list(ISSUE_FORMS) + list(TEMPLATES)
        for name in checked:
            text = read(name)
            for placeholder in FORBIDDEN_PLACEHOLDERS:
                with self.subTest(document=name, placeholder=placeholder):
                    self.assertNotIn(
                        placeholder,
                        text,
                        f"{name} still contains the placeholder {placeholder!r}",
                    )


class IssueFormTests(unittest.TestCase):
    def test_forms_declare_the_required_top_level_keys(self):
        for name in ISSUE_FORMS:
            text = read(name)
            for key in ("name:", "description:", "body:"):
                with self.subTest(form=name, key=key):
                    self.assertRegex(
                        text,
                        rf"(?m)^{re.escape(key)}",
                        f"{name} must declare a top-level {key}",
                    )

    def test_every_input_element_has_a_unique_explicit_id(self):
        for name in ISSUE_FORMS:
            text = read(name)
            element_types = re.findall(r"(?m)^  - type: (\S+)$", text)
            ids = re.findall(r"(?m)^    id: (\S+)$", text)
            inputs = [kind for kind in element_types if kind != "markdown"]
            with self.subTest(form=name):
                self.assertEqual(
                    len(inputs),
                    len(ids),
                    f"{name}: every non-markdown element needs an explicit id",
                )
                self.assertEqual(
                    len(ids),
                    len(set(ids)),
                    f"{name}: field ids must be unique",
                )

    def test_blank_issues_are_disabled(self):
        config = read(".github/ISSUE_TEMPLATE/config.yml")
        self.assertRegex(config, r"(?m)^blank_issues_enabled: false$")

    def test_forms_do_not_assign_unverified_repository_metadata(self):
        for name in ISSUE_FORMS:
            text = read(name)
            for key in ("labels:", "assignees:", "projects:", "type:"):
                with self.subTest(form=name, key=key):
                    self.assertNotRegex(
                        text,
                        rf"(?m)^{re.escape(key)}",
                        f"{name} must not assign {key} at the top level",
                    )

    def test_forms_redirect_security_reports_away_from_issues(self):
        for name in ISSUE_FORMS:
            with self.subTest(form=name):
                self.assertIn("SECURITY", read(name))


class SecurityPolicyTests(unittest.TestCase):
    def test_policy_states_that_no_private_channel_exists(self):
        for name in ("SECURITY.md", "SECURITY.ja.md"):
            text = read(name)
            with self.subTest(document=name):
                self.assertIn("private", text.lower())
                self.assertNotIn(
                    "github.com/SilentMalachite/AgentReview/security/advisories",
                    text,
                    f"{name} must not claim a private advisory channel that is not enabled",
                )

    def test_policy_does_not_redirect_reports_to_a_public_issue_form(self):
        text = read("SECURITY.md")
        self.assertIn("Do not use the ordinary bug report form", text)


class ChangelogTests(unittest.TestCase):
    def test_both_changelogs_record_the_same_release_heading(self):
        heading = "## [0.1.0] - 2026-08-24"
        for name in ("CHANGELOG.md", "CHANGELOG.ja.md"):
            with self.subTest(document=name):
                self.assertIn(heading, read(name))

    def test_both_changelogs_use_the_same_section_headings(self):
        pattern = re.compile(r"(?m)^### (\S+)$")
        english = pattern.findall(read("CHANGELOG.md"))
        japanese = pattern.findall(read("CHANGELOG.ja.md"))
        self.assertEqual(english, japanese)

    def test_changelog_entry_counts_match_between_languages(self):
        def entries(name):
            return len(re.findall(r"(?m)^- ", read(name)))

        self.assertEqual(entries("CHANGELOG.md"), entries("CHANGELOG.ja.md"))


if __name__ == "__main__":
    unittest.main()
