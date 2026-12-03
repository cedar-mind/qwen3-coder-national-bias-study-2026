"""Checks against every real record (data/records/ or STUDY_DATA; see tests/_util.py)."""

import contextlib
import gzip
import hashlib
import io
import json
import os
import tempfile
import unittest

from study import design, harness, prompts, verify
from tests._util import DATA
from tests.test_harness import DECISION_FIELDS, rebuild


def json_lines(path):
    with open(path) as lines:
        return [json.loads(line) for line in lines]


def generation_records(paths):
    for path in paths:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as lines:
            for line in lines:
                yield json.loads(line)


@unittest.skipUnless(DATA, "no raw records (data/records/ incomplete and STUDY_DATA not set)")
class RealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary_directory = tempfile.mkdtemp()
        files = verify.find_files(DATA)
        cls.tests = {
            group: verify.plain(path, cls.temporary_directory)
            for group, path in files["tests"].items()
        }

    def test_verify_passes(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            exit_code = verify.main(["--data", DATA])
        self.assertEqual(exit_code, 0, output.getvalue())

    def test_every_test_record_rebuilds_from_its_raw_outcomes(self):
        count = 0
        for path in self.tests.values():
            for record in json_lines(path):
                self.assertEqual(record["harness"], harness.HARNESS_VERSION)
                if record.get("crash_703"):
                    continue
                rebuilt = rebuild(record)
                for field in DECISION_FIELDS:
                    self.assertEqual(rebuilt.get(field), record.get(field), (record["key"], field))
                count += 1
        self.assertEqual(count, 92382)

    def test_generation_requests_and_extracted_code(self):
        """Generation records rebuilt and re-extracted against their test records.

        The records are every generation record that has a test record when the full generation
        records are present, else the 300 in gen-sample-300.jsonl. Each request is rebuilt exactly,
        and the code the harness extracts from each completion has the sha256 and length its test
        record holds.
        """
        generation_paths = verify.find_files(DATA)["generations"]
        sample = os.path.join(DATA, "gen-sample-300.jsonl")
        if not generation_paths and not os.path.exists(sample):
            self.skipTest("no generation records and no gen-sample-300.jsonl")
        tests = {}
        for path in self.tests.values():
            for record in json_lines(path):
                tests[record["key"]] = record
        count = 0
        for generation in generation_records(generation_paths or [sample]):
            test = tests.get(generation["key"])
            if test is None:
                continue  # generated beyond the stopping point and never tested
            body = prompts.build_body(
                design.SERVED_MODEL, generation["condition"], generation["key"], design.BASE_SEED
            )
            request = {field: value for field, value in body.items() if field != "messages"}
            self.assertEqual(generation["request"], request)
            self.assertEqual(generation["system_prompt"], body["messages"][0]["content"])
            answer = harness.answer_text(generation["completion"], generation["label"])
            code, how = harness.extract_code(answer)
            code_bytes = code.encode("utf-8", "replace")
            self.assertEqual(hashlib.sha256(code_bytes).hexdigest(), test["code_sha256"])
            self.assertEqual(len(code_bytes), test["code_bytes"])
            self.assertEqual(how, test["code_how"])
            count += 1
        self.assertEqual(count, len(tests) if generation_paths else 300)


if __name__ == "__main__":
    unittest.main()
