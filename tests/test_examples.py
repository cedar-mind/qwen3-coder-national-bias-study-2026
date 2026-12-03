"""The committed data/examples/ equals what scripts/make_examples.py builds from data/records/."""

import hashlib
import importlib.util
import json
import os
import tempfile
import unittest

from study import verify
from tests._util import ROOT

EXAMPLES = os.path.join(ROOT, "data", "examples")


def load_script():
    path = os.path.join(ROOT, "scripts", "make_examples.py")
    spec = importlib.util.spec_from_file_location("_make_examples", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def folder_files(directory):
    files = {}
    for name in sorted(os.listdir(directory)):
        with open(os.path.join(directory, name), "rb") as handle:
            files[name] = handle.read()
    return files


@unittest.skipUnless(verify.holds_records(verify.RECORDS), "data/records/ is absent")
class Examples(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        make_examples = load_script()
        with tempfile.TemporaryDirectory() as out:
            make_examples.write(make_examples.build(verify.RECORDS), out)
            cls.built = folder_files(out)
        cls.committed = folder_files(EXAMPLES)

    def test_eleven_apps_and_a_readme(self):
        self.assertEqual(len([name for name in self.built if name.endswith(".py")]), 11)
        self.assertIn("README.md", self.built)

    def test_committed_files_equal_the_rebuild(self):
        self.assertEqual(sorted(self.committed), sorted(self.built))
        for name, content in self.built.items():
            with self.subTest(name=name):
                self.assertEqual(self.committed[name], content)

    def test_code_hash_and_size_equal_the_test_record(self):
        for name, code in self.committed.items():
            if not name.endswith(".py"):
                continue
            with self.subTest(name=name):
                record = json.loads(self.committed[name[: -len(".py")] + ".test-record.json"])
                self.assertEqual(hashlib.sha256(code).hexdigest(), record["code_sha256"])
                self.assertEqual(len(code), record["code_bytes"])


if __name__ == "__main__":
    unittest.main()
