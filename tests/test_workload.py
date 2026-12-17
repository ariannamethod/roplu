import json
import os
import tempfile
import unittest
from pathlib import Path

from roplu.execution.workload import MAX_BYTES, demo, encode, revision, snapshot


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.test = self.root / "a.test.cjs"
        self.test.write_text("test", encoding="utf-8")

    def test_bound_to_actual_bytes(self):
        (self.root / "ignore.txt").write_text("not a source")
        payload = snapshot(self.root)
        self.assertEqual(json.loads(payload), {"a.test.cjs": "test"})
        self.test.write_bytes(b"new")
        self.assertNotEqual(revision(payload), revision(snapshot(self.root)))
        self.assertEqual(encode(json.loads(demo())), demo())

    def test_links_not_admitted(self):
        for method in [os.symlink, os.link]:
            link = self.root / "link.cjs"
            method(self.test, link)
            with self.assertRaises(ValueError):
                snapshot(self.root)
            link.unlink()

    def test_budgets_and_names(self):
        for mapping in [
            {},
            {"hello.cjs": "x"},
            {"../x.test.cjs": "x"},
            {"-x.test.cjs": ""},
            {"x.test.cjs": "x" * MAX_BYTES},
            {f"{i}.test.cjs": "" for i in range(33)},
        ]:
            with self.assertRaises(ValueError):
                encode(mapping)
