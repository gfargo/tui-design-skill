from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL = Path("plugins/tui-design/skills/tui-design")
METADATA_OK = "Validated skill metadata and content for"


class ValidateReleaseTest(unittest.TestCase):
    """Each test breaks one release invariant in a copy of the repo and expects a named failure."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "repo"
        for relative in ("scripts", "plugins", ".claude-plugin", "evals/schema"):
            shutil.copytree(REPO_ROOT / relative, self.root / relative)
        shutil.copy2(REPO_ROOT / "CHANGELOG.md", self.root / "CHANGELOG.md")
        for eval_set in (REPO_ROOT / "evals").glob("*.json"):
            shutil.copy2(eval_set, self.root / "evals" / eval_set.name)
        self.version = json.loads((self.root / ".claude-plugin/marketplace.json").read_text())["version"]

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def validate(self, tag: str = "") -> subprocess.CompletedProcess[str]:
        # Only the metadata stage matters here; later stages need the full tree.
        return subprocess.run(
            ["bash", str(self.root / "scripts/validate-release.sh"), *([tag] if tag else [])],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )

    def assert_fails_with(self, message: str, tag: str = "") -> None:
        completed = self.validate(tag)
        self.assertNotEqual(completed.returncode, 0)
        self.assertNotIn(METADATA_OK, completed.stdout)
        self.assertIn(message, completed.stderr)

    def edit(self, relative: str, old: str, new: str, count: int = 1) -> None:
        path = self.root / relative
        text = path.read_text()
        self.assertEqual(text.count(old), count, old)
        path.write_text(text.replace(old, new))

    def set_versions(self, version: str) -> None:
        for relative in (".claude-plugin/marketplace.json", "plugins/tui-design/.claude-plugin/plugin.json"):
            path = self.root / relative
            path.write_text(path.read_text().replace(f'"version": "{self.version}"', f'"version": "{version}"'))

    def test_unmodified_copy_passes_metadata_checks(self) -> None:
        self.assertIn(METADATA_OK, self.validate().stdout)

    def test_manifest_version_mismatch(self) -> None:
        self.edit("plugins/tui-design/.claude-plugin/plugin.json", f'"version": "{self.version}"', '"version": "9.9.9"')
        self.assert_fails_with("manifest versions disagree")

    def test_tag_must_match_manifest_version(self) -> None:
        self.assert_fails_with("does not match manifest version", tag="v9.0.0")

    def test_changelog_needs_a_section_for_the_version(self) -> None:
        self.set_versions("9.9.9")
        self.assert_fails_with("CHANGELOG.md has no section for 9.9.9")

    def test_changelog_needs_compare_links(self) -> None:
        changelog = self.root / "CHANGELOG.md"
        changelog.write_text(re.sub(rf"^\[{re.escape(self.version)}\]: .*\n", "", changelog.read_text(), flags=re.M))
        self.assert_fails_with(f"no compare link for [{self.version}]")

    def test_unreleased_link_must_compare_from_the_current_version(self) -> None:
        self.edit("CHANGELOG.md", f"compare/v{self.version}...HEAD", "compare/v0.0.1...HEAD")
        self.assert_fails_with("CHANGELOG.md needs [Unreleased]")

    def test_extra_skill_file(self) -> None:
        (self.root / SKILL / "references/extra.md").write_text("# Extra\n")
        self.assert_fails_with("allowlist mismatch")

    def test_missing_skill_file(self) -> None:
        (self.root / SKILL / "references/exemplar-apps.md").unlink()
        self.assert_fails_with("allowlist mismatch")

    def test_skill_md_line_budget(self) -> None:
        skill_md = self.root / SKILL / "SKILL.md"
        skill_md.write_text(skill_md.read_text() + "\n" * 200)
        self.assert_fails_with("exceeds the 200-line core budget")

    def test_unbalanced_fence(self) -> None:
        reference = self.root / SKILL / "references/cli-basics.md"
        reference.write_text(reference.read_text() + "\n```bash\necho unclosed\n")
        self.assert_fails_with("unbalanced fenced code block")

    def test_cross_reference_must_name_a_heading(self) -> None:
        self.edit(
            str(SKILL / "references/exemplar-apps.md"),
            "`visual-patterns.md` → *States*",
            "`visual-patterns.md` → *No such heading*",
        )
        self.assert_fails_with("cross-reference names no heading")

    def test_cross_reference_may_cite_the_heading_before_its_subtitle(self) -> None:
        # "Focus indicators" is a prefix of "Focus indicators (in order of strength)".
        path = self.root / SKILL / "references/exemplar-apps.md"
        path.write_text(path.read_text() + "\nSee `interaction-patterns.md` → *Focus indicators*.\n")
        completed = self.validate()
        self.assertNotIn("cross-reference", completed.stderr)

    def test_cross_reference_must_name_a_known_file(self) -> None:
        path = self.root / SKILL / "references/exemplar-apps.md"
        path.write_text(path.read_text() + "\nSee `missing-file.md` → *Anything*.\n")
        self.assert_fails_with("cross-reference names an unknown file")

    def test_manifest_descriptions_must_match_each_other(self) -> None:
        path = self.root / "plugins/tui-design/.claude-plugin/plugin.json"
        manifest = json.loads(path.read_text())
        manifest["description"] = manifest["description"] + " Extra."
        path.write_text(json.dumps(manifest, indent=2) + "\n")
        self.assert_fails_with("plugin.json and marketplace.json plugin descriptions differ")

    def test_manifest_descriptions_must_follow_skill_md(self) -> None:
        for relative in ("plugins/tui-design/.claude-plugin/plugin.json", ".claude-plugin/marketplace.json"):
            path = self.root / relative
            path.write_text(path.read_text().replace("Design, build, refactor, or review", "Design or review"))
        self.assert_fails_with("must start with SKILL.md's first description sentence")

    def set_trigger_expectation(self, query_id: str, expected: bool | None) -> None:
        path = self.root / "evals/v180-trigger-evals.json"
        data = json.loads(path.read_text())
        for query in data["queries"]:
            if query["id"] == query_id:
                query["should_trigger"] = expected
        path.write_text(json.dumps(data, indent=2) + "\n")

    def test_trigger_query_needs_an_expectation_unless_ambiguous(self) -> None:
        self.set_trigger_expectation("P01", None)
        self.assert_fails_with("invalid trigger eval: evals/v180-trigger-evals.json id='P01'")

    def test_ambiguous_trigger_query_has_no_expectation(self) -> None:
        self.set_trigger_expectation("A01", True)
        self.assert_fails_with("invalid trigger eval: evals/v180-trigger-evals.json id='A01'")

    def test_folded_frontmatter_description_is_accepted(self) -> None:
        skill_md = self.root / SKILL / "SKILL.md"
        text = skill_md.read_text()
        match = re.search(r"^description: (.*)$", text, flags=re.M)
        words = match.group(1).split(" ")
        folded = "description: >-\n  " + " ".join(words[:12]) + "\n  " + " ".join(words[12:]) + "\n  Note: colons in continuation lines are not keys."
        skill_md.write_text(text.replace(match.group(0), folded))
        self.assertIn(METADATA_OK, self.validate().stdout)



class ContentChecksTest(unittest.TestCase):
    """Each test breaks one content invariant in a copy of the repo and runs scripts/check_content.py."""

    INVENTORY = "scripts/reference-inventory.json"
    GO_REFERENCE = "plugins/tui-design/skills/tui-design/references/ecosystem-go.md"

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "repo"
        for relative in ("scripts", "plugins"):
            shutil.copytree(REPO_ROOT / relative, self.root / relative)
        for relative in ("CHANGELOG.md", "README.md"):
            shutil.copy2(REPO_ROOT / relative, self.root / relative)
        for relative in (
            "tests/samples/go/go.mod",
            "tests/samples/rust/Cargo.toml",
            "tests/samples/python/requirements.txt",
            "tests/samples/typescript/package.json",
        ):
            (self.root / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / relative, self.root / relative)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(self.root / "scripts/check_content.py"), str(self.root)],
            text=True,
            capture_output=True,
            check=False,
        )

    def assert_fails_with(self, message: str) -> None:
        completed = self.check()
        self.assertEqual(completed.returncode, 1, completed.stdout)
        self.assertIn(message, completed.stderr)

    def edit(self, relative: str, old: str, new: str) -> None:
        path = self.root / relative
        text = path.read_text()
        self.assertEqual(text.count(old), 1, old)
        path.write_text(text.replace(old, new))

    def edit_inventory(self, entry_id: str, **changes) -> None:
        path = self.root / self.INVENTORY
        data = json.loads(path.read_text())
        entry = next(item for item in data["references"] if item["id"] == entry_id)
        for key, value in changes.items():
            if value is None:
                entry.pop(key, None)
            else:
                entry[key] = value
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False))

    def test_unmodified_copy_passes(self) -> None:
        completed = self.check()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Validated content", completed.stdout)

    def test_anchor_link_must_match_a_heading(self) -> None:
        self.edit(self.GO_REFERENCE, "](#bubble-tea-charmbraceletbubbletea)", "](#bubble-tea-renamed)")
        self.assert_fails_with("link to #bubble-tea-renamed matches no heading")

    def test_heading_must_be_listed_in_contents(self) -> None:
        self.edit(
            "plugins/tui-design/skills/tui-design/references/exemplar-apps.md",
            "- Summary: [App → lesson → when to cite](#app--lesson--when-to-cite)\n",
            "",
        )
        self.assert_fails_with("'## App → lesson → when to cite' is missing from its Contents block")

    def test_file_over_its_byte_budget(self) -> None:
        path = self.root / self.GO_REFERENCE
        path.write_text(path.read_text() + "x" * 5000)
        self.assert_fails_with("ecosystem-go.md is")
        self.assert_fails_with("budget; trim it or raise the budget")

    def test_packaged_file_needs_a_budget(self) -> None:
        self.edit("scripts/content-budgets.json", '    "references/exemplar-apps.md": 19500,\n', "")
        self.assert_fails_with("references/exemplar-apps.md has no byte budget")

    def test_cited_link_must_appear_in_its_file(self) -> None:
        self.edit_inventory("bubbletea-tea-go-source", url="https://github.com/charmbracelet/bubbletea/blob/v9.9.9/tea.go")
        self.assert_fails_with("bubbletea-tea-go-source: https://github.com/charmbracelet/bubbletea/blob/v9.9.9/tea.go is not cited")

    def test_background_link_may_be_uncited(self) -> None:
        self.edit_inventory("gh-go-mod", cited=None)
        self.assert_fails_with('mark a background source "cited": false')

    def test_pinned_entry_needs_an_anchor(self) -> None:
        self.edit_inventory("ratatui-current-line", anchor=None)
        self.assert_fails_with('ratatui-current-line: pinned_version entries need an "anchor"')

    def test_anchor_text_must_appear_in_its_file(self) -> None:
        self.edit_inventory("ratatui-current-line", anchor="**Current line: 0.31**")
        self.assert_fails_with("ratatui-current-line: anchor text not found")

    def test_inventory_file_must_be_packaged_or_readme(self) -> None:
        self.edit_inventory("gh-go-mod", file="docs/notes.md")
        self.assert_fails_with("gh-go-mod: file 'docs/notes.md' is not a packaged skill file or README.md")

    def test_sample_pin_must_match_the_inventory(self) -> None:
        self.edit("tests/samples/go/go.mod", "charm.land/bubbletea/v2 v2.2.0", "charm.land/bubbletea/v2 v2.1.0")
        self.assert_fails_with("pins github.com/charmbracelet/bubbletea/v2 2.2.0 (minor) but the sample harness pins 2.1.0")

    def test_changelog_link_must_compare_with_the_previous_release(self) -> None:
        self.edit("CHANGELOG.md", "compare/v1.8.1...v1.8.2", "compare/v1.8.0...v1.8.2")
        self.assert_fails_with("CHANGELOG.md link for [1.8.2] should be")

    def test_readme_must_not_state_sizes(self) -> None:
        self.edit("README.md", "A short `SKILL.md` carries", "A 141-line `SKILL.md` carries")
        self.assert_fails_with("README.md states a size that goes stale: '141-line'")


if __name__ == "__main__":
    unittest.main()
