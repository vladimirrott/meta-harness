"""Tests for scripts/validate_skill.py."""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("validate_skill", ROOT / "scripts" / "validate_skill.py")
validate_skill = importlib.util.module_from_spec(spec)
sys.modules["validate_skill"] = validate_skill
spec.loader.exec_module(validate_skill)

KEEP = ("skills", ".claude-plugin", ".codex-plugin", "README.md", "LICENSE")


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mh-validate-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        for name in KEEP:
            src = ROOT / name
            dst = self.root / name
            if src.is_dir():
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, dst)
        self.skill = self.root / "skills" / "meta-harness" / "SKILL.md"

    def problems(self):
        return validate_skill.validate(self.root)

    def test_the_real_repository_passes(self):
        self.assertEqual(validate_skill.validate(ROOT), [])

    def test_the_copy_passes_before_any_fault_is_injected(self):
        self.assertEqual(self.problems(), [])

    def test_no_skill_is_a_failure(self):
        shutil.rmtree(self.root / "skills")
        self.assertTrue(any("no skills" in p for p in self.problems()))

    def test_frontmatter_faults(self):
        original = self.skill.read_text()
        cases = {
            "name mismatch": original.replace("name: meta-harness", "name: other", 1),
            "extra key": original.replace("---\n\n#", "version: 2\n---\n\n#", 1),
            "no frontmatter": original.split("---\n", 2)[2],
            "empty description": original.replace("description:", "description: ", 1).replace(
                original.split("description: ", 1)[1].split("\n", 1)[0], "", 1
            ),
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.skill.write_text(text)
                self.assertTrue(self.problems(), label)
        self.skill.write_text(original)
        self.assertEqual(self.problems(), [])

    def test_overlong_skill_fails(self):
        self.skill.write_text(self.skill.read_text() + "\nfiller\n" * 200)
        self.assertTrue(any("lines, limit" in p for p in self.problems()))

    def test_broken_link_fails(self):
        readme = self.root / "README.md"
        readme.write_text(readme.read_text() + "\n[gone](skills/nothing.md)\n")
        self.assertTrue(any("broken link" in p for p in self.problems()))

    def test_anchor_and_web_links_pass(self):
        readme = self.root / "README.md"
        readme.write_text(readme.read_text() + "\n[a](#x) [b](https://example.com/y) [c](mailto:a@example.com)\n")
        self.assertEqual(self.problems(), [])

    def test_em_dash_fails_with_its_line(self):
        readme = self.root / "README.md"
        readme.write_text(readme.read_text() + "\nbad " + chr(0x2014) + " dash\n")
        found = [p for p in self.problems() if "dash" in p]
        self.assertEqual(len(found), 1)
        self.assertIn("README.md:", found[0])

    def test_manifest_disagreement_fails(self):
        path = self.root / ".codex-plugin" / "plugin.json"
        path.write_text(path.read_text().replace('"version": "0.1.0"', '"version": "9.9.9"', 1))
        self.assertTrue(any("disagree" in p for p in self.problems()))

    def test_missing_manifest_fails(self):
        (self.root / ".claude-plugin" / "plugin.json").unlink()
        self.assertTrue(any("plugin.json: missing" in p for p in self.problems()))

    def test_prose_naming_a_subcommand_that_does_not_exist_fails(self):
        readme = self.root / "README.md"
        readme.write_text(readme.read_text() + "\nRun `lanes.py frobnicate` next.\n")
        self.assertTrue(any("frobnicate" in p for p in self.problems()))

    def test_command_scan_has_a_positive_control(self):
        # every real subcommand appears in the docs at least once, so the scan is not vacuous
        script = ROOT / "skills" / "meta-harness" / "scripts" / "lanes.py"
        known = validate_skill.lanes_subcommands(script, [])
        text = (ROOT / "README.md").read_text() + (ROOT / "skills/meta-harness/SKILL.md").read_text()
        mentioned = set(validate_skill.LANES_CMD.findall(text))
        self.assertTrue(mentioned and mentioned <= known | {"py"})
        self.assertTrue({"check", "audit", "run-codex"} <= mentioned)

    def test_cli_exit_codes(self):
        self.assertEqual(validate_skill.main(["--root", str(self.root)]), 0)
        shutil.rmtree(self.root / "skills")
        self.assertEqual(validate_skill.main(["--root", str(self.root)]), 1)
        self.assertEqual(validate_skill.main(["--root", str(self.root / "missing")]), 1)


if __name__ == "__main__":
    unittest.main()
