# SPDX-License-Identifier: MPL-2.0
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

import permstore
from examples import release_check


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class Commands(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.policy = self.root / "PermStore.json"
        self.snapshot = self.root / "snapshot.json"
        self.data = json.loads((EXAMPLES / "observations.json").read_text())
        self.receipts = json.loads((EXAMPLES / "receipts.json").read_text())
        self.example = EXAMPLES / "survey"

    def invoke(self, expected, *args, main=permstore.main):
        out = StringIO()
        with redirect_stdout(out):
            code = main([*map(str, args), "--json"])
        self.assertEqual(code, expected, out.getvalue())
        result = json.loads(out.getvalue())
        self.assertEqual(result["schema"], 1)
        if expected == 2:
            self.assertIn("error", result)
        else:
            self.assertEqual(result["review"], expected == 1)
        return result

    def report(self, expected, *args):
        self.snapshot.write_text(json.dumps(self.data))
        return self.invoke(expected, *args, "--report", self.snapshot)

    def acquisition(self, code, name="tides"):
        self.snapshot.write_text(json.dumps(self.receipts))
        return self.invoke(code, name, "--report", self.snapshot, main=release_check.main)

    def declare(self, *patterns):
        self.policy.write_text(json.dumps({"project": "x", "include": patterns}))

    def test_plan_is_deterministic_and_read_only(self):
        before = {f: f.read_bytes() for f in self.example.rglob("*") if f.is_file()}
        first = self.invoke(0, "project", "plan", self.example)
        self.assertEqual(first, self.invoke(0, "project", "plan", self.example))
        self.assertEqual([f["path"] for f in first["files"]],
                         ["PermStore.json", "README.md", "notes/assumptions.md", "queries/visits.sql"])
        self.assertEqual(before, {f: f.read_bytes() for f in self.example.rglob("*") if f.is_file()})

    def test_portable_declaration_spelling(self):
        for name in ("permanent.json", "permstore.json"):
            with self.subTest(name=name):
                folder = self.root / name.split(".")[0]
                folder.mkdir()
                (folder / name).write_text('{"project":"x","include":["**"]}')
                result = self.invoke(2, "project", "plan", folder)
                self.assertIn("PermStore.json", result["error"])

    def test_only_released_group_enters_plan(self):
        self.declare("README.md", "keep/**")
        (self.root / "README.md").write_text("Import")
        staged = self.root / "stage" / "take-01"
        staged.mkdir(parents=True)
        undecided = self.root / "stage" / "undecided.mov"
        undecided.write_bytes(b"pending")
        for name in ("clip.mov", "audio.wav", "metadata.json"):
            (staged / name).write_bytes(b"example")
        first = self.invoke(0, "project", "plan", self.root)
        self.assertEqual(first["count"], 2)
        (self.root / "keep").mkdir()
        staged.rename(self.root / "keep" / "take-01")
        second = self.invoke(0, "project", "plan", self.root)
        self.assertEqual([item["path"] for item in second["files"]],
                         ["PermStore.json", "README.md", "keep/take-01/audio.wav",
                          "keep/take-01/clip.mov", "keep/take-01/metadata.json"])
        self.assertEqual(undecided.read_bytes(), b"pending")

    def test_overlapping_rules_and_exclusions(self):
        self.declare("**", "*.md")
        (self.root / "README.md").write_text("Hello")
        for name in ("stage", ".git", "__pycache__"):
            (self.root / name).mkdir()
            (self.root / name / "README.md").write_text("omitted")
        result = self.invoke(0, "project", "plan", self.root)
        self.assertEqual(result["count"], 2)
        matches = {f["path"]: f["matched"] for f in result["files"]}
        self.assertEqual(matches["README.md"], ["**", "*.md"])

    def test_three_independent_limits(self):
        for option in ("--max-bytes", "--max-file-bytes", "--max-files"):
            with self.subTest(option=option):
                result = self.invoke(1, "project", "plan", self.example, option, 1)
                self.assertTrue(result["holds"])
        self.invoke(0, "project", "plan", self.example, "--max-files", 4)
        self.invoke(2, "project", "plan", self.example, "--max-files", -1)

    def test_readme_omitted(self):
        self.declare("*.sql")
        result = self.invoke(1, "project", "plan", self.root)
        self.assertIn("README.md", result["holds"][0])

    def test_path_cannot_escape(self):
        for pattern in ("..", "x/../*.sql", "/absolute", "C:/file", "dir\\file", ""):
            with self.subTest(pattern=pattern):
                self.declare(pattern)
                self.invoke(2, "project", "plan", self.root)

    def test_duplicate_fields_and_unknown_policy(self):
        self.policy.write_text('{"project":"x","project":"y","include":["*"]}')
        self.invoke(2, "project", "plan", self.root)
        self.policy.write_text('{"project":"x","exclude":["*"],"include":["*"]}')
        self.invoke(2, "project", "plan", self.root)

    def test_no_upward_search(self):
        self.invoke(2, "project", "plan", self.example / "queries")

    def test_no_unscoped_or_write_commands(self):
        self.invoke(2, "status")
        self.invoke(2, "project", "publish", self.root)
        self.invoke(2, "project", "plan")
        self.invoke(2, "store", "status")

    def test_no_source_commands_in_storage_tool(self):
        self.invoke(2, "source", "status", "tides", "--report", EXAMPLES / "receipts.json")
        self.assertNotIn("sources", self.data)
        self.assertNotIn("objects", self.receipts)

    def test_gap_despite_matching_replicas(self):
        self.assertEqual(self.report(0, "store", "status")["matching"], 2)
        result = self.acquisition(1)
        self.assertEqual(result["missing"], ["2026-02-02"])
        self.receipts["sources"]["tides"]["acquired"].append("2026-02-02")
        self.acquisition(0)

    def test_missing_unknown_and_different(self):
        self.data["objects"][0]["observed"] = {"home": None}
        self.data["objects"][1]["observed"]["server"] = "0" * 64
        status = self.report(1, "store", "status")
        self.assertEqual(status["matching"], 0)
        self.assertEqual(status["exceptions_by_copy"], {"unknown": 1, "missing": 1, "different": 1})

    def test_empty_or_duplicate_inventory(self):
        self.data["objects"].append(self.data["objects"][0])
        self.report(2, "store", "status")
        self.data["objects"] = []
        self.report(2, "store", "status")

    def test_unknown_or_empty_source(self):
        self.acquisition(2, "bad")
        self.receipts["sources"]["tides"]["due"] = []
        self.acquisition(2)

    def test_bad_digest(self):
        self.data["objects"][0]["sha256"] = "abc"
        self.report(2, "store", "status")

    def test_report_timestamp_must_include_timezone(self):
        self.data["as_of"] = "2026-02-04"
        self.report(2, "store", "status")


if __name__ == "__main__":
    unittest.main()
